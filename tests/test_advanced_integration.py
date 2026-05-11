"""Advanced integration tests for end-to-end telephony flows.

Wires together real instances of IVRBridgeController, CallPatcher,
TransferManager, and Press1Dialer with mocked external dependencies
(ARI, DB, Telegram) at the network boundary.

Tests cover:
- IVR-to-bridge flow: originate -> IVR -> digit press -> whisper -> bridge -> control panel
- Patch flow: patch command -> originate -> mute -> bridge -> switch mode -> leave
- Warm transfer flow: initiate -> 3-party -> complete -> 2-party
- Campaign with IVR config: start -> dial leads -> IVR -> bridge -> callback

Requirements: 1.1, 1.2, 1.3, 4.1, 4.2, 7.2, 7.4, 16.1, 16.2
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.conference.manager import Conference, ConferenceManager
from bot.telephony.call_patcher import CallPatcher, PatchMode
from bot.telephony.dtmf_handler import DTMFHandler
from bot.telephony.ivr_bridge_controller import (
    IVRBridgeConfig,
    IVRBridgeController,
)
from bot.telephony.ivr_engine import (
    IVRAction,
    IVREngine,
    IVRMenuStep,
    IVROutcome,
)
from bot.telephony.transfer_manager import TransferManager, TransferType
from bot.telephony.whisper_manager import WhisperContext, WhisperManager
from bot.tracking.call_state_manager import CallState, CallStateManager
from bot.tracking.call_tracker import ActiveCallRecord, CallTracker
from bot.utils.ari_manager import ARIManager


# ---------------------------------------------------------------------------
# Shared mock factories (following existing test_integration.py patterns)
# ---------------------------------------------------------------------------


def _make_ari_mock() -> MagicMock:
    """Return a mock ARIManager at the network boundary."""
    ari = MagicMock(spec=ARIManager)
    ari.register_event_handler = MagicMock()
    ari.unregister_event_handler = MagicMock()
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


def _mock_db_session():
    """Return a mock async context manager that mimics get_session()."""
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.commit = AsyncMock()
    mock_session.rollback = AsyncMock()
    mock_session.close = AsyncMock()
    mock_session.execute = AsyncMock()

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
def bot_mock():
    bot = MagicMock()
    bot.send_message = AsyncMock()
    return bot


@pytest.fixture
def call_tracker():
    return CallTracker()


@pytest.fixture
def call_state_manager():
    return CallStateManager()


@pytest.fixture
def conference_manager(ari_mock):
    return ConferenceManager(ari_mock)


@pytest.fixture
def whisper_manager(ari_mock):
    """WhisperManager with no TTS builder (uses pre-recorded fallback)."""
    return WhisperManager(ari_mock, tts_builder=None)


@pytest.fixture
def dtmf_handler(ari_mock):
    return DTMFHandler(ari_mock)


@pytest.fixture
def ivr_engine(ari_mock, dtmf_handler):
    return IVREngine(ari_mock, dtmf_handler)


# ---------------------------------------------------------------------------
# Helper: simulate whisper playback finishing immediately
# ---------------------------------------------------------------------------


def _patch_whisper_immediate(whisper_manager: WhisperManager):
    """Make WhisperManager.play_whisper return True immediately."""
    whisper_manager.play_whisper = AsyncMock(return_value=True)


# ===========================================================================
# Test 1: IVR-to-Bridge End-to-End Flow
# Validates: Requirements 1.1, 1.2, 1.3
# ===========================================================================


class TestIVRToBridgeIntegration:
    """End-to-end IVR-to-bridge flow: originate -> IVR -> digit press ->
    whisper -> bridge -> control panel.
    """

    @pytest.mark.asyncio
    async def test_ivr_bridge_full_flow(
        self,
        ari_mock,
        conference_manager,
        call_tracker,
        whisper_manager,
        dtmf_handler,
        ivr_engine,
        bot_mock,
    ):
        """Full IVR-to-bridge flow: originate call, callee presses bridge
        digit, whisper plays to agent, both channels bridged, control
        panel sent.

        Validates:
        - Req 1.1: originate outbound call via configured trunk
        - Req 1.2: hand call to IVREngine for prompt + DTMF
        - Req 1.3: bridge callee and agent on digit press
        """
        # Make whisper return immediately
        _patch_whisper_immediate(whisper_manager)

        # Track originate calls to return different channel IDs
        channel_counter = {"count": 0}
        channel_ids = ["chan-callee-1", "chan-agent-1"]

        async def _originate_side_effect(**kwargs):
            idx = channel_counter["count"]
            channel_counter["count"] += 1
            return channel_ids[idx] if idx < len(channel_ids) else None

        ari_mock.originate_call = AsyncMock(side_effect=_originate_side_effect)

        # Patch LiveControlPanel.send_panel to avoid import issues
        with patch(
            "bot.handlers.callbacks.LiveControlPanel"
        ) as mock_panel_cls:
            mock_panel_cls.send_panel = AsyncMock()

            controller = IVRBridgeController(
                ari_manager=ari_mock,
                ivr_engine=ivr_engine,
                dtmf_handler=dtmf_handler,
                conference_manager=conference_manager,
                call_tracker=call_tracker,
                whisper_manager=whisper_manager,
                bot=bot_mock,
            )

            # Simulate DTMF "1" when IVR registers callback
            original_register = dtmf_handler.register_callback

            def register_and_fire(channel_id, callback):
                original_register(channel_id, callback)

                async def _fire():
                    await asyncio.sleep(0.05)
                    event = {"digit": "1", "channel": {"id": channel_id}}
                    await dtmf_handler.on_dtmf_received(event)

                asyncio.ensure_future(_fire())

            dtmf_handler.register_callback = register_and_fire

            # Mock DB for call tracker
            mock_ctx, mock_session = _mock_db_session()

            with patch(
                "bot.tracking.call_tracker.get_session",
                return_value=mock_ctx,
            ):
                # 1. Initiate the IVR bridge call (Req 1.1)
                result = await controller.initiate_ivr_bridge(
                    target_number="+15551234567",
                    trunk="main-trunk",
                    caller_id="+15559999999",
                    agent_telegram_id=42,
                    agent_phone="100",
                )

                assert result["success"] is True
                call_id = result["call_id"]

                # 2. Verify call is tracked
                active_calls = await call_tracker.get_active_calls()
                assert len(active_calls) == 1
                assert active_calls[0].call_id == call_id

                # 3. Simulate StasisStart for callee channel (Req 1.2)
                callee_event = {
                    "args": [call_id, "ivr_bridge"],
                    "channel": {"id": "chan-callee-1"},
                }
                await controller.handle_stasis_start(callee_event)

                # 4. Verify whisper was played to agent (Req 1.3)
                whisper_manager.play_whisper.assert_awaited_once()
                whisper_call = whisper_manager.play_whisper.call_args
                assert whisper_call.kwargs["channel_id"] == "chan-agent-1"

                # 5. Verify conference bridge was created
                assert len(conference_manager.active_conferences) == 1

                # 6. Verify both channels were added to bridge
                bridge_id = list(conference_manager.active_conferences.keys())[0]
                conf = conference_manager.active_conferences[bridge_id]
                assert len(conf.participants) == 2

    @pytest.mark.asyncio
    async def test_ivr_bridge_cleanup_tears_down_resources(
        self,
        ari_mock,
        conference_manager,
        call_tracker,
        whisper_manager,
        dtmf_handler,
        ivr_engine,
        bot_mock,
    ):
        """cleanup_call destroys bridge and hangs up all channels.

        Validates: Req 1.1 (resource cleanup)
        """
        _patch_whisper_immediate(whisper_manager)

        controller = IVRBridgeController(
            ari_manager=ari_mock,
            ivr_engine=ivr_engine,
            dtmf_handler=dtmf_handler,
            conference_manager=conference_manager,
            call_tracker=call_tracker,
            whisper_manager=whisper_manager,
            bot=bot_mock,
        )

        # Register a call manually
        call_id = "test-cleanup-call"
        record = ActiveCallRecord(
            call_id=call_id,
            agent_telegram_id=42,
            agent_phone="100",
            target_phone="+15551234567",
            trunk="main-trunk",
            caller_id_used="+15559999999",
            status="connected",
        )
        await call_tracker.register_call(record)

        # Create a conference and add it to the controller's internal state
        conf = await conference_manager.create_conference("100")
        assert conf is not None

        # Manually set up internal state
        from bot.telephony.ivr_bridge_controller import _IVRBridgeCall

        bridge_call = _IVRBridgeCall(
            call_id=call_id,
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559999999",
            agent_telegram_id=42,
            agent_phone="100",
            ivr_config=IVRBridgeConfig(),
            callee_channel_id="chan-callee-cleanup",
            agent_channel_id="chan-agent-cleanup",
            bridge_id=conf.bridge_id,
        )
        controller._active_calls[call_id] = bridge_call

        mock_ctx, mock_session = _mock_db_session()
        with patch(
            "bot.tracking.call_tracker.get_session",
            return_value=mock_ctx,
        ):
            await controller.cleanup_call(call_id)

        # Verify bridge was destroyed
        assert conf.bridge_id not in conference_manager.active_conferences

        # Verify channels were hung up
        hangup_calls = [
            c.args[0] for c in ari_mock.hangup_channel.call_args_list
        ]
        assert "chan-callee-cleanup" in hangup_calls
        assert "chan-agent-cleanup" in hangup_calls

        # Verify call removed from tracker
        remaining = await call_tracker.get_active_calls()
        assert len(remaining) == 0


# ===========================================================================
# Test 2: Patch Flow End-to-End
# Validates: Requirements 4.1, 4.2
# ===========================================================================


class TestPatchFlowIntegration:
    """End-to-end patch flow: patch command -> originate -> mute -> bridge
    -> switch mode -> leave.
    """

    async def _setup_active_call(
        self,
        call_tracker: CallTracker,
        call_state_manager: CallStateManager,
        conference_manager: ConferenceManager,
    ):
        """Helper: create an active call with a conference bridge."""
        call_id = "active-call-for-patch"

        # Register the call in tracker
        record = ActiveCallRecord(
            call_id=call_id,
            agent_telegram_id=100,
            agent_phone="100",
            target_phone="+15551111111",
            trunk="main-trunk",
            caller_id_used="+15559999999",
            status="connected",
            bridge_id="",
        )
        await call_tracker.register_call(record)

        # Create a conference bridge
        conf = await conference_manager.create_conference("100")
        assert conf is not None

        # Add agent and target channels
        await conference_manager.add_participant(
            conf.bridge_id, "chan-owner-agent", "agent"
        )
        await conference_manager.add_participant(
            conf.bridge_id, "chan-target", "target"
        )

        # Update the call record with bridge_id
        async with call_tracker._lock:
            call_record = call_tracker._active_calls.get(call_id)
            if call_record:
                call_record.bridge_id = conf.bridge_id

        # Set agent call state
        state = CallState(
            call_id=call_id,
            status="connected",
            agent_channel_id="chan-owner-agent",
            target_channel_id="chan-target",
            bridge_id=conf.bridge_id,
        )
        await call_state_manager.set_state(100, state)

        return call_id, conf.bridge_id

    @pytest.mark.asyncio
    async def test_patch_listen_only_then_switch_then_leave(
        self,
        ari_mock,
        conference_manager,
        call_tracker,
        call_state_manager,
        bot_mock,
    ):
        """Full patch lifecycle: join listen-only -> switch to full -> leave.

        Validates:
        - Req 4.1: originate call to patcher and add to bridge
        - Req 4.2: listen-only mode mutes inbound direction
        """
        ari_mock.originate_call = AsyncMock(return_value="chan-patcher-1")

        call_id, bridge_id = await self._setup_active_call(
            call_tracker, call_state_manager, conference_manager
        )

        # Mock the DB calls for agent lookup and audit
        mock_agent = MagicMock()
        mock_agent.telegram_id = 200
        mock_agent.username = "patcher_agent"

        mock_ctx, mock_session = _mock_db_session()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none = MagicMock(return_value=mock_agent)
        mock_session.execute = AsyncMock(return_value=mock_result)

        with patch(
            "bot.telephony.call_patcher.get_session",
            return_value=mock_ctx,
        ):
            patcher = CallPatcher(
                ari_manager=ari_mock,
                conference_manager=conference_manager,
                call_tracker=call_tracker,
                call_state_manager=call_state_manager,
                bot=bot_mock,
            )

            # 1. Patch into call in listen-only mode (Req 4.1, 4.2)
            result = await patcher.patch_into_call(
                call_id=call_id,
                patcher_telegram_id=200,
                patcher_phone="200",
                mode=PatchMode.LISTEN_ONLY,
            )

            assert result["success"] is True
            session_id = result["session_id"]

            # Verify mute was called for listen-only (Req 4.2)
            ari_mock.mute_channel.assert_awaited_once_with(
                "chan-patcher-1", direction="in"
            )

            # Verify patcher was added to bridge
            conf = conference_manager.active_conferences[bridge_id]
            assert "chan-patcher-1" in conf.participants
            assert len(conf.participants) == 3  # owner + target + patcher

            # 2. Switch to full participation mode
            switched = await patcher.switch_mode(
                session_id, PatchMode.FULL_PARTICIPATION
            )
            assert switched is True

            # Verify unmute was called
            ari_mock.unmute_channel.assert_awaited_once_with(
                "chan-patcher-1", direction="in"
            )

            # 3. Leave the call
            left = await patcher.leave_call(session_id)
            assert left is True

            # Verify patcher channel was removed from bridge
            assert "chan-patcher-1" not in conf.participants

            # Verify patcher channel was hung up
            ari_mock.hangup_channel.assert_any_await("chan-patcher-1")

            # Verify session is cleaned up
            assert session_id not in patcher._sessions

    @pytest.mark.asyncio
    async def test_patch_rejects_inactive_call(
        self,
        ari_mock,
        conference_manager,
        call_tracker,
        call_state_manager,
        bot_mock,
    ):
        """Patch into a non-existent call is rejected.

        Validates: Req 4.1 (call must be active)
        """
        mock_ctx, mock_session = _mock_db_session()
        with patch(
            "bot.telephony.call_patcher.get_session",
            return_value=mock_ctx,
        ):
            patcher = CallPatcher(
                ari_manager=ari_mock,
                conference_manager=conference_manager,
                call_tracker=call_tracker,
                call_state_manager=call_state_manager,
                bot=bot_mock,
            )

            result = await patcher.patch_into_call(
                call_id="nonexistent-call",
                patcher_telegram_id=200,
                patcher_phone="200",
            )

            assert result["success"] is False
            assert "not active" in result["message"]


# ===========================================================================
# Test 3: Warm Transfer End-to-End Flow
# Validates: Requirements 7.2, 7.4
# ===========================================================================


class TestWarmTransferIntegration:
    """End-to-end warm transfer flow: initiate -> 3-party -> complete -> 2-party."""

    async def _setup_active_call_with_bridge(
        self,
        ari_mock,
        call_tracker: CallTracker,
        call_state_manager: CallStateManager,
        conference_manager: ConferenceManager,
    ):
        """Helper: create an active call with agent and target on a bridge."""
        call_id = "call-for-transfer"

        # Register the call
        record = ActiveCallRecord(
            call_id=call_id,
            agent_telegram_id=100,
            agent_phone="100",
            target_phone="+15551111111",
            trunk="main-trunk",
            caller_id_used="+15559999999",
            status="connected",
            bridge_id="",
        )
        await call_tracker.register_call(record)

        # Create conference bridge
        conf = await conference_manager.create_conference("100")
        assert conf is not None

        await conference_manager.add_participant(
            conf.bridge_id, "chan-originator", "agent"
        )
        await conference_manager.add_participant(
            conf.bridge_id, "chan-caller", "target"
        )

        # Update call record with bridge_id
        async with call_tracker._lock:
            call_record = call_tracker._active_calls.get(call_id)
            if call_record:
                call_record.bridge_id = conf.bridge_id

        # Set originator call state
        state = CallState(
            call_id=call_id,
            status="connected",
            agent_channel_id="chan-originator",
            target_channel_id="chan-caller",
            bridge_id=conf.bridge_id,
        )
        await call_state_manager.set_state(100, state)

        return call_id, conf.bridge_id

    @pytest.mark.asyncio
    async def test_warm_transfer_full_flow(
        self,
        ari_mock,
        conference_manager,
        call_tracker,
        call_state_manager,
        whisper_manager,
        bot_mock,
    ):
        """Full warm transfer: initiate -> 3-party -> complete -> 2-party.

        Validates:
        - Req 7.2: destination added to bridge creating 3-party call
        - Req 7.4: originator removed leaving dest + caller
        """
        _patch_whisper_immediate(whisper_manager)
        ari_mock.originate_call = AsyncMock(return_value="chan-dest-1")

        call_id, bridge_id = await self._setup_active_call_with_bridge(
            ari_mock, call_tracker, call_state_manager, conference_manager
        )

        transfer_mgr = TransferManager(
            ari_manager=ari_mock,
            conference_manager=conference_manager,
            call_tracker=call_tracker,
            call_state_manager=call_state_manager,
            whisper_manager=whisper_manager,
            bot=bot_mock,
        )

        # 1. Initiate warm transfer (Req 7.2)
        result = await transfer_mgr.warm_transfer(
            call_id=call_id,
            originator_telegram_id=100,
            destination_telegram_id=200,
            destination_phone="200",
            trunk="main-trunk",
        )

        assert result["success"] is True
        transfer_id = result["transfer_id"]

        # Verify whisper was played to destination
        whisper_manager.play_whisper.assert_awaited_once()

        # Verify 3-party call: originator + caller + destination
        conf = conference_manager.active_conferences[bridge_id]
        assert len(conf.participants) == 3
        assert "chan-dest-1" in conf.participants

        # 2. Complete the warm transfer (Req 7.4)
        mock_ctx, mock_session = _mock_db_session()
        with patch(
            "bot.tracking.call_tracker.get_session",
            return_value=mock_ctx,
        ):
            completed = await transfer_mgr.complete_warm_transfer(transfer_id)

        assert completed is True

        # Verify originator was removed from bridge -> 2-party call
        assert "chan-originator" not in conf.participants
        # Caller and destination remain
        assert "chan-caller" in conf.participants
        assert "chan-dest-1" in conf.participants
        assert len(conf.participants) == 2

        # Verify originator channel was hung up
        ari_mock.hangup_channel.assert_any_await("chan-originator")

        # Verify transfer context was cleaned up
        assert transfer_id not in transfer_mgr._active_transfers

    @pytest.mark.asyncio
    async def test_warm_transfer_cancel_restores_two_party(
        self,
        ari_mock,
        conference_manager,
        call_tracker,
        call_state_manager,
        whisper_manager,
        bot_mock,
    ):
        """Cancelling a warm transfer restores the original 2-party call.

        Validates: Req 7.4 (cancel restores original state)
        """
        _patch_whisper_immediate(whisper_manager)
        ari_mock.originate_call = AsyncMock(return_value="chan-dest-cancel")

        call_id, bridge_id = await self._setup_active_call_with_bridge(
            ari_mock, call_tracker, call_state_manager, conference_manager
        )

        transfer_mgr = TransferManager(
            ari_manager=ari_mock,
            conference_manager=conference_manager,
            call_tracker=call_tracker,
            call_state_manager=call_state_manager,
            whisper_manager=whisper_manager,
            bot=bot_mock,
        )

        # Initiate warm transfer
        result = await transfer_mgr.warm_transfer(
            call_id=call_id,
            originator_telegram_id=100,
            destination_telegram_id=200,
            destination_phone="200",
            trunk="main-trunk",
        )
        assert result["success"] is True
        transfer_id = result["transfer_id"]

        # Verify 3-party
        conf = conference_manager.active_conferences[bridge_id]
        assert len(conf.participants) == 3

        # Cancel the transfer
        cancelled = await transfer_mgr.cancel_warm_transfer(transfer_id)
        assert cancelled is True

        # Verify destination was removed -> back to 2-party
        assert "chan-dest-cancel" not in conf.participants
        assert "chan-originator" in conf.participants
        assert "chan-caller" in conf.participants
        assert len(conf.participants) == 2

        # Verify destination channel was hung up
        ari_mock.hangup_channel.assert_any_await("chan-dest-cancel")


# ===========================================================================
# Test 4: Campaign with IVR Config End-to-End Flow
# Validates: Requirements 16.1, 16.2
# ===========================================================================


class TestCampaignIVRIntegration:
    """End-to-end campaign with IVR config: start -> dial leads -> IVR ->
    bridge -> callback when agent busy.
    """

    @pytest.mark.asyncio
    async def test_campaign_with_ivr_config_defines_custom_menu(
        self,
        ari_mock,
        conference_manager,
        dtmf_handler,
        ivr_engine,
        bot_mock,
    ):
        """Campaign started with IVR config uses custom IVR menu instead
        of default Press-1.

        Validates:
        - Req 16.1: Press1Dialer accepts IVR_Config parameter
        - Req 16.2: custom IVR script used for campaign calls
        """
        from bot.dialer.lead_manager import LeadManager
        from bot.dialer.press1_dialer import (
            CampaignState,
            Press1Dialer,
        )
        from bot.telephony.ivr_bridge_controller import IVRBridgeConfig

        lead_manager = MagicMock(spec=LeadManager)
        # Return empty leads so campaign completes immediately
        lead_manager.get_pending_leads_batch = AsyncMock(return_value=[])

        dialer = Press1Dialer(
            ivr_engine=ivr_engine,
            ari_manager=ari_mock,
            lead_manager=lead_manager,
            conference_manager=conference_manager,
            available_agents=["PJSIP/1001"],
            bot=bot_mock,
        )

        # Create a custom IVR config (Req 16.1)
        ivr_config = IVRBridgeConfig(
            audio_prompt="sound:custom-campaign-prompt",
            bridge_digit="3",
            timeout_seconds=15,
            max_retries=2,
        )

        # Start campaign with IVR config (Req 16.2)
        await dialer.start_campaign(
            campaign_id=1,
            trunk="main-trunk",
            caller_id="+15559999999",
            ivr_config=ivr_config,
        )

        # Wait briefly for the campaign loop to process
        await asyncio.sleep(0.1)

        # Verify the IVR menu was defined with custom config
        menu_id = "press1_campaign_1"
        assert menu_id in ivr_engine._menus

        menu_steps = ivr_engine._menus[menu_id]
        assert len(menu_steps) == 1
        step = menu_steps[0]
        assert step.audio_file == "sound:custom-campaign-prompt"
        assert "3" in step.valid_digits
        assert step.valid_digits["3"].action_type == "transfer_to_agent"
        assert step.timeout_seconds == 15
        assert step.max_retries == 2

        # Clean up
        await dialer.stop_campaign(1)

    @pytest.mark.asyncio
    async def test_campaign_callback_when_agent_busy(
        self,
        ari_mock,
        conference_manager,
        dtmf_handler,
        ivr_engine,
        bot_mock,
    ):
        """When assigned agent is busy, lead gets callback message and
        is marked as callback_requested.

        Validates:
        - Req 16.1: IVR config used in campaign
        - Req 16.2: callback flow when agent busy
        """
        from bot.dialer.lead_manager import LeadManager
        from bot.dialer.press1_dialer import Press1Dialer

        lead_manager = MagicMock(spec=LeadManager)
        lead_manager.update_lead_disposition = AsyncMock()

        dialer = Press1Dialer(
            ivr_engine=ivr_engine,
            ari_manager=ari_mock,
            lead_manager=lead_manager,
            conference_manager=conference_manager,
            available_agents=["PJSIP/1001"],
            bot=bot_mock,
        )

        # Mark the assigned agent as busy
        dialer._agent_busy[42] = True

        # Create a mock lead
        mock_lead = MagicMock()
        mock_lead.id = 1
        mock_lead.phone_number = "+15551234567"
        mock_lead.name = "Test Lead"

        from bot.dialer.press1_dialer import CampaignContext, CampaignState

        ctx = CampaignContext(
            campaign_id=1,
            trunk="main-trunk",
            caller_id="+15559999999",
            assigned_agent_telegram_id=42,
            callback_message="We will call you back shortly.",
            state=CampaignState.RUNNING,
        )

        # Call _bridge_to_agent directly — agent is busy
        await dialer._bridge_to_agent("chan-lead-1", ctx, mock_lead)

        # Verify callback message was played
        ari_mock.play_media.assert_any_await(
            "chan-lead-1", "sound:We will call you back shortly."
        )

        # Verify lead was marked as callback_requested
        lead_manager.update_lead_disposition.assert_any_await(
            1, "callback_requested", disposition="agent_busy"
        )

        # Verify channel was hung up
        ari_mock.hangup_channel.assert_any_await("chan-lead-1")

        # Verify agent was notified via Telegram
        bot_mock.send_message.assert_awaited()
        notify_call = bot_mock.send_message.call_args
        assert notify_call.kwargs["chat_id"] == 42
        assert "Callback Requested" in notify_call.kwargs["text"]

    @pytest.mark.asyncio
    async def test_campaign_concurrency_and_rate_limiting(
        self,
        ari_mock,
        conference_manager,
        dtmf_handler,
        ivr_engine,
        bot_mock,
    ):
        """Campaign respects concurrency semaphore and rate limiting settings.

        Validates: Req 16.1 (campaign infrastructure)
        """
        from bot.dialer.lead_manager import LeadManager
        from bot.dialer.press1_dialer import (
            CampaignState,
            Press1Dialer,
        )

        lead_manager = MagicMock(spec=LeadManager)
        lead_manager.get_pending_leads_batch = AsyncMock(return_value=[])

        dialer = Press1Dialer(
            ivr_engine=ivr_engine,
            ari_manager=ari_mock,
            lead_manager=lead_manager,
            conference_manager=conference_manager,
            available_agents=["PJSIP/1001"],
            bot=bot_mock,
        )

        # Start campaign with custom concurrency settings
        await dialer.start_campaign(
            campaign_id=2,
            trunk="main-trunk",
            caller_id="+15559999999",
            max_concurrent=5,
            calls_per_second=2.0,
            lead_batch_size=100,
        )

        await asyncio.sleep(0.1)

        # Verify campaign context has correct settings
        ctx = dialer._campaigns[2]
        assert ctx.max_concurrent == 5
        assert ctx.calls_per_second == 2.0
        assert ctx.lead_batch_size == 100
        assert ctx._semaphore is not None
        # Semaphore internal value should be 5
        assert ctx._semaphore._value == 5

        await dialer.stop_campaign(2)
