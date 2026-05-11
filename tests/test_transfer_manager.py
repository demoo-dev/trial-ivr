"""Unit tests for bot.telephony.transfer_manager — TransferManager.

Covers:
- Warm transfer creates 3-party call and complete removes originator
- Blind transfer swaps originator for destination
- Add party rejects when at 4 participants
- Cancel warm transfer restores 2-party call
- 30-second timeout cancellation for both transfer types

Requirements: 7.2, 7.4, 7.5, 8.3, 8.4, 9.3, 9.4
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.telephony.transfer_manager import TransferManager, TransferType
from bot.tracking.call_tracker import ActiveCallRecord
from bot.tracking.call_state_manager import CallState
from bot.conference.manager import Conference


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
    ari = MagicMock()
    ari.originate_call = AsyncMock(return_value="dest-ch-1")
    ari.hangup_channel = AsyncMock(return_value=True)
    return ari


@pytest.fixture
def mock_conference():
    """Create a mock ConferenceManager."""
    conf = MagicMock()
    conf.add_participant = AsyncMock(return_value=True)
    conf.remove_participant = AsyncMock(return_value=True)
    conf.active_conferences = {"bridge-1": _make_conference()}
    return conf


@pytest.fixture
def mock_tracker():
    """Create a mock CallTracker."""
    tracker = MagicMock()
    tracker.get_call = AsyncMock(return_value=_make_active_call())
    tracker._lock = asyncio.Lock()
    tracker._active_calls = {}
    return tracker


@pytest.fixture
def mock_call_state():
    """Create a mock CallStateManager."""
    csm = MagicMock()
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
# Warm transfer — creates 3-party call (Req 7.2)
# ---------------------------------------------------------------------------


class TestWarmTransfer:
    """warm_transfer should originate dest, play whisper, add to bridge.

    Requirements: 7.2, 7.5, 23.3
    """

    @pytest.mark.asyncio
    async def test_originate_call_called_for_destination(self, manager, mock_ari):
        """originate_call must be called to reach the destination agent."""
        result = await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )

        assert result["success"] is True
        mock_ari.originate_call.assert_awaited_once()
        call_args = mock_ari.originate_call.call_args
        assert "7001" in call_args.kwargs.get("endpoint", call_args[0][0] if call_args[0] else "")

    @pytest.mark.asyncio
    async def test_whisper_played_with_warm_transfer_template(self, manager, mock_whisper):
        """Whisper should be played with the warm_transfer template."""
        await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )

        mock_whisper.play_whisper.assert_awaited_once()
        call_kwargs = mock_whisper.play_whisper.call_args.kwargs
        assert call_kwargs.get("template_id") == "warm_transfer"
        assert call_kwargs.get("channel_id") == "dest-ch-1"

    @pytest.mark.asyncio
    async def test_add_participant_called_on_bridge(self, manager, mock_conference):
        """Destination channel should be added to the existing bridge."""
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
    async def test_transfer_id_returned(self, manager):
        """A non-empty transfer_id should be returned on success."""
        result = await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )

        assert result["success"] is True
        assert len(result["transfer_id"]) > 0


# ---------------------------------------------------------------------------
# Complete warm transfer — removes originator (Req 7.4)
# ---------------------------------------------------------------------------


class TestCompleteWarmTransfer:
    """complete_warm_transfer should remove originator from bridge.

    Requirements: 7.4, 20.2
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
    async def test_remove_participant_called_for_originator(
        self, manager, mock_conference, mock_call_state
    ):
        """Originator's channel should be removed from the bridge."""
        transfer_id = await self._setup_warm_transfer(manager)
        mock_conference.remove_participant.reset_mock()

        ok = await manager.complete_warm_transfer(transfer_id)

        assert ok is True
        mock_conference.remove_participant.assert_awaited_once_with(
            "bridge-1", "agent-ch-1"
        )

    @pytest.mark.asyncio
    async def test_hangup_channel_called_for_originator(
        self, manager, mock_ari, mock_call_state
    ):
        """Originator's channel should be hung up after removal."""
        transfer_id = await self._setup_warm_transfer(manager)
        mock_ari.hangup_channel.reset_mock()

        await manager.complete_warm_transfer(transfer_id)

        mock_ari.hangup_channel.assert_awaited_once_with("agent-ch-1")

    @pytest.mark.asyncio
    async def test_originator_call_state_removed(
        self, manager, mock_call_state
    ):
        """Originator's call state should be removed after transfer."""
        transfer_id = await self._setup_warm_transfer(manager)

        await manager.complete_warm_transfer(transfer_id)

        mock_call_state.remove_state.assert_awaited_once_with(1000)

    @pytest.mark.asyncio
    async def test_nonexistent_transfer_returns_false(self, manager):
        """Completing a non-existent transfer should return False."""
        ok = await manager.complete_warm_transfer("nonexistent-transfer")
        assert ok is False


# ---------------------------------------------------------------------------
# Blind transfer — swaps originator for destination (Req 8.3)
# ---------------------------------------------------------------------------


class TestBlindTransfer:
    """blind_transfer should add dest and remove originator atomically.

    Requirements: 8.3, 8.4, 8.5, 23.4
    """

    @pytest.mark.asyncio
    async def test_originate_call_called_for_destination(self, manager, mock_ari):
        """originate_call must be called to reach the destination agent."""
        result = await manager.blind_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
            caller_id="+15559876543",
        )

        assert result["success"] is True
        mock_ari.originate_call.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_add_participant_called_for_destination(self, manager, mock_conference):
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
    async def test_remove_participant_called_for_originator(
        self, manager, mock_conference, mock_call_state
    ):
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
    async def test_hangup_channel_called_for_originator(
        self, manager, mock_ari, mock_call_state
    ):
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
    async def test_originator_call_state_removed(
        self, manager, mock_call_state
    ):
        """Originator's call state should be removed after blind transfer."""
        await manager.blind_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
            caller_id="+15559876543",
        )

        mock_call_state.remove_state.assert_awaited_once_with(1000)


# ---------------------------------------------------------------------------
# Add party — rejects at 4 participants (Req 9.3, 9.4)
# ---------------------------------------------------------------------------


class TestAddPartyRejectsAtMax:
    """add_party should reject when conference already has 4 participants.

    Requirements: 9.3, 9.4
    """

    @pytest.mark.asyncio
    async def test_returns_failure_at_max_participants(self, manager, mock_conference):
        """add_party should return success=False when at 4 participants."""
        # Set up conference with 4 participants
        conf = _make_conference(participants=4)
        mock_conference.active_conferences = {"bridge-1": conf}

        # Also need to make _resolve_bridge_id find the bridge
        # We do this by adding an active transfer context for the call
        manager._active_transfers["existing"] = MagicMock(
            call_id="call-1", bridge_id="bridge-1"
        )

        result = await manager.add_party(
            call_id="call-1",
            initiator_telegram_id=1000,
            new_party_telegram_id=3000,
            new_party_phone="8001",
            trunk="main-trunk",
        )

        assert result["success"] is False
        assert "Maximum participant limit" in result["message"] or "limit" in result["message"].lower()

    @pytest.mark.asyncio
    async def test_no_originate_when_at_max(self, manager, mock_ari, mock_conference):
        """No call should be originated when at max participants."""
        conf = _make_conference(participants=4)
        mock_conference.active_conferences = {"bridge-1": conf}

        manager._active_transfers["existing"] = MagicMock(
            call_id="call-1", bridge_id="bridge-1"
        )

        await manager.add_party(
            call_id="call-1",
            initiator_telegram_id=1000,
            new_party_telegram_id=3000,
            new_party_phone="8001",
            trunk="main-trunk",
        )

        mock_ari.originate_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_add_party_succeeds_below_max(self, manager, mock_conference):
        """add_party should succeed when below 4 participants."""
        conf = _make_conference(participants=2)
        mock_conference.active_conferences = {"bridge-1": conf}

        manager._active_transfers["existing"] = MagicMock(
            call_id="call-1", bridge_id="bridge-1"
        )

        result = await manager.add_party(
            call_id="call-1",
            initiator_telegram_id=1000,
            new_party_telegram_id=3000,
            new_party_phone="8001",
            trunk="main-trunk",
        )

        assert result["success"] is True


# ---------------------------------------------------------------------------
# Cancel warm transfer — restores 2-party call (Req 7.5)
# ---------------------------------------------------------------------------


class TestCancelWarmTransfer:
    """cancel_warm_transfer should remove dest and restore 2-party call.

    Requirements: 7.5, 10.6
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
    async def test_remove_participant_called_for_destination(
        self, manager, mock_conference
    ):
        """Destination channel should be removed from the bridge."""
        transfer_id = await self._setup_warm_transfer(manager)
        mock_conference.remove_participant.reset_mock()

        ok = await manager.cancel_warm_transfer(transfer_id)

        assert ok is True
        mock_conference.remove_participant.assert_awaited_once_with(
            "bridge-1", "dest-ch-1"
        )

    @pytest.mark.asyncio
    async def test_hangup_channel_called_for_destination(
        self, manager, mock_ari
    ):
        """Destination channel should be hung up after cancellation."""
        transfer_id = await self._setup_warm_transfer(manager)
        mock_ari.hangup_channel.reset_mock()

        await manager.cancel_warm_transfer(transfer_id)

        mock_ari.hangup_channel.assert_awaited_once_with("dest-ch-1")

    @pytest.mark.asyncio
    async def test_transfer_context_cleaned_up(self, manager):
        """Transfer context should be removed after cancellation."""
        transfer_id = await self._setup_warm_transfer(manager)

        await manager.cancel_warm_transfer(transfer_id)

        assert transfer_id not in manager._active_transfers

    @pytest.mark.asyncio
    async def test_nonexistent_transfer_returns_false(self, manager):
        """Cancelling a non-existent transfer should return False."""
        ok = await manager.cancel_warm_transfer("nonexistent-transfer")
        assert ok is False


# ---------------------------------------------------------------------------
# 30-second timeout cancellation (Req 7.5, 8.4)
# ---------------------------------------------------------------------------


class TestTransferTimeout:
    """Transfer should fail gracefully on 30-second answer timeout.

    Requirements: 7.5, 8.4
    """

    @pytest.mark.asyncio
    async def test_warm_transfer_timeout_returns_failure(self, manager, mock_ari):
        """Warm transfer should return success=False on timeout."""
        mock_ari.originate_call = AsyncMock(side_effect=asyncio.TimeoutError)

        result = await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )

        assert result["success"] is False
        assert "30 seconds" in result["message"] or "did not answer" in result["message"]

    @pytest.mark.asyncio
    async def test_blind_transfer_timeout_returns_failure(self, manager, mock_ari):
        """Blind transfer should return success=False on timeout."""
        mock_ari.originate_call = AsyncMock(side_effect=asyncio.TimeoutError)

        result = await manager.blind_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
            caller_id="+15559876543",
        )

        assert result["success"] is False
        assert "30 seconds" in result["message"] or "did not answer" in result["message"]

    @pytest.mark.asyncio
    async def test_warm_transfer_timeout_notifies_agent(self, manager, mock_ari, mock_bot):
        """Agent should be notified when warm transfer times out."""
        mock_ari.originate_call = AsyncMock(side_effect=asyncio.TimeoutError)

        await manager.warm_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )

        mock_bot.send_message.assert_awaited_once()
        call_kwargs = mock_bot.send_message.call_args.kwargs
        assert call_kwargs["chat_id"] == 1000
        assert "7001" in call_kwargs["text"]

    @pytest.mark.asyncio
    async def test_blind_transfer_timeout_notifies_agent(self, manager, mock_ari, mock_bot):
        """Agent should be notified when blind transfer times out."""
        mock_ari.originate_call = AsyncMock(side_effect=asyncio.TimeoutError)

        await manager.blind_transfer(
            call_id="call-1",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
            caller_id="+15559876543",
        )

        mock_bot.send_message.assert_awaited_once()
        call_kwargs = mock_bot.send_message.call_args.kwargs
        assert call_kwargs["chat_id"] == 1000

    @pytest.mark.asyncio
    async def test_warm_transfer_inactive_call_returns_failure(self, manager, mock_tracker):
        """Warm transfer should fail when the call is not active."""
        mock_tracker.get_call = AsyncMock(return_value=None)

        result = await manager.warm_transfer(
            call_id="nonexistent-call",
            originator_telegram_id=1000,
            destination_telegram_id=2000,
            destination_phone="7001",
            trunk="main-trunk",
        )

        assert result["success"] is False
        assert "not active" in result["message"]
