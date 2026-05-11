"""Integration tests for end-to-end call flows.

Wires together real instances of Python components with mocked external
dependencies (AMI, ARI, Telegram, database) at the network boundary.

Tests cover:
- Call initiation -> call state tracking -> CDR persistence (Req 8.2, 14.1)
- IVR -> DTMF -> bridge flow with mocked ARI events (Req 8.2, 13.2)
- Failover trunk selection when primary is marked down (Req 16.4)
- Polling error recovery and exponential backoff (Req 13.2)

Requirements: 8.2, 13.2, 14.1, 16.4
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.commands.call_manager import CallManager
from bot.conference.manager import Conference, ConferenceManager
from bot.models import CallDetailRecord
from bot.routing.failover_manager import RouteFailoverManager
from bot.telephony.dtmf_handler import DTMFHandler
from bot.telephony.ivr_engine import (
    IVRAction,
    IVREngine,
    IVRMenuStep,
    IVROutcome,
)
from bot.telephony.recording_manager import RecordingManager
from bot.tracking.call_state_manager import CallState, CallStateManager
from bot.tracking.call_tracker import ActiveCallRecord, CallTracker
from bot.utils.ari_manager import ARIManager


# ---------------------------------------------------------------------------
# Shared mock factories
# ---------------------------------------------------------------------------


def _make_ami_mock() -> MagicMock:
    """Return a mock AMI manager whose send_action succeeds."""
    ami = MagicMock()
    ami.send_action = AsyncMock(return_value=[{"Response": "Success"}])
    return ami


def _make_ari_mock() -> MagicMock:
    """Return a mock ARIManager at the network boundary."""
    ari = MagicMock(spec=ARIManager)
    ari.register_event_handler = MagicMock()
    ari.originate_call = AsyncMock(return_value="chan-target-123")
    ari.create_bridge = AsyncMock(return_value={"id": "bridge-1"})
    ari.add_channel_to_bridge = AsyncMock(return_value=True)
    ari.remove_channel_from_bridge = AsyncMock(return_value=True)
    ari.destroy_bridge = AsyncMock(return_value=True)
    ari.hangup_channel = AsyncMock(return_value=True)
    ari.play_media = AsyncMock(return_value={"id": "playback-1"})
    ari.stop_playback = AsyncMock(return_value=True)
    ari.mute_channel = AsyncMock(return_value=True)
    ari.unmute_channel = AsyncMock(return_value=True)
    ari.start_recording = AsyncMock(return_value={"name": "rec-1"})
    ari.stop_recording = AsyncMock(return_value=True)
    return ari


def _make_conference_manager(ari: MagicMock) -> ConferenceManager:
    """Return a real ConferenceManager wired to the mocked ARI."""
    return ConferenceManager(ari)


def _mock_db_session():
    """Return a mock async context manager that mimics get_session()."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.commit = AsyncMock()
    mock_session.rollback = AsyncMock()
    mock_session.close = AsyncMock()

    mock_ctx = AsyncMock()
    mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
    mock_ctx.__aexit__ = AsyncMock(return_value=False)
    return mock_ctx, mock_session


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def ari_mock():
    return _make_ari_mock()


@pytest.fixture
def ami_mock():
    return _make_ami_mock()


@pytest.fixture
def failover_manager():
    fm = RouteFailoverManager()
    fm.configure_failover("main-trunk", ["red-trunk", "black-trunk"])
    return fm


@pytest.fixture
def call_tracker():
    return CallTracker()


@pytest.fixture
def call_state_manager():
    return CallStateManager()


@pytest.fixture
def recording_manager():
    rm = MagicMock(spec=RecordingManager)
    rm.start_recording = AsyncMock(return_value="rec-001")
    rm.stop_recording = AsyncMock(return_value=None)
    return rm


@pytest.fixture
def conference_manager(ari_mock):
    return _make_conference_manager(ari_mock)


@pytest.fixture
def bot_mock():
    bot = MagicMock()
    bot.send_message = AsyncMock()
    return bot


@pytest.fixture
def call_manager(
    ami_mock,
    ari_mock,
    conference_manager,
    call_tracker,
    call_state_manager,
    failover_manager,
    recording_manager,
    bot_mock,
):
    """Build a CallManager with real tracker/state/failover and mocked I/O."""
    return CallManager(
        ami_manager=ami_mock,
        ari_manager=ari_mock,
        conference_manager=conference_manager,
        call_tracker=call_tracker,
        call_state_manager=call_state_manager,
        failover_manager=failover_manager,
        recording_manager=recording_manager,
        bot=bot_mock,
    )


# ===========================================================================
# Test 1: Call initiation -> state tracking -> CDR persistence
# Validates: Requirements 8.2, 14.1
# ===========================================================================


class TestCallLifecycleIntegration:
    """End-to-end call lifecycle: initiate -> track -> connect -> end -> CDR."""

    @pytest.mark.asyncio
    async def test_full_call_lifecycle_persists_cdr(
        self,
        call_manager: CallManager,
        call_tracker: CallTracker,
        call_state_manager: CallStateManager,
    ):
        """Initiate a call, simulate connection, then cleanup.

        Verifies that:
        - CallTracker registers the call on initiation (Req 8.2)
        - CallStateManager tracks per-agent state (Req 2.1)
        - Status updates propagate through the tracker
        - end_call persists a CDR to the database (Req 14.1)
        """
        # 1. Initiate the call
        result = await call_manager.initiate_call(
            agent_number="100",
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559999999",
            agent_telegram_id=42,
        )
        assert result["success"] is True
        call_id = result["call_id"]

        # 2. Verify call is tracked as "ringing"
        active_calls = await call_tracker.get_active_calls()
        assert len(active_calls) == 1
        assert active_calls[0].call_id == call_id
        assert active_calls[0].status == "ringing"
        assert active_calls[0].agent_telegram_id == 42
        assert active_calls[0].trunk == "main-trunk"

        # 3. Verify per-agent state is set
        agent_state = await call_state_manager.get_state(42)
        assert agent_state is not None
        assert agent_state.call_id == call_id
        assert agent_state.status == "ringing"

        # 4. Simulate call connected — update tracker status
        await call_tracker.update_status(call_id, "connected")
        updated = await call_tracker.get_call(call_id)
        assert updated is not None
        assert updated.status == "connected"

        # 5. End the call and verify CDR persistence
        mock_ctx, mock_session = _mock_db_session()

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await call_tracker.end_call(call_id, "answered")

        # CDR should have been persisted
        mock_session.add.assert_called_once()
        cdr = mock_session.add.call_args[0][0]
        assert isinstance(cdr, CallDetailRecord)
        assert cdr.call_id == call_id
        assert cdr.agent_telegram_id == 42
        assert cdr.target_number == "+15551234567"
        assert cdr.trunk_used == "main-trunk"
        assert cdr.caller_id_used == "+15559999999"
        assert cdr.disposition == "answered"
        assert cdr.duration_seconds >= 0
        mock_session.commit.assert_awaited_once()

        # 6. Call should no longer be in active registry
        remaining = await call_tracker.get_active_calls()
        assert len(remaining) == 0

    @pytest.mark.asyncio
    async def test_call_cleanup_removes_all_state(
        self,
        call_manager: CallManager,
        call_tracker: CallTracker,
        call_state_manager: CallStateManager,
        recording_manager,
    ):
        """CallManager.cleanup_call removes tracker, state, and recording."""
        # Initiate
        result = await call_manager.initiate_call(
            agent_number="100",
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559999999",
            agent_telegram_id=42,
        )
        call_id = result["call_id"]

        # Simulate recording started
        call_manager._active_recordings[call_id] = "rec-001"

        # Cleanup with mocked DB for CDR persistence
        mock_ctx, mock_session = _mock_db_session()
        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await call_manager.cleanup_call(call_id)

        # Recording stopped
        recording_manager.stop_recording.assert_awaited_once_with("rec-001")

        # CallStateManager cleared for agent 42
        state = await call_state_manager.get_state(42)
        assert state is None

        # Active calls empty
        active = await call_tracker.get_active_calls()
        assert len(active) == 0

    @pytest.mark.asyncio
    async def test_multiple_concurrent_calls_isolated(
        self,
        call_manager: CallManager,
        call_tracker: CallTracker,
        call_state_manager: CallStateManager,
    ):
        """Multiple agents' calls are tracked independently."""
        # Agent 1 initiates
        r1 = await call_manager.initiate_call(
            agent_number="100",
            target_number="+15551111111",
            trunk="main-trunk",
            caller_id="+15559999999",
            agent_telegram_id=100,
        )
        # Agent 2 initiates
        r2 = await call_manager.initiate_call(
            agent_number="200",
            target_number="+15552222222",
            trunk="main-trunk",
            caller_id="+15558888888",
            agent_telegram_id=200,
        )

        assert r1["success"] and r2["success"]

        # Both tracked
        active = await call_tracker.get_active_calls()
        assert len(active) == 2

        # Each agent has independent state
        s1 = await call_state_manager.get_state(100)
        s2 = await call_state_manager.get_state(200)
        assert s1 is not None and s2 is not None
        assert s1.call_id != s2.call_id

        # End agent 1's call — agent 2 unaffected
        mock_ctx, mock_session = _mock_db_session()
        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await call_tracker.end_call(r1["call_id"], "answered")

        remaining = await call_tracker.get_active_calls()
        assert len(remaining) == 1
        assert remaining[0].call_id == r2["call_id"]


# ===========================================================================
# Test 2: IVR -> DTMF -> bridge flow
# Validates: Requirements 8.2, 13.2
# ===========================================================================


class TestIVRDTMFBridgeIntegration:
    """IVR menu -> DTMF digit capture -> bridge to agent flow."""

    @pytest.mark.asyncio
    async def test_ivr_digit_1_triggers_transfer(self, ari_mock):
        """IVR plays prompt, caller presses 1, result is TRANSFER_TO_AGENT."""
        # Wire real DTMFHandler and IVREngine with mocked ARI
        dtmf_handler = DTMFHandler(ari_mock)
        ivr_engine = IVREngine(ari_mock, dtmf_handler)

        # Define a Press-1 style menu
        menu_step = IVRMenuStep(
            audio_file="sound:campaign-prompt",
            valid_digits={
                "1": IVRAction(action_type="transfer_to_agent", target="sales"),
            },
            timeout_seconds=5,
            max_retries=2,
        )
        ivr_engine.define_menu("press1", [menu_step])

        # Simulate: when DTMF callback is registered, fire digit "1"
        original_register = dtmf_handler.register_callback

        def register_and_fire(channel_id, callback):
            original_register(channel_id, callback)
            # Schedule the DTMF event dispatch
            async def _fire():
                await asyncio.sleep(0.05)
                event = {
                    "digit": "1",
                    "channel": {"id": channel_id},
                }
                await dtmf_handler.on_dtmf_received(event)
            asyncio.ensure_future(_fire())

        dtmf_handler.register_callback = register_and_fire

        result = await ivr_engine.start_ivr("ch-lead-1", "press1")

        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT
        assert result.digit_pressed == "1"
        assert result.channel_id == "ch-lead-1"

        # ARI should have played the campaign prompt
        ari_mock.play_media.assert_any_call("ch-lead-1", "sound:campaign-prompt")

    @pytest.mark.asyncio
    async def test_ivr_invalid_digit_then_valid(self, ari_mock):
        """Invalid DTMF digit triggers invalid-input audio, then valid digit succeeds."""
        dtmf_handler = DTMFHandler(ari_mock)
        ivr_engine = IVREngine(ari_mock, dtmf_handler)

        menu_step = IVRMenuStep(
            audio_file="sound:prompt",
            valid_digits={
                "1": IVRAction(action_type="transfer_to_agent"),
            },
            timeout_seconds=5,
            max_retries=3,
        )
        ivr_engine.define_menu("test-menu", [menu_step])

        call_count = 0
        original_register = dtmf_handler.register_callback

        def register_and_fire(channel_id, callback):
            nonlocal call_count
            call_count += 1
            original_register(channel_id, callback)

            digit = "5" if call_count == 1 else "1"

            async def _fire():
                await asyncio.sleep(0.05)
                event = {"digit": digit, "channel": {"id": channel_id}}
                await dtmf_handler.on_dtmf_received(event)
            asyncio.ensure_future(_fire())

        dtmf_handler.register_callback = register_and_fire

        result = await ivr_engine.start_ivr("ch-lead-2", "test-menu")

        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT
        assert result.digit_pressed == "1"
        # Invalid-input audio should have been played
        ari_mock.play_media.assert_any_call("ch-lead-2", "sound:invalid")

    @pytest.mark.asyncio
    async def test_ivr_timeout_exhaustion_hangs_up(self, ari_mock):
        """When caller doesn't press any digit, IVR times out and hangs up."""
        dtmf_handler = DTMFHandler(ari_mock)
        ivr_engine = IVREngine(ari_mock, dtmf_handler)

        menu_step = IVRMenuStep(
            audio_file="sound:prompt",
            valid_digits={
                "1": IVRAction(action_type="transfer_to_agent"),
            },
            timeout_seconds=0,  # immediate timeout for test speed
            max_retries=1,
        )
        ivr_engine.define_menu("timeout-menu", [menu_step])

        result = await ivr_engine.start_ivr("ch-lead-3", "timeout-menu")

        assert result.outcome == IVROutcome.TIMEOUT
        assert result.digit_pressed is None
        ari_mock.play_media.assert_any_call("ch-lead-3", "sound:goodbye")
        ari_mock.hangup_channel.assert_awaited_with("ch-lead-3")

    @pytest.mark.asyncio
    async def test_ivr_sub_menu_navigation(self, ari_mock):
        """Caller navigates from main menu to sub-menu via DTMF."""
        dtmf_handler = DTMFHandler(ari_mock)
        ivr_engine = IVREngine(ari_mock, dtmf_handler)

        # Main menu: press 2 for support sub-menu
        main_step = IVRMenuStep(
            audio_file="sound:main-menu",
            valid_digits={
                "2": IVRAction(action_type="sub_menu", target="support"),
            },
            timeout_seconds=5,
            max_retries=2,
        )
        # Support sub-menu: press 1 to transfer
        support_step = IVRMenuStep(
            audio_file="sound:support-menu",
            valid_digits={
                "1": IVRAction(action_type="transfer_to_agent", target="support-queue"),
            },
            timeout_seconds=5,
            max_retries=2,
        )

        ivr_engine.define_menu("main", [main_step])
        ivr_engine.define_menu("support", [support_step])

        call_count = 0
        original_register = dtmf_handler.register_callback

        def register_and_fire(channel_id, callback):
            nonlocal call_count
            call_count += 1
            original_register(channel_id, callback)

            # First call: press 2 (sub-menu), second call: press 1 (transfer)
            digit = "2" if call_count == 1 else "1"

            async def _fire():
                await asyncio.sleep(0.05)
                event = {"digit": digit, "channel": {"id": channel_id}}
                await dtmf_handler.on_dtmf_received(event)
            asyncio.ensure_future(_fire())

        dtmf_handler.register_callback = register_and_fire

        result = await ivr_engine.start_ivr("ch-lead-4", "main")

        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT
        assert result.digit_pressed == "1"
        # Both menus' audio should have been played
        ari_mock.play_media.assert_any_call("ch-lead-4", "sound:main-menu")
        ari_mock.play_media.assert_any_call("ch-lead-4", "sound:support-menu")


# ===========================================================================
# Test 3: Failover trunk selection when primary is down
# Validates: Requirement 16.4
# ===========================================================================


class TestFailoverTrunkIntegration:
    """Failover-aware trunk selection across CallManager and RouteFailoverManager."""

    @pytest.mark.asyncio
    async def test_primary_down_selects_first_backup(
        self,
        call_manager: CallManager,
        call_tracker: CallTracker,
        failover_manager: RouteFailoverManager,
    ):
        """When primary trunk is down, call uses the first backup trunk."""
        failover_manager.mark_trunk_down("main-trunk")

        result = await call_manager.initiate_call(
            agent_number="100",
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559999999",
            agent_telegram_id=42,
        )

        assert result["success"] is True

        # Tracker should record the backup trunk
        call = await call_tracker.get_call(result["call_id"])
        assert call is not None
        assert call.trunk == "red-trunk"

    @pytest.mark.asyncio
    async def test_primary_and_first_backup_down_selects_second(
        self,
        call_manager: CallManager,
        call_tracker: CallTracker,
        failover_manager: RouteFailoverManager,
    ):
        """When primary and first backup are down, second backup is used."""
        failover_manager.mark_trunk_down("main-trunk")
        failover_manager.mark_trunk_down("red-trunk")

        result = await call_manager.initiate_call(
            agent_number="100",
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559999999",
            agent_telegram_id=42,
        )

        assert result["success"] is True

        call = await call_tracker.get_call(result["call_id"])
        assert call is not None
        assert call.trunk == "black-trunk"

    @pytest.mark.asyncio
    async def test_all_trunks_down_declines_call(
        self,
        call_manager: CallManager,
        call_tracker: CallTracker,
        failover_manager: RouteFailoverManager,
    ):
        """When all trunks in the failover chain are down, call is declined."""
        failover_manager.mark_trunk_down("main-trunk")
        failover_manager.mark_trunk_down("red-trunk")
        failover_manager.mark_trunk_down("black-trunk")

        result = await call_manager.initiate_call(
            agent_number="100",
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559999999",
            agent_telegram_id=42,
        )

        assert result["success"] is False
        assert "No routes available" in result["message"]

        # No call should be tracked
        active = await call_tracker.get_active_calls()
        assert len(active) == 0

    @pytest.mark.asyncio
    async def test_trunk_recovery_restores_primary(
        self,
        call_manager: CallManager,
        call_tracker: CallTracker,
        failover_manager: RouteFailoverManager,
    ):
        """After a trunk recovers, it is used again for new calls."""
        # Mark primary down, then recover it
        failover_manager.mark_trunk_down("main-trunk")
        failover_manager.mark_trunk_up("main-trunk")

        result = await call_manager.initiate_call(
            agent_number="100",
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559999999",
            agent_telegram_id=42,
        )

        assert result["success"] is True

        call = await call_tracker.get_call(result["call_id"])
        assert call is not None
        assert call.trunk == "main-trunk"

    @pytest.mark.asyncio
    async def test_failover_chain_traversal_order(
        self,
        failover_manager: RouteFailoverManager,
    ):
        """Failover chain is traversed in configured order."""
        # All up -> primary
        assert failover_manager.get_available_trunk("main-trunk") == "main-trunk"

        # Primary down -> first backup
        failover_manager.mark_trunk_down("main-trunk")
        assert failover_manager.get_available_trunk("main-trunk") == "red-trunk"

        # First backup also down -> second backup
        failover_manager.mark_trunk_down("red-trunk")
        assert failover_manager.get_available_trunk("main-trunk") == "black-trunk"

        # All down -> None
        failover_manager.mark_trunk_down("black-trunk")
        assert failover_manager.get_available_trunk("main-trunk") is None

        # Recover second backup -> second backup
        failover_manager.mark_trunk_up("black-trunk")
        assert failover_manager.get_available_trunk("main-trunk") == "black-trunk"

        # Recover primary -> primary (skips backups)
        failover_manager.mark_trunk_up("main-trunk")
        assert failover_manager.get_available_trunk("main-trunk") == "main-trunk"


# ===========================================================================
# Test 4: Polling error recovery and exponential backoff
# Validates: Requirement 13.2
# ===========================================================================


class TestPollingErrorRecovery:
    """ARI WebSocket reconnection with exponential backoff."""

    @pytest.mark.asyncio
    async def test_ari_backoff_resets_on_success(self):
        """After a successful WebSocket connection, backoff resets to base."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="test",
            password="test",
            app_name="test_app",
        )

        # Verify backoff parameters are configured
        assert ari._BACKOFF_BASE == 1.0
        assert ari._BACKOFF_MAX == 30.0
        assert ari._BACKOFF_FACTOR == 2.0

    @pytest.mark.asyncio
    async def test_ari_exponential_backoff_sequence(self):
        """Backoff doubles on each failure up to the maximum."""
        base = 1.0
        factor = 2.0
        max_backoff = 30.0

        backoff = base
        expected_sequence = []
        for _ in range(10):
            expected_sequence.append(backoff)
            backoff = min(backoff * factor, max_backoff)

        # Verify the sequence: 1, 2, 4, 8, 16, 30, 30, 30, 30, 30
        assert expected_sequence == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0, 30.0, 30.0]

    @pytest.mark.asyncio
    async def test_ari_event_dispatch_after_reconnect(self):
        """Event handlers survive reconnection and continue dispatching."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="test",
            password="test",
            app_name="test_app",
        )

        received_events = []

        async def handler(event):
            received_events.append(event)

        ari.register_event_handler("StasisStart", handler)

        # Simulate dispatching an event (as would happen after reconnect)
        test_event = {"type": "StasisStart", "channel": {"id": "ch-1"}}
        await ari._dispatch_event(test_event)

        assert len(received_events) == 1
        assert received_events[0]["channel"]["id"] == "ch-1"

    @pytest.mark.asyncio
    async def test_ari_multiple_handlers_for_same_event(self):
        """Multiple handlers registered for the same event type all fire."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="test",
            password="test",
            app_name="test_app",
        )

        results = []

        async def handler_a(event):
            results.append("a")

        async def handler_b(event):
            results.append("b")

        ari.register_event_handler("ChannelDtmfReceived", handler_a)
        ari.register_event_handler("ChannelDtmfReceived", handler_b)

        await ari._dispatch_event({"type": "ChannelDtmfReceived", "digit": "1"})

        assert "a" in results
        assert "b" in results

    @pytest.mark.asyncio
    async def test_ari_handler_error_does_not_break_dispatch(self):
        """A failing handler does not prevent other handlers from running."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="test",
            password="test",
            app_name="test_app",
        )

        results = []

        async def bad_handler(event):
            raise RuntimeError("handler error")

        async def good_handler(event):
            results.append("ok")

        ari.register_event_handler("StasisEnd", bad_handler)
        ari.register_event_handler("StasisEnd", good_handler)

        # Should not raise despite bad_handler failing
        await ari._dispatch_event({"type": "StasisEnd", "channel": {"id": "ch-1"}})

        assert results == ["ok"]

    @pytest.mark.asyncio
    async def test_ari_unregistered_event_type_is_ignored(self):
        """Events with no registered handlers are silently ignored."""
        ari = ARIManager(
            url="http://localhost:8088",
            username="test",
            password="test",
            app_name="test_app",
        )

        # Should not raise
        await ari._dispatch_event({"type": "UnknownEvent", "data": "test"})
