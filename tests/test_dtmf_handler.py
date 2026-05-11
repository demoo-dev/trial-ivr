"""Unit tests for bot.telephony.dtmf_handler — DTMF capture and dispatch.

Tests cover:
- Callback registration and unregistration
- Digit validation (valid and invalid digits)
- Dispatch to registered callbacks
- 500ms timeout enforcement
- No-callback-registered handling
- Malformed event handling
- ARI event handler registration on init

Requirements: 4.1, 4.2, 4.3, 4.4
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, call

import pytest

from bot.telephony.dtmf_handler import (
    CALLBACK_TIMEOUT,
    VALID_DTMF_DIGITS,
    DTMFHandler,
)
from bot.utils.ari_manager import ARIManager


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_dtmf_event(digit: str, channel_id: str) -> dict:
    """Build a minimal ARI ChannelDtmfReceived event."""
    return {
        "type": "ChannelDtmfReceived",
        "digit": digit,
        "channel": {"id": channel_id},
    }


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def ari() -> ARIManager:
    """Create an ARIManager with test credentials (no real connections)."""
    return ARIManager(
        url="http://localhost:8088",
        username="test",
        password="test",
        app_name="test_app",
    )


@pytest.fixture
def handler(ari: ARIManager) -> DTMFHandler:
    """Create a DTMFHandler wired to the test ARIManager."""
    return DTMFHandler(ari)


# ---------------------------------------------------------------------------
# Initialization
# ---------------------------------------------------------------------------

class TestInitialization:
    def test_registers_with_ari_event_dispatcher(self, ari: ARIManager):
        """DTMFHandler should register on_dtmf_received for ChannelDtmfReceived."""
        dtmf = DTMFHandler(ari)

        handlers = ari._event_handlers.get("ChannelDtmfReceived", [])
        assert dtmf.on_dtmf_received in handlers


# ---------------------------------------------------------------------------
# Callback registration
# ---------------------------------------------------------------------------

class TestCallbackRegistration:
    def test_register_callback(self, handler: DTMFHandler):
        """register_callback stores the callback keyed by channel_id."""
        cb = AsyncMock()
        handler.register_callback("ch-1", cb)

        assert handler._callbacks["ch-1"] is cb

    def test_register_overwrites_previous(self, handler: DTMFHandler):
        """Registering a new callback for the same channel replaces the old one."""
        cb1 = AsyncMock()
        cb2 = AsyncMock()

        handler.register_callback("ch-1", cb1)
        handler.register_callback("ch-1", cb2)

        assert handler._callbacks["ch-1"] is cb2

    def test_unregister_callback(self, handler: DTMFHandler):
        """unregister_callback removes the callback for the channel."""
        cb = AsyncMock()
        handler.register_callback("ch-1", cb)
        handler.unregister_callback("ch-1")

        assert "ch-1" not in handler._callbacks

    def test_unregister_nonexistent_does_not_raise(self, handler: DTMFHandler):
        """Unregistering a channel with no callback should not raise."""
        handler.unregister_callback("ch-nonexistent")


# ---------------------------------------------------------------------------
# Digit validation
# ---------------------------------------------------------------------------

class TestDigitValidation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("digit", list("0123456789*#"))
    async def test_valid_digits_dispatched(self, handler: DTMFHandler, digit: str):
        """All valid DTMF digits (0-9, *, #) should be dispatched."""
        cb = AsyncMock()
        handler.register_callback("ch-1", cb)

        event = _make_dtmf_event(digit, "ch-1")
        await handler.on_dtmf_received(event)

        cb.assert_awaited_once_with(digit, "ch-1")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("digit", ["A", "B", "C", "D", "a", "", " ", "10"])
    async def test_invalid_digits_discarded(self, handler: DTMFHandler, digit: str):
        """Invalid DTMF digits should be discarded without calling the callback."""
        cb = AsyncMock()
        handler.register_callback("ch-1", cb)

        event = _make_dtmf_event(digit, "ch-1")
        await handler.on_dtmf_received(event)

        cb.assert_not_awaited()


# ---------------------------------------------------------------------------
# Dispatch behavior
# ---------------------------------------------------------------------------

class TestDispatch:
    @pytest.mark.asyncio
    async def test_dispatch_to_correct_channel(self, handler: DTMFHandler):
        """Digit is dispatched only to the callback for the matching channel."""
        cb_a = AsyncMock()
        cb_b = AsyncMock()

        handler.register_callback("ch-a", cb_a)
        handler.register_callback("ch-b", cb_b)

        await handler.on_dtmf_received(_make_dtmf_event("5", "ch-a"))

        cb_a.assert_awaited_once_with("5", "ch-a")
        cb_b.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_callback_registered_discards(self, handler: DTMFHandler):
        """Digit for a channel with no callback is logged and discarded."""
        # No callback registered — should not raise
        await handler.on_dtmf_received(_make_dtmf_event("1", "ch-unknown"))

    @pytest.mark.asyncio
    async def test_callback_exception_does_not_propagate(self, handler: DTMFHandler):
        """An exception in the callback should be caught and logged."""
        cb = AsyncMock(side_effect=RuntimeError("boom"))
        handler.register_callback("ch-1", cb)

        # Should not raise
        await handler.on_dtmf_received(_make_dtmf_event("3", "ch-1"))

        cb.assert_awaited_once()


# ---------------------------------------------------------------------------
# Timeout enforcement
# ---------------------------------------------------------------------------

class TestTimeout:
    @pytest.mark.asyncio
    async def test_slow_callback_times_out(self, handler: DTMFHandler):
        """A callback exceeding 500ms should be timed out and the digit discarded."""
        completed = False

        async def slow_callback(digit: str, channel_id: str) -> None:
            nonlocal completed
            await asyncio.sleep(2.0)  # well over 500ms
            completed = True

        handler.register_callback("ch-1", slow_callback)

        await handler.on_dtmf_received(_make_dtmf_event("7", "ch-1"))

        # The callback should have been cancelled by the timeout
        assert completed is False

    @pytest.mark.asyncio
    async def test_fast_callback_completes(self, handler: DTMFHandler):
        """A callback completing within 500ms should succeed normally."""
        result = {}

        async def fast_callback(digit: str, channel_id: str) -> None:
            result["digit"] = digit
            result["channel"] = channel_id

        handler.register_callback("ch-1", fast_callback)

        await handler.on_dtmf_received(_make_dtmf_event("9", "ch-1"))

        assert result == {"digit": "9", "channel": "ch-1"}


# ---------------------------------------------------------------------------
# Malformed events
# ---------------------------------------------------------------------------

class TestMalformedEvents:
    @pytest.mark.asyncio
    async def test_missing_digit(self, handler: DTMFHandler):
        """Event with no 'digit' key should be discarded."""
        cb = AsyncMock()
        handler.register_callback("ch-1", cb)

        event = {"type": "ChannelDtmfReceived", "channel": {"id": "ch-1"}}
        await handler.on_dtmf_received(event)

        cb.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_channel(self, handler: DTMFHandler):
        """Event with no 'channel' key should be discarded."""
        cb = AsyncMock()
        handler.register_callback("ch-1", cb)

        event = {"type": "ChannelDtmfReceived", "digit": "5"}
        await handler.on_dtmf_received(event)

        cb.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_channel_id(self, handler: DTMFHandler):
        """Event with channel object but no 'id' should be discarded."""
        cb = AsyncMock()
        handler.register_callback("ch-1", cb)

        event = {"type": "ChannelDtmfReceived", "digit": "5", "channel": {}}
        await handler.on_dtmf_received(event)

        cb.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_channel_not_dict(self, handler: DTMFHandler):
        """Event where 'channel' is not a dict should be discarded."""
        cb = AsyncMock()
        handler.register_callback("ch-1", cb)

        event = {"type": "ChannelDtmfReceived", "digit": "5", "channel": "ch-1"}
        await handler.on_dtmf_received(event)

        cb.assert_not_awaited()


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

class TestConstants:
    def test_valid_digits_set(self):
        """VALID_DTMF_DIGITS should contain exactly 0-9, *, #."""
        expected = set("0123456789*#")
        assert set(VALID_DTMF_DIGITS) == expected

    def test_callback_timeout_value(self):
        """Callback timeout should be 0.5 seconds (500ms)."""
        assert CALLBACK_TIMEOUT == 0.5
