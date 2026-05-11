"""Unit tests for Live Control features — Transfers, Live Music, Hold, Mute.

Covers:
- TransferManager: warm_transfer, blind_transfer, complete_warm_transfer,
  cancel_warm_transfer
- ARIManager: play_media, stop_playback, mute_channel, unmute_channel
- Hold flow via ConferenceManager.hold_channel

Requirements: 3.5
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.telephony.transfer_manager import TransferManager, TransferType
from bot.tracking.call_tracker import ActiveCallRecord, CallTracker
from bot.tracking.call_state_manager import CallState, CallStateManager
from bot.conference.manager import Conference, ConferenceManager
from bot.utils.ari_manager import ARIManager


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_active_call(
    call_id: str = "call-1",
    bridge_id: str = "bridge-1",
    target_phone: str = "+15551234567",
) -> ActiveCallRecord:
    """Return a minimal ActiveCallRecord for testing."""
    return ActiveCallRecord(
        call_id=call_id,
        agent_telegram_id=1000,
        agent_phone="6001",
        target_phone=target_phone,
        trunk="main-trunk",
        caller_id_used="+15559876543",
        status="connected",
        bridge_id=bridge_id,
    )


def _make_call_state(
    call_id: str = "call-1",
    agent_channel_id: str = "agent-ch-1",
    bridge_id: str = "bridge-1",
) -> CallState:
    """Return a minimal CallState for testing."""
    return CallState(
        call_id=call_id,
        status="connected",
        agent_channel_id=agent_channel_id,
        target_channel_id="target-ch-1",
        bridge_id=bridge_id,
        trunk="main-trunk",
    )


def _make_conference(bridge_id: str = "bridge-1", participants: int = 2) -> Conference:
    """Return a Conference with the given number of participants."""
    conf = Conference(bridge_id)
    conf.participants = [f"ch-{i}" for i in range(participants)]
    conf.status = "active"
    return conf


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_ari():
    """Create a mock ARIManager."""
    ari = MagicMock(spec=ARIManager)
    ari.originate_call = AsyncMock(return_value="dest-ch-1")
    ari.hangup_channel = AsyncMock(return_value=True)
    ari.play_media = AsyncMock(return_value={"id": "playback-1"})
    ari.stop_playback = AsyncMock(return_value=True)
    ari.mute_channel = AsyncMock(return_value=True)
    ari.unmute_channel = AsyncMock(return_value=True)
    ari.add_channel_to_bridge = AsyncMock(return_value=True)
    ari.remove_channel_from_bridge = AsyncMock(return_value=True)
    ari.register_event_handler = MagicMock()
    ari._request = AsyncMock(return_value={})
    return ari


@pytest.fixture
def mock_conference():
    """Create a mock ConferenceManager."""
    conf = MagicMock(spec=ConferenceManager)
    conf.add_participant = AsyncMock(return_value=True)
    conf.remove_participant = AsyncMock(return_value=True)
    conf.active_conferences = {"bridge-1": _make_conference()}
    return conf


@pytest.fixture
def mock_tracker():
    """Create a mock CallTracker."""
    tracker = MagicMock(spec=CallTracker)
    tracker.get_call = AsyncMock(return_value=_make_active_call())
    tracker._lock = asyncio.Lock()
    tracker._active_calls = {}
    return tracker


@pytest.fixture
def mock_call_state():
    """Create a mock CallStateManager."""
    csm = MagicMock(spec=CallStateManager)
    csm.get_state = AsyncMock(return_value=_make_call_state())
    csm.remove_state = AsyncMock()
    return csm


@pytest.fixture
def mock_whisper():
    """Create a mock WhisperManager."""
    wm = MagicMock()
    wm.play_whisper = AsyncMock(return_value=True)
    return wm


@pytest.fixture
def mock_bot():
    """Create a mock Telegram Bot."""
    bot = MagicMock()
    bot.send_message = AsyncMock()
    return bot


@pytest.fixture
def manager(mock_ari, mock_conference, mock_tracker, mock_call_state, mock_whisper, mock_bot):
    """Create a TransferManager wired to all mocks."""
    return TransferManager(
        ari_manager=mock_ari,
        conference_manager=mock_conference,
        call_tracker=mock_tracker,
        call_state_manager=mock_call_state,
        whisper_manager=mock_whisper,
        bot=mock_bot,
    )


# ---------------------------------------------------------------------------
# 1. Transfers — warm_transfer()
# ---------------------------------------------------------------------------


class TestWarmTransferLiveControl:
    """warm_transfer originates dest, plays whisper, adds to bridge → 3-party.

    Requirements: 3.5, 7.2
    """

    @pytest.mark.asyncio
    async def test_originates_call_to_destination(self, manager, mock_ari):
        """warm_transfer must originate a call to the destination agent."""
        result = await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )

        assert result["success"] is True
        mock_ari.originate_call.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_plays_whisper_on_dest_channel(self, manager, mock_whisper):
        """Whisper should be played on the destination channel."""
        await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )

        mock_whisper.play_whisper.assert_awaited_once()
        call_kwargs = mock_whisper.play_whisper.call_args.kwargs
        assert call_kwargs["channel_id"] == "dest-ch-1"
        assert call_kwargs["template_id"] == "warm_transfer"

    @pytest.mark.asyncio
    async def test_adds_dest_to_bridge_creating_3_party(self, manager, mock_conference):
        """Destination channel should be added to bridge for 3-party call."""
        await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )

        mock_conference.add_participant.assert_awaited_once_with(
            "bridge-1", "dest-ch-1", "transfer_dest"
        )

    @pytest.mark.asyncio
    async def test_returns_success(self, manager):
        """warm_transfer should return success with a transfer_id."""
        result = await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )

        assert result["success"] is True
        assert len(result["transfer_id"]) > 0
        assert "message" in result


# ---------------------------------------------------------------------------
# 2. Transfers — blind_transfer()
# ---------------------------------------------------------------------------


class TestBlindTransferLiveControl:
    """blind_transfer performs atomic swap: add dest, remove originator, hangup.

    Requirements: 3.5, 8.3
    """

    @pytest.mark.asyncio
    async def test_dest_added_to_bridge(self, manager, mock_conference):
        """Destination channel should be added to the bridge."""
        await manager.blind_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
            caller_id="+15559876543",
        )

        mock_conference.add_participant.assert_awaited_once_with(
            "bridge-1", "dest-ch-1", "transfer_dest"
        )

    @pytest.mark.asyncio
    async def test_originator_removed_from_bridge(self, manager, mock_conference):
        """Originator's channel should be removed from the bridge."""
        await manager.blind_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
            caller_id="+15559876543",
        )

        mock_conference.remove_participant.assert_awaited_once_with(
            "bridge-1", "agent-ch-1"
        )

    @pytest.mark.asyncio
    async def test_originator_channel_hung_up(self, manager, mock_ari):
        """Originator's channel should be hung up after swap."""
        await manager.blind_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
            caller_id="+15559876543",
        )

        mock_ari.hangup_channel.assert_awaited_once_with("agent-ch-1")

    @pytest.mark.asyncio
    async def test_returns_success(self, manager):
        """blind_transfer should return success on completion."""
        result = await manager.blind_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
            caller_id="+15559876543",
        )

        assert result["success"] is True


# ---------------------------------------------------------------------------
# 3. Transfers — complete_warm_transfer()
# ---------------------------------------------------------------------------


class TestCompleteWarmTransferLiveControl:
    """complete_warm_transfer removes originator; dest + caller remain.

    Requirements: 3.5, 7.4
    """

    async def _setup_warm_transfer(self, manager):
        """Helper: initiate a warm transfer and return the transfer_id."""
        result = await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )
        return result["transfer_id"]

    @pytest.mark.asyncio
    async def test_originator_removed_from_bridge(self, manager, mock_conference):
        """Originator's channel should be removed from the bridge."""
        transfer_id = await self._setup_warm_transfer(manager)
        mock_conference.remove_participant.reset_mock()

        ok = await manager.complete_warm_transfer(transfer_id)

        assert ok is True
        mock_conference.remove_participant.assert_awaited_once_with(
            "bridge-1", "agent-ch-1"
        )

    @pytest.mark.asyncio
    async def test_dest_and_caller_remain(self, manager, mock_conference, mock_ari):
        """After completion, dest + caller should remain — only originator removed."""
        transfer_id = await self._setup_warm_transfer(manager)
        mock_conference.remove_participant.reset_mock()
        mock_ari.hangup_channel.reset_mock()

        await manager.complete_warm_transfer(transfer_id)

        # Only the originator channel should be hung up
        mock_ari.hangup_channel.assert_awaited_once_with("agent-ch-1")
        # Only the originator should be removed from bridge
        mock_conference.remove_participant.assert_awaited_once_with(
            "bridge-1", "agent-ch-1"
        )

    @pytest.mark.asyncio
    async def test_returns_true_on_success(self, manager):
        """complete_warm_transfer should return True on success."""
        transfer_id = await self._setup_warm_transfer(manager)
        ok = await manager.complete_warm_transfer(transfer_id)
        assert ok is True


# ---------------------------------------------------------------------------
# 4. Transfers — cancel_warm_transfer()
# ---------------------------------------------------------------------------


class TestCancelWarmTransferLiveControl:
    """cancel_warm_transfer removes dest; originator + caller restored.

    Requirements: 3.5, 7.5
    """

    async def _setup_warm_transfer(self, manager):
        """Helper: initiate a warm transfer and return the transfer_id."""
        result = await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )
        return result["transfer_id"]

    @pytest.mark.asyncio
    async def test_dest_removed_from_bridge(self, manager, mock_conference):
        """Destination channel should be removed from the bridge."""
        transfer_id = await self._setup_warm_transfer(manager)
        mock_conference.remove_participant.reset_mock()

        ok = await manager.cancel_warm_transfer(transfer_id)

        assert ok is True
        mock_conference.remove_participant.assert_awaited_once_with(
            "bridge-1", "dest-ch-1"
        )

    @pytest.mark.asyncio
    async def test_dest_channel_hung_up(self, manager, mock_ari):
        """Destination channel should be hung up after cancellation."""
        transfer_id = await self._setup_warm_transfer(manager)
        mock_ari.hangup_channel.reset_mock()

        await manager.cancel_warm_transfer(transfer_id)

        mock_ari.hangup_channel.assert_awaited_once_with("dest-ch-1")

    @pytest.mark.asyncio
    async def test_originator_and_caller_restored(self, manager, mock_call_state):
        """Originator's call state should NOT be removed (they stay on the call)."""
        transfer_id = await self._setup_warm_transfer(manager)

        await manager.cancel_warm_transfer(transfer_id)

        # Originator state should NOT be removed — they remain connected
        mock_call_state.remove_state.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_transfer_context_cleaned_up(self, manager):
        """Transfer context should be removed after cancellation."""
        transfer_id = await self._setup_warm_transfer(manager)

        await manager.cancel_warm_transfer(transfer_id)

        assert transfer_id not in manager._active_transfers


# ---------------------------------------------------------------------------
# 5. Live Music — play_media()
# ---------------------------------------------------------------------------


class TestPlayMedia:
    """ARIManager.play_media sends POST to /ari/channels/{id}/play.

    Requirements: 3.5
    """

    @pytest.mark.asyncio
    async def test_play_media_sends_post_with_media_uri(self):
        """play_media should POST to /ari/channels/{id}/play with media URI."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="user",
            password="pass",
        )
        # Mock the internal _request method
        ari._request = AsyncMock(return_value={"id": "playback-123"})

        result = await ari.play_media("chan-1", "sound:hello-world")

        ari._request.assert_awaited_once_with(
            "POST",
            "/ari/channels/chan-1/play",
            params={"media": "sound:hello-world"},
        )
        assert result is not None
        assert result["id"] == "playback-123"

    @pytest.mark.asyncio
    async def test_play_media_returns_none_on_failure(self):
        """play_media should return None when the ARI request fails."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="user",
            password="pass",
        )
        ari._request = AsyncMock(return_value=None)

        result = await ari.play_media("chan-1", "sound:hello-world")

        assert result is None


# ---------------------------------------------------------------------------
# 6. Live Music — stop_playback()
# ---------------------------------------------------------------------------


class TestStopPlayback:
    """ARIManager.stop_playback sends DELETE to /ari/playbacks/{id}.

    Requirements: 3.5
    """

    @pytest.mark.asyncio
    async def test_stop_playback_sends_delete(self):
        """stop_playback should DELETE /ari/playbacks/{id}."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="user",
            password="pass",
        )
        ari._request = AsyncMock(return_value={})

        result = await ari.stop_playback("playback-123")

        ari._request.assert_awaited_once_with(
            "DELETE",
            "/ari/playbacks/playback-123",
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_stop_playback_returns_false_on_failure(self):
        """stop_playback should return False when the ARI request fails."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="user",
            password="pass",
        )
        ari._request = AsyncMock(return_value=None)

        result = await ari.stop_playback("playback-123")

        assert result is False


# ---------------------------------------------------------------------------
# 7. Hold — play_media with hold music URI
# ---------------------------------------------------------------------------


class TestHoldFlow:
    """Hold flow: play_media() with hold music URI is called on target channel.

    Requirements: 3.5, 10.2
    """

    @pytest.mark.asyncio
    async def test_hold_channel_calls_play_media_with_hold_music(self, mock_ari):
        """hold_channel should call play_media with the hold music URI."""
        conf_mgr = ConferenceManager(ari_manager=mock_ari)

        # Set up: remove_channel_from_bridge succeeds, play_media returns playback
        mock_ari.remove_channel_from_bridge = AsyncMock(return_value=True)
        mock_ari.play_media = AsyncMock(return_value={"id": "pb-hold-1"})

        result = await conf_mgr.hold_channel(
            channel_id="target-ch-1",
            bridge_id="bridge-1",
            music_uri="sound:classical-hold",
        )

        assert result is True
        mock_ari.play_media.assert_awaited_once_with(
            "target-ch-1", "sound:classical-hold"
        )

    @pytest.mark.asyncio
    async def test_hold_channel_uses_default_music_when_none(self, mock_ari):
        """hold_channel should use the first configured hold music when uri is None."""
        mock_ari.remove_channel_from_bridge = AsyncMock(return_value=True)
        mock_ari.play_media = AsyncMock(return_value={"id": "pb-hold-1"})

        conf_mgr = ConferenceManager(ari_manager=mock_ari)

        result = await conf_mgr.hold_channel(
            channel_id="target-ch-1",
            bridge_id="bridge-1",
            music_uri=None,
        )

        assert result is True
        # Should use the first default hold music option
        mock_ari.play_media.assert_awaited_once()
        call_args = mock_ari.play_media.call_args
        assert call_args[0][0] == "target-ch-1"
        # The URI should be one of the default hold music options
        assert call_args[0][1] in ["sound:classical-hold", "sound:jazz-hold", "sound:ambient-hold"]

    @pytest.mark.asyncio
    async def test_hold_channel_removes_from_bridge_first(self, mock_ari):
        """hold_channel should remove the channel from the bridge before playing music."""
        mock_ari.remove_channel_from_bridge = AsyncMock(return_value=True)
        mock_ari.play_media = AsyncMock(return_value={"id": "pb-hold-1"})

        conf_mgr = ConferenceManager(ari_manager=mock_ari)

        await conf_mgr.hold_channel(
            channel_id="target-ch-1",
            bridge_id="bridge-1",
            music_uri="sound:classical-hold",
        )

        mock_ari.remove_channel_from_bridge.assert_awaited_once_with(
            "bridge-1", "target-ch-1"
        )


# ---------------------------------------------------------------------------
# 8. Mute — mute_channel()
# ---------------------------------------------------------------------------


class TestMuteChannel:
    """ARIManager.mute_channel sends POST to /ari/channels/{id}/mute.

    Requirements: 3.5
    """

    @pytest.mark.asyncio
    async def test_mute_channel_sends_post_with_direction(self):
        """mute_channel should POST to /ari/channels/{id}/mute with direction."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="user",
            password="pass",
        )
        ari._request = AsyncMock(return_value={})

        result = await ari.mute_channel("chan-1", direction="both")

        ari._request.assert_awaited_once_with(
            "POST",
            "/ari/channels/chan-1/mute",
            params={"direction": "both"},
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_mute_channel_default_direction_is_both(self):
        """mute_channel should default to direction='both'."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="user",
            password="pass",
        )
        ari._request = AsyncMock(return_value={})

        await ari.mute_channel("chan-1")

        ari._request.assert_awaited_once_with(
            "POST",
            "/ari/channels/chan-1/mute",
            params={"direction": "both"},
        )

    @pytest.mark.asyncio
    async def test_mute_channel_returns_false_on_failure(self):
        """mute_channel should return False when the ARI request fails."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="user",
            password="pass",
        )
        ari._request = AsyncMock(return_value=None)

        result = await ari.mute_channel("chan-1")

        assert result is False


# ---------------------------------------------------------------------------
# 9. Mute — unmute_channel()
# ---------------------------------------------------------------------------


class TestUnmuteChannel:
    """ARIManager.unmute_channel sends DELETE to /ari/channels/{id}/mute.

    Requirements: 3.5
    """

    @pytest.mark.asyncio
    async def test_unmute_channel_sends_delete_with_direction(self):
        """unmute_channel should DELETE /ari/channels/{id}/mute with direction."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="user",
            password="pass",
        )
        ari._request = AsyncMock(return_value={})

        result = await ari.unmute_channel("chan-1", direction="in")

        ari._request.assert_awaited_once_with(
            "DELETE",
            "/ari/channels/chan-1/mute",
            params={"direction": "in"},
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_unmute_channel_default_direction_is_both(self):
        """unmute_channel should default to direction='both'."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="user",
            password="pass",
        )
        ari._request = AsyncMock(return_value={})

        await ari.unmute_channel("chan-1")

        ari._request.assert_awaited_once_with(
            "DELETE",
            "/ari/channels/chan-1/mute",
            params={"direction": "both"},
        )

    @pytest.mark.asyncio
    async def test_unmute_channel_returns_false_on_failure(self):
        """unmute_channel should return False when the ARI request fails."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="user",
            password="pass",
        )
        ari._request = AsyncMock(return_value=None)

        result = await ari.unmute_channel("chan-1")

        assert result is False
