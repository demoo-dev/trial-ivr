"""Unit tests for bot.telephony.call_patcher — CallPatcher.

Covers:
- patch_into_call with listen-only mode mutes inbound direction
- patch_into_call with full-participation mode (no mute)
- switch_mode toggles mute/unmute correctly
- leave_call removes patcher without affecting other participants
- Rejection when target call is not active
- Rejection when user is not a registered agent

Requirements: 4.1, 4.2, 4.3, 4.5, 5.2, 5.3, 5.4, 6.2, 6.3
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.telephony.call_patcher import CallPatcher, PatchMode, PatchSession
from bot.tracking.call_tracker import ActiveCallRecord
from bot.conference.manager import Conference


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_active_call(call_id: str = "call-1", bridge_id: str = "bridge-1") -> ActiveCallRecord:
    """Return a minimal ActiveCallRecord for testing."""
    return ActiveCallRecord(
        call_id=call_id,
        agent_telegram_id=1000,
        agent_phone="6001",
        target_phone="+15551234567",
        trunk="main-trunk",
        caller_id_used="+15559876543",
        status="connected",
        bridge_id=bridge_id,
    )


def _make_agent_mock(telegram_id: int = 99999, username: str = "patcher_agent"):
    """Return a mock Agent ORM object."""
    agent = MagicMock()
    agent.telegram_id = telegram_id
    agent.username = username
    return agent


def _mock_db_session(agent=None):
    """Build a mock async context manager for get_session.

    When ``agent`` is provided, the session's ``execute`` will return a
    result whose ``scalar_one_or_none`` yields that agent.  When
    ``agent`` is ``None``, ``scalar_one_or_none`` returns ``None``.
    """
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = agent

    mock_session = MagicMock()
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_session.add = MagicMock()
    mock_session.commit = AsyncMock()

    mock_ctx = MagicMock()
    mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
    mock_ctx.__aexit__ = AsyncMock(return_value=False)
    return mock_ctx, mock_session


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_ari():
    """Create a mock ARIManager."""
    ari = MagicMock()
    ari.originate_call = AsyncMock(return_value="patcher-ch-1")
    ari.mute_channel = AsyncMock(return_value=True)
    ari.unmute_channel = AsyncMock(return_value=True)
    ari.hangup_channel = AsyncMock(return_value=True)
    return ari


@pytest.fixture
def mock_conference():
    """Create a mock ConferenceManager."""
    conf = MagicMock()
    conf.add_participant = AsyncMock(return_value=True)
    conf.remove_participant = AsyncMock(return_value=True)
    return conf


@pytest.fixture
def mock_tracker():
    """Create a mock CallTracker."""
    tracker = MagicMock()
    tracker.get_call = AsyncMock(return_value=_make_active_call())
    return tracker


@pytest.fixture
def mock_call_state():
    """Create a mock CallStateManager."""
    return MagicMock()


@pytest.fixture
def mock_bot():
    """Create a mock Telegram Bot."""
    bot = MagicMock()
    bot.send_message = AsyncMock()
    return bot


@pytest.fixture
def patcher(mock_ari, mock_conference, mock_tracker, mock_call_state, mock_bot):
    """Create a CallPatcher wired to all mocks."""
    return CallPatcher(
        ari_manager=mock_ari,
        conference_manager=mock_conference,
        call_tracker=mock_tracker,
        call_state_manager=mock_call_state,
        bot=mock_bot,
    )


# ---------------------------------------------------------------------------
# patch_into_call — listen-only mode
# ---------------------------------------------------------------------------


class TestPatchListenOnly:
    """patch_into_call with listen-only mode should mute inbound.

    Requirements: 4.1, 4.2, 4.5, 6.2, 6.3
    """

    @pytest.mark.asyncio
    async def test_mute_channel_called_with_direction_in(self, patcher, mock_ari):
        """In listen-only mode, mute_channel must be called with direction='in'."""
        agent = _make_agent_mock()
        mock_ctx, _ = _mock_db_session(agent)

        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            result = await patcher.patch_into_call(
                call_id="call-1",
                patcher_telegram_id=99999,
                patcher_phone="7001",
                mode=PatchMode.LISTEN_ONLY,
            )

        assert result["success"] is True
        mock_ari.mute_channel.assert_awaited_once_with("patcher-ch-1", direction="in")

    @pytest.mark.asyncio
    async def test_returns_success_and_session_id(self, patcher):
        """Successful listen-only patch should return success=True and a session_id."""
        agent = _make_agent_mock()
        mock_ctx, _ = _mock_db_session(agent)

        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            result = await patcher.patch_into_call(
                call_id="call-1",
                patcher_telegram_id=99999,
                patcher_phone="7001",
                mode=PatchMode.LISTEN_ONLY,
            )

        assert result["success"] is True
        assert len(result["session_id"]) > 0

    @pytest.mark.asyncio
    async def test_participant_added_to_bridge(self, patcher, mock_conference):
        """Patcher channel should be added to the target call's bridge."""
        agent = _make_agent_mock()
        mock_ctx, _ = _mock_db_session(agent)

        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            await patcher.patch_into_call(
                call_id="call-1",
                patcher_telegram_id=99999,
                patcher_phone="7001",
                mode=PatchMode.LISTEN_ONLY,
            )

        mock_conference.add_participant.assert_awaited_once_with(
            "bridge-1", "patcher-ch-1", "patcher"
        )


# ---------------------------------------------------------------------------
# patch_into_call — full-participation mode
# ---------------------------------------------------------------------------


class TestPatchFullParticipation:
    """patch_into_call with full-participation mode should NOT mute.

    Requirements: 4.1, 4.3
    """

    @pytest.mark.asyncio
    async def test_mute_channel_not_called(self, patcher, mock_ari):
        """In full-participation mode, mute_channel must NOT be called."""
        agent = _make_agent_mock()
        mock_ctx, _ = _mock_db_session(agent)

        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            result = await patcher.patch_into_call(
                call_id="call-1",
                patcher_telegram_id=99999,
                patcher_phone="7001",
                mode=PatchMode.FULL_PARTICIPATION,
            )

        assert result["success"] is True
        mock_ari.mute_channel.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_participant_added_to_bridge(self, patcher, mock_conference):
        """Patcher channel should still be added to the bridge in full mode."""
        agent = _make_agent_mock()
        mock_ctx, _ = _mock_db_session(agent)

        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            result = await patcher.patch_into_call(
                call_id="call-1",
                patcher_telegram_id=99999,
                patcher_phone="7001",
                mode=PatchMode.FULL_PARTICIPATION,
            )

        assert result["success"] is True
        mock_conference.add_participant.assert_awaited_once_with(
            "bridge-1", "patcher-ch-1", "patcher"
        )


# ---------------------------------------------------------------------------
# switch_mode
# ---------------------------------------------------------------------------


class TestSwitchMode:
    """switch_mode should toggle mute/unmute on the patcher channel.

    Requirements: 5.2, 5.3
    """

    async def _create_session(self, patcher, mode=PatchMode.LISTEN_ONLY):
        """Helper: patch into a call and return the session_id."""
        agent = _make_agent_mock()
        mock_ctx, _ = _mock_db_session(agent)

        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            result = await patcher.patch_into_call(
                call_id="call-1",
                patcher_telegram_id=99999,
                patcher_phone="7001",
                mode=mode,
            )
        return result["session_id"]

    @pytest.mark.asyncio
    async def test_switch_listen_to_full_unmutes(self, patcher, mock_ari):
        """Switching from listen-only to full should unmute the channel."""
        session_id = await self._create_session(patcher, PatchMode.LISTEN_ONLY)
        mock_ari.unmute_channel.reset_mock()

        mock_ctx, _ = _mock_db_session(_make_agent_mock())
        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            ok = await patcher.switch_mode(session_id, PatchMode.FULL_PARTICIPATION)

        assert ok is True
        mock_ari.unmute_channel.assert_awaited_once_with("patcher-ch-1", direction="in")

    @pytest.mark.asyncio
    async def test_switch_full_to_listen_mutes(self, patcher, mock_ari):
        """Switching from full to listen-only should mute the channel."""
        session_id = await self._create_session(patcher, PatchMode.FULL_PARTICIPATION)
        mock_ari.mute_channel.reset_mock()

        mock_ctx, _ = _mock_db_session(_make_agent_mock())
        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            ok = await patcher.switch_mode(session_id, PatchMode.LISTEN_ONLY)

        assert ok is True
        mock_ari.mute_channel.assert_awaited_once_with("patcher-ch-1", direction="in")

    @pytest.mark.asyncio
    async def test_switch_same_mode_is_noop(self, patcher, mock_ari):
        """Switching to the same mode should succeed without ARI calls."""
        session_id = await self._create_session(patcher, PatchMode.LISTEN_ONLY)
        mock_ari.mute_channel.reset_mock()
        mock_ari.unmute_channel.reset_mock()

        ok = await patcher.switch_mode(session_id, PatchMode.LISTEN_ONLY)

        assert ok is True
        mock_ari.mute_channel.assert_not_awaited()
        mock_ari.unmute_channel.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_switch_unknown_session_returns_false(self, patcher):
        """Switching mode on a non-existent session should return False."""
        ok = await patcher.switch_mode("nonexistent-session", PatchMode.FULL_PARTICIPATION)
        assert ok is False


# ---------------------------------------------------------------------------
# leave_call
# ---------------------------------------------------------------------------


class TestLeaveCall:
    """leave_call should remove patcher without affecting other participants.

    Requirements: 5.4
    """

    async def _create_session(self, patcher):
        """Helper: patch into a call and return the session_id."""
        agent = _make_agent_mock()
        mock_ctx, _ = _mock_db_session(agent)

        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            result = await patcher.patch_into_call(
                call_id="call-1",
                patcher_telegram_id=99999,
                patcher_phone="7001",
                mode=PatchMode.LISTEN_ONLY,
            )
        return result["session_id"]

    @pytest.mark.asyncio
    async def test_remove_participant_called(self, patcher, mock_conference):
        """leave_call should call remove_participant on the conference."""
        session_id = await self._create_session(patcher)
        mock_conference.remove_participant.reset_mock()

        mock_ctx, _ = _mock_db_session()
        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            ok = await patcher.leave_call(session_id)

        assert ok is True
        mock_conference.remove_participant.assert_awaited_once_with(
            "bridge-1", "patcher-ch-1"
        )

    @pytest.mark.asyncio
    async def test_hangup_channel_called(self, patcher, mock_ari):
        """leave_call should hang up the patcher's channel."""
        session_id = await self._create_session(patcher)
        mock_ari.hangup_channel.reset_mock()

        mock_ctx, _ = _mock_db_session()
        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            await patcher.leave_call(session_id)

        mock_ari.hangup_channel.assert_awaited_once_with("patcher-ch-1")

    @pytest.mark.asyncio
    async def test_session_removed_after_leave(self, patcher):
        """After leaving, the session should no longer exist."""
        session_id = await self._create_session(patcher)

        mock_ctx, _ = _mock_db_session()
        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            await patcher.leave_call(session_id)

        # Attempting to switch mode on a removed session should fail
        ok = await patcher.switch_mode(session_id, PatchMode.FULL_PARTICIPATION)
        assert ok is False

    @pytest.mark.asyncio
    async def test_leave_unknown_session_returns_false(self, patcher):
        """Leaving a non-existent session should return False."""
        mock_ctx, _ = _mock_db_session()
        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            ok = await patcher.leave_call("nonexistent-session")
        assert ok is False


# ---------------------------------------------------------------------------
# Rejection — call not active
# ---------------------------------------------------------------------------


class TestRejectionCallNotActive:
    """patch_into_call should reject when the target call is not active.

    Requirements: 4.5, 6.2
    """

    @pytest.mark.asyncio
    async def test_returns_failure_when_call_not_found(self, patcher, mock_tracker):
        """When get_call returns None, patch should fail."""
        mock_tracker.get_call = AsyncMock(return_value=None)

        result = await patcher.patch_into_call(
            call_id="nonexistent-call",
            patcher_telegram_id=99999,
            patcher_phone="7001",
        )

        assert result["success"] is False
        assert "not active" in result["message"]

    @pytest.mark.asyncio
    async def test_no_originate_when_call_not_active(self, patcher, mock_tracker, mock_ari):
        """No call should be originated when the target call is not active."""
        mock_tracker.get_call = AsyncMock(return_value=None)

        await patcher.patch_into_call(
            call_id="nonexistent-call",
            patcher_telegram_id=99999,
            patcher_phone="7001",
        )

        mock_ari.originate_call.assert_not_awaited()


# ---------------------------------------------------------------------------
# Rejection — user not registered
# ---------------------------------------------------------------------------


class TestRejectionUserNotRegistered:
    """patch_into_call should reject when the user is not a registered agent.

    Requirements: 6.2, 6.3
    """

    @pytest.mark.asyncio
    async def test_returns_failure_when_agent_not_found(self, patcher):
        """When the Agent query returns None, patch should fail."""
        mock_ctx, _ = _mock_db_session(agent=None)

        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            result = await patcher.patch_into_call(
                call_id="call-1",
                patcher_telegram_id=99999,
                patcher_phone="7001",
            )

        assert result["success"] is False
        assert "registered agent" in result["message"]

    @pytest.mark.asyncio
    async def test_no_originate_when_user_not_registered(self, patcher, mock_ari):
        """No call should be originated when the user is not registered."""
        mock_ctx, _ = _mock_db_session(agent=None)

        with patch("bot.telephony.call_patcher.get_session", return_value=mock_ctx):
            await patcher.patch_into_call(
                call_id="call-1",
                patcher_telegram_id=99999,
                patcher_phone="7001",
            )

        mock_ari.originate_call.assert_not_awaited()
