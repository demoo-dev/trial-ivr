"""Unit tests for bot.utils.ari_manager — enhanced ARI manager.

Tests cover:
- Event handler registration and dispatch
- REST helper methods (play_media, mute/unmute, recording, hangup)
- WebSocket reconnection with exponential backoff
- Bridge and channel operations
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio

from bot.utils.ari_manager import ARIManager


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def ari() -> ARIManager:
    """Create an ARIManager instance with test credentials."""
    return ARIManager(
        url="http://localhost:8088",
        username="testuser",
        password="testpass",
        app_name="test_app",
    )


# ---------------------------------------------------------------------------
# Event dispatcher
# ---------------------------------------------------------------------------

class TestEventDispatcher:
    @pytest.mark.asyncio
    async def test_register_and_dispatch(self, ari: ARIManager):
        """Registered handler receives dispatched events."""
        received = []

        async def handler(event):
            received.append(event)

        ari.register_event_handler("StasisStart", handler)

        event = {"type": "StasisStart", "channel": {"id": "ch-1"}}
        await ari._dispatch_event(event)

        assert len(received) == 1
        assert received[0]["type"] == "StasisStart"

    @pytest.mark.asyncio
    async def test_multiple_handlers_same_event(self, ari: ARIManager):
        """Multiple handlers for the same event type all get called."""
        calls_a = []
        calls_b = []

        async def handler_a(event):
            calls_a.append(event)

        async def handler_b(event):
            calls_b.append(event)

        ari.register_event_handler("ChannelDtmfReceived", handler_a)
        ari.register_event_handler("ChannelDtmfReceived", handler_b)

        event = {"type": "ChannelDtmfReceived", "digit": "5"}
        await ari._dispatch_event(event)

        assert len(calls_a) == 1
        assert len(calls_b) == 1

    @pytest.mark.asyncio
    async def test_unregister_handler(self, ari: ARIManager):
        """Unregistered handler no longer receives events."""
        received = []

        async def handler(event):
            received.append(event)

        ari.register_event_handler("StasisEnd", handler)
        ari.unregister_event_handler("StasisEnd", handler)

        await ari._dispatch_event({"type": "StasisEnd"})
        assert len(received) == 0

    @pytest.mark.asyncio
    async def test_dispatch_no_handlers(self, ari: ARIManager):
        """Dispatching an event with no handlers does not raise."""
        await ari._dispatch_event({"type": "UnknownEvent"})

    @pytest.mark.asyncio
    async def test_handler_exception_does_not_break_dispatch(self, ari: ARIManager):
        """A failing handler does not prevent other handlers from running."""
        received = []

        async def bad_handler(event):
            raise RuntimeError("boom")

        async def good_handler(event):
            received.append(event)

        ari.register_event_handler("PlaybackFinished", bad_handler)
        ari.register_event_handler("PlaybackFinished", good_handler)

        await ari._dispatch_event({"type": "PlaybackFinished"})
        assert len(received) == 1

    @pytest.mark.asyncio
    async def test_unregister_nonexistent_handler(self, ari: ARIManager):
        """Unregistering a handler that was never registered does not raise."""
        async def handler(event):
            pass

        # Should not raise
        ari.unregister_event_handler("StasisStart", handler)


# ---------------------------------------------------------------------------
# REST methods — mocked HTTP
# ---------------------------------------------------------------------------

class TestRESTMethods:
    """Test REST methods by mocking the internal _request helper."""

    @pytest.mark.asyncio
    async def test_play_media_success(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={"id": "playback-1"})

        result = await ari.play_media("ch-1", "sound:hello-world")

        assert result == {"id": "playback-1"}
        ari._request.assert_called_once_with(
            "POST",
            "/ari/channels/ch-1/play",
            params={"media": "sound:hello-world"},
        )

    @pytest.mark.asyncio
    async def test_play_media_failure(self, ari: ARIManager):
        ari._request = AsyncMock(return_value=None)

        result = await ari.play_media("ch-1", "sound:missing")
        assert result is None

    @pytest.mark.asyncio
    async def test_mute_channel(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={})

        result = await ari.mute_channel("ch-1")

        assert result is True
        ari._request.assert_called_once_with(
            "POST",
            "/ari/channels/ch-1/mute",
            params={"direction": "both"},
        )

    @pytest.mark.asyncio
    async def test_mute_channel_failure(self, ari: ARIManager):
        ari._request = AsyncMock(return_value=None)
        assert await ari.mute_channel("ch-1") is False

    @pytest.mark.asyncio
    async def test_unmute_channel(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={})

        result = await ari.unmute_channel("ch-1", direction="in")

        assert result is True
        ari._request.assert_called_once_with(
            "DELETE",
            "/ari/channels/ch-1/mute",
            params={"direction": "in"},
        )

    @pytest.mark.asyncio
    async def test_unmute_channel_failure(self, ari: ARIManager):
        ari._request = AsyncMock(return_value=None)
        assert await ari.unmute_channel("ch-1") is False

    @pytest.mark.asyncio
    async def test_start_recording(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={"name": "rec-1"})

        result = await ari.start_recording("bridge-1", "rec-1", "wav")

        assert result == {"name": "rec-1"}
        ari._request.assert_called_once_with(
            "POST",
            "/ari/bridges/bridge-1/record",
            params={"name": "rec-1", "format": "wav", "ifExists": "overwrite"},
        )

    @pytest.mark.asyncio
    async def test_start_recording_failure(self, ari: ARIManager):
        ari._request = AsyncMock(return_value=None)
        assert await ari.start_recording("bridge-1", "rec-1") is None

    @pytest.mark.asyncio
    async def test_stop_recording(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={})

        result = await ari.stop_recording("rec-1")

        assert result is True
        ari._request.assert_called_once_with(
            "POST",
            "/ari/recordings/live/rec-1/stop",
        )

    @pytest.mark.asyncio
    async def test_stop_recording_failure(self, ari: ARIManager):
        ari._request = AsyncMock(return_value=None)
        assert await ari.stop_recording("rec-1") is False

    @pytest.mark.asyncio
    async def test_hangup_channel(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={})

        result = await ari.hangup_channel("ch-1")

        assert result is True
        ari._request.assert_called_once_with(
            "DELETE",
            "/ari/channels/ch-1",
            params={"reason": "normal"},
        )

    @pytest.mark.asyncio
    async def test_hangup_channel_custom_reason(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={})

        result = await ari.hangup_channel("ch-1", reason="busy")

        assert result is True
        ari._request.assert_called_once_with(
            "DELETE",
            "/ari/channels/ch-1",
            params={"reason": "busy"},
        )

    @pytest.mark.asyncio
    async def test_hangup_channel_failure(self, ari: ARIManager):
        ari._request = AsyncMock(return_value=None)
        assert await ari.hangup_channel("ch-1") is False


# ---------------------------------------------------------------------------
# Bridge operations
# ---------------------------------------------------------------------------

class TestBridgeOperations:
    @pytest.mark.asyncio
    async def test_create_bridge(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={"id": "br-1"})

        result = await ari.create_bridge("br-1")

        assert result == {"id": "br-1"}
        assert "br-1" in ari.active_bridges

    @pytest.mark.asyncio
    async def test_create_bridge_failure(self, ari: ARIManager):
        ari._request = AsyncMock(return_value=None)

        result = await ari.create_bridge("br-1")

        assert result is None
        assert "br-1" not in ari.active_bridges

    @pytest.mark.asyncio
    async def test_destroy_bridge(self, ari: ARIManager):
        ari.active_bridges["br-1"] = {"id": "br-1"}
        ari._request = AsyncMock(return_value={})

        result = await ari.destroy_bridge("br-1")

        assert result is True
        assert "br-1" not in ari.active_bridges

    @pytest.mark.asyncio
    async def test_add_channel_to_bridge(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={})

        result = await ari.add_channel_to_bridge("br-1", "ch-1")
        assert result is True

    @pytest.mark.asyncio
    async def test_remove_channel_from_bridge(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={})

        result = await ari.remove_channel_from_bridge("br-1", "ch-1")
        assert result is True


# ---------------------------------------------------------------------------
# Originate call
# ---------------------------------------------------------------------------

class TestOriginateCall:
    @pytest.mark.asyncio
    async def test_originate_call_success(self, ari: ARIManager):
        ari._request = AsyncMock(return_value={"id": "ch-new"})

        channel_id = await ari.originate_call(
            endpoint="PJSIP/1001",
            extension="100",
            context="default",
        )

        assert channel_id == "ch-new"

    @pytest.mark.asyncio
    async def test_originate_call_failure(self, ari: ARIManager):
        ari._request = AsyncMock(return_value=None)

        channel_id = await ari.originate_call(
            endpoint="PJSIP/1001",
            extension="100",
            context="default",
        )

        assert channel_id is None


# ---------------------------------------------------------------------------
# WebSocket reconnection backoff
# ---------------------------------------------------------------------------

class TestWebSocketReconnection:
    @pytest.mark.asyncio
    async def test_backoff_increases_on_failure(self, ari: ARIManager):
        """Verify exponential backoff increases up to the max."""
        connect_attempts = []
        sleep_durations = []

        original_sleep = asyncio.sleep

        async def mock_ws_connect(*args, **kwargs):
            connect_attempts.append(1)
            raise ConnectionError("refused")

        async def mock_sleep(duration):
            sleep_durations.append(duration)
            # Stop after a few attempts
            if len(sleep_durations) >= 4:
                ari._running = False

        ari._running = True

        with patch.object(ari, "_ensure_http_session") as mock_session:
            mock_client = AsyncMock()
            mock_client.ws_connect = mock_ws_connect
            mock_session.return_value = mock_client

            with patch("asyncio.sleep", side_effect=mock_sleep):
                await ari._ws_loop()

        # Verify backoff progression: 1, 2, 4, 8
        assert len(sleep_durations) == 4
        assert sleep_durations[0] == pytest.approx(1.0)
        assert sleep_durations[1] == pytest.approx(2.0)
        assert sleep_durations[2] == pytest.approx(4.0)
        assert sleep_durations[3] == pytest.approx(8.0)

    @pytest.mark.asyncio
    async def test_backoff_caps_at_max(self, ari: ARIManager):
        """Backoff should not exceed _BACKOFF_MAX (30s)."""
        sleep_durations = []

        async def mock_ws_connect(*args, **kwargs):
            raise ConnectionError("refused")

        async def mock_sleep(duration):
            sleep_durations.append(duration)
            if len(sleep_durations) >= 8:
                ari._running = False

        ari._running = True

        with patch.object(ari, "_ensure_http_session") as mock_session:
            mock_client = AsyncMock()
            mock_client.ws_connect = mock_ws_connect
            mock_session.return_value = mock_client

            with patch("asyncio.sleep", side_effect=mock_sleep):
                await ari._ws_loop()

        # All durations should be <= 30
        for d in sleep_durations:
            assert d <= 30.0

        # The last few should be exactly 30
        assert sleep_durations[-1] == pytest.approx(30.0)

    @pytest.mark.asyncio
    async def test_backoff_resets_on_successful_connect(self, ari: ARIManager):
        """After a successful connection, backoff resets to base."""
        sleep_durations = []
        attempt = 0

        async def mock_ws_connect(*args, **kwargs):
            nonlocal attempt
            attempt += 1
            if attempt <= 2:
                raise ConnectionError("refused")
            # Third attempt succeeds — return a mock WS that immediately closes
            mock_ws = AsyncMock()
            mock_ws.closed = False

            async def mock_iter(self_ws):
                # Yield a CLOSE message to exit the read loop
                msg = MagicMock()
                msg.type = MagicMock()
                # Use a sentinel to trigger break
                return
                yield  # make it a generator

            mock_ws.__aiter__ = lambda self: mock_iter(self)
            return mock_ws

        async def mock_sleep(duration):
            sleep_durations.append(duration)
            if len(sleep_durations) >= 5:
                ari._running = False

        ari._running = True

        with patch.object(ari, "_ensure_http_session") as mock_session:
            mock_client = AsyncMock()
            mock_client.ws_connect = mock_ws_connect
            mock_session.return_value = mock_client

            with patch("asyncio.sleep", side_effect=mock_sleep):
                await ari._ws_loop()

        # First two failures: backoff 1.0, 2.0
        # Then success resets backoff, next failure: 1.0 again
        assert sleep_durations[0] == pytest.approx(1.0)
        assert sleep_durations[1] == pytest.approx(2.0)
        # After successful connect + disconnect, backoff resets
        assert sleep_durations[2] == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# Connect / disconnect lifecycle
# ---------------------------------------------------------------------------

class TestLifecycle:
    @pytest.mark.asyncio
    async def test_connect_starts_ws_task(self, ari: ARIManager):
        """connect() should create a background WebSocket task."""
        with patch.object(ari, "_ws_loop", new_callable=AsyncMock):
            result = await ari.connect()

        assert result is True
        assert ari._running is True
        assert ari._ws_task is not None

        # Clean up
        ari._running = False
        ari._ws_task.cancel()
        try:
            await ari._ws_task
        except asyncio.CancelledError:
            pass

    @pytest.mark.asyncio
    async def test_disconnect_stops_ws(self, ari: ARIManager):
        """disconnect() should stop the WebSocket loop and close sessions."""
        with patch.object(ari, "_ws_loop", new_callable=AsyncMock):
            await ari.connect()

        await ari.disconnect()

        assert ari._running is False

    @pytest.mark.asyncio
    async def test_cleanup_destroys_bridges_and_disconnects(self, ari: ARIManager):
        """cleanup() should destroy all bridges then disconnect."""
        ari._request = AsyncMock(return_value={})
        ari.active_bridges = {"br-1": {}, "br-2": {}}

        with patch.object(ari, "_ws_loop", new_callable=AsyncMock):
            await ari.connect()

        await ari.cleanup()

        assert len(ari.active_bridges) == 0
        assert ari._running is False
