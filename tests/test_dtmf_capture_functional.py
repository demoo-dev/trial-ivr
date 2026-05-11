"""Functional tests for DTMF capture — bot.telephony.dtmf_handler.

Covers:
1. DTMFHandler initialization (ARI event registration)
2. register_callback() stores callback for channel
3. unregister_callback() removes callback for channel
4. on_dtmf_received() with valid digits dispatches to callback
5. on_dtmf_received() with invalid digits discards silently
6. on_dtmf_received() with no registered callback discards gracefully
7. 500ms callback timeout enforcement
8. DTMF routing across multiple channels

Requirements: 3.5
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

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

def _make_event(digit: str, channel_id: str) -> dict:
    """Build a minimal ARI ChannelDtmfReceived event payload."""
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
    """ARIManager with dummy credentials (no real network)."""
    return ARIManager(
        url="http://localhost:8088",
        username="test",
        password="test",
        app_name="test_app",
    )


@pytest.fixture
def handler(ari: ARIManager) -> DTMFHandler:
    """DTMFHandler wired to the test ARIManager."""
    return DTMFHandler(ari)


# ---------------------------------------------------------------------------
# 1. DTMFHandler initialization
# ---------------------------------------------------------------------------

class TestDTMFHandlerInitialization:
    """Verify DTMFHandler registers for ChannelDtmfReceived on the ARI manager."""

    def test_registers_channel_dtmf_received_event(self, ari: ARIManager):
        dtmf = DTMFHandler(ari)
        registered = ari._event_handlers.get("ChannelDtmfReceived", [])
        assert dtmf.on_dtmf_received in registered, (
            "DTMFHandler must register on_dtmf_received for ChannelDtmfReceived"
        )

    def test_internal_callbacks_dict_starts_empty(self, ari: ARIManager):
        dtmf = DTMFHandler(ari)
        assert dtmf._callbacks == {}, (
            "No callbacks should be registered at construction time"
        )


# ---------------------------------------------------------------------------
# 2. register_callback()
# ---------------------------------------------------------------------------

class TestRegisterCallback:
    """Verify callback is stored for the given channel ID."""

    def test_stores_callback_for_channel(self, handler: DTMFHandler):
        cb = AsyncMock()
        handler.register_callback("chan-100", cb)
        assert handler._callbacks.get("chan-100") is cb

    def test_overwrites_previous_callback(self, handler: DTMFHandler):
        cb_old = AsyncMock()
        cb_new = AsyncMock()
        handler.register_callback("chan-100", cb_old)
        handler.register_callback("chan-100", cb_new)
        assert handler._callbacks["chan-100"] is cb_new


# ---------------------------------------------------------------------------
# 3. unregister_callback()
# ---------------------------------------------------------------------------

class TestUnregisterCallback:
    """Verify callback is removed for the given channel ID."""

    def test_removes_existing_callback(self, handler: DTMFHandler):
        cb = AsyncMock()
        handler.register_callback("chan-200", cb)
        handler.unregister_callback("chan-200")
        assert "chan-200" not in handler._callbacks

    def test_no_error_when_channel_not_registered(self, handler: DTMFHandler):
        # Should not raise
        handler.unregister_callback("chan-nonexistent")


# ---------------------------------------------------------------------------
# 4. on_dtmf_received() — valid digits
# ---------------------------------------------------------------------------

class TestValidDigitDispatch:
    """Verify registered callback is called with (digit, channel_id) for valid digits."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("digit", list("0123456789*#"))
    async def test_valid_digit_dispatches_to_callback(
        self, handler: DTMFHandler, digit: str
    ):
        cb = AsyncMock()
        handler.register_callback("chan-300", cb)

        await handler.on_dtmf_received(_make_event(digit, "chan-300"))

        cb.assert_awaited_once_with(digit, "chan-300")


# ---------------------------------------------------------------------------
# 5. on_dtmf_received() — invalid digits
# ---------------------------------------------------------------------------

class TestInvalidDigitDiscard:
    """Verify invalid digits are discarded and callback is NOT called."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("digit", ["A", "B", "C", "D"])
    async def test_invalid_digit_not_dispatched(
        self, handler: DTMFHandler, digit: str
    ):
        cb = AsyncMock()
        handler.register_callback("chan-400", cb)

        await handler.on_dtmf_received(_make_event(digit, "chan-400"))

        cb.assert_not_awaited()


# ---------------------------------------------------------------------------
# 6. on_dtmf_received() — no registered callback
# ---------------------------------------------------------------------------

class TestNoCallbackRegistered:
    """Verify digit is discarded gracefully when no callback is registered."""

    @pytest.mark.asyncio
    async def test_digit_discarded_when_no_callback(self, handler: DTMFHandler):
        # No callback registered for this channel — should not raise
        await handler.on_dtmf_received(_make_event("5", "chan-unknown"))

    @pytest.mark.asyncio
    async def test_other_channel_callback_not_invoked(self, handler: DTMFHandler):
        cb = AsyncMock()
        handler.register_callback("chan-500", cb)

        # Send event for a different channel
        await handler.on_dtmf_received(_make_event("3", "chan-other"))

        cb.assert_not_awaited()


# ---------------------------------------------------------------------------
# 7. 500ms callback timeout
# ---------------------------------------------------------------------------

class TestCallbackTimeout:
    """Verify callback exceeding CALLBACK_TIMEOUT (0.5s) is cancelled."""

    @pytest.mark.asyncio
    async def test_slow_callback_is_cancelled(self, handler: DTMFHandler):
        completed = False

        async def slow_cb(digit: str, channel_id: str) -> None:
            nonlocal completed
            await asyncio.sleep(2.0)  # well over 500ms
            completed = True

        handler.register_callback("chan-600", slow_cb)
        await handler.on_dtmf_received(_make_event("7", "chan-600"))

        assert completed is False, (
            "Slow callback should have been cancelled by the 500ms timeout"
        )

    @pytest.mark.asyncio
    async def test_fast_callback_completes_normally(self, handler: DTMFHandler):
        result: dict = {}

        async def fast_cb(digit: str, channel_id: str) -> None:
            result["digit"] = digit
            result["channel"] = channel_id

        handler.register_callback("chan-600", fast_cb)
        await handler.on_dtmf_received(_make_event("4", "chan-600"))

        assert result == {"digit": "4", "channel": "chan-600"}

    def test_callback_timeout_constant_is_half_second(self):
        assert CALLBACK_TIMEOUT == 0.5


# ---------------------------------------------------------------------------
# 8. DTMF routing — multiple channels
# ---------------------------------------------------------------------------

class TestDTMFRouting:
    """Register callbacks for multiple channels, verify correct routing."""

    @pytest.mark.asyncio
    async def test_each_channel_receives_its_own_digit(self, handler: DTMFHandler):
        cb_a = AsyncMock()
        cb_b = AsyncMock()
        cb_c = AsyncMock()

        handler.register_callback("chan-A", cb_a)
        handler.register_callback("chan-B", cb_b)
        handler.register_callback("chan-C", cb_c)

        await handler.on_dtmf_received(_make_event("1", "chan-A"))
        await handler.on_dtmf_received(_make_event("2", "chan-B"))
        await handler.on_dtmf_received(_make_event("3", "chan-C"))

        cb_a.assert_awaited_once_with("1", "chan-A")
        cb_b.assert_awaited_once_with("2", "chan-B")
        cb_c.assert_awaited_once_with("3", "chan-C")

    @pytest.mark.asyncio
    async def test_multiple_digits_to_same_channel(self, handler: DTMFHandler):
        cb = AsyncMock()
        handler.register_callback("chan-multi", cb)

        await handler.on_dtmf_received(_make_event("1", "chan-multi"))
        await handler.on_dtmf_received(_make_event("9", "chan-multi"))
        await handler.on_dtmf_received(_make_event("#", "chan-multi"))

        assert cb.await_count == 3
        cb.assert_any_await("1", "chan-multi")
        cb.assert_any_await("9", "chan-multi")
        cb.assert_any_await("#", "chan-multi")

    @pytest.mark.asyncio
    async def test_unregistered_channel_does_not_affect_others(
        self, handler: DTMFHandler
    ):
        cb_a = AsyncMock()
        cb_b = AsyncMock()

        handler.register_callback("chan-A", cb_a)
        handler.register_callback("chan-B", cb_b)

        # Send digit to unregistered channel
        await handler.on_dtmf_received(_make_event("5", "chan-X"))

        cb_a.assert_not_awaited()
        cb_b.assert_not_awaited()
