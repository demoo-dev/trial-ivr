"""Functional tests for IVR-to-Agent Bridge Controller.

Covers the full IVR bridge lifecycle:
1. initiate_ivr_bridge() — originate via ari-ivr-bridge, IVR_CALL_ID var, CallTracker
2. handle_stasis_start() with ivr_bridge channel type — starts IVR on callee
3. IVR TRANSFER_TO_AGENT outcome — _bridge_callee_to_agent() called
4. _bridge_callee_to_agent() — agent originate, whisper, conference, add both
5. handle_stasis_start() with ivr_bridge_agent channel type — stores agent channel
6. cleanup_call() — destroy bridge, hangup both, end tracker
7. Timeout flow — agent notified via Telegram, call ended

Requirements: 1.1, 1.2, 1.3, 1.5, 1.6, 3.4, 3.5
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from bot.telephony.ivr_bridge_controller import (
    IVRBridgeConfig,
    IVRBridgeController,
)
from bot.telephony.ivr_engine import IVROutcome, IVRResult
from bot.telephony.whisper_manager import WhisperContext
from bot.conference.manager import Conference


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_ari():
    ari = MagicMock()
    ari.register_event_handler = MagicMock()
    ari.originate_call = AsyncMock(return_value="callee-ch-1")
    ari.hangup_channel = AsyncMock(return_value=True)
    ari.play_media = AsyncMock(return_value={"id": "pb-1"})
    return ari


@pytest.fixture
def mock_ivr():
    ivr = MagicMock()
    ivr.define_menu = MagicMock()
    ivr.start_ivr = AsyncMock(
        return_value=IVRResult(
            outcome=IVROutcome.TRANSFER_TO_AGENT,
            digit_pressed="1",
            channel_id="callee-ch-1",
        )
    )
    return ivr


@pytest.fixture
def mock_dtmf():
    return MagicMock()


@pytest.fixture
def mock_conference():
    conf = MagicMock()
    conf.create_conference = AsyncMock(
        return_value=Conference(bridge_id="bridge-func-1")
    )
    conf.add_participant = AsyncMock(return_value=True)
    conf.end_conference = AsyncMock(return_value=True)
    return conf


@pytest.fixture
def mock_tracker():
    tracker = MagicMock()
    tracker.register_call = AsyncMock()
    tracker.update_status = AsyncMock()
    tracker.end_call = AsyncMock()
    return tracker


@pytest.fixture
def mock_whisper():
    whisper = MagicMock()
    whisper.play_whisper = AsyncMock(return_value=True)
    return whisper


@pytest.fixture
def mock_bot():
    bot = MagicMock()
    bot.send_message = AsyncMock()
    return bot


@pytest.fixture
def controller(mock_ari, mock_ivr, mock_dtmf, mock_conference, mock_tracker, mock_whisper, mock_bot):
    return IVRBridgeController(
        ari_manager=mock_ari,
        ivr_engine=mock_ivr,
        dtmf_handler=mock_dtmf,
        conference_manager=mock_conference,
        call_tracker=mock_tracker,
        whisper_manager=mock_whisper,
        bot=mock_bot,
    )


# Helper to initiate a call and return the call_id
async def _initiate(controller):
    result = await controller.initiate_ivr_bridge(
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559876543",
        agent_telegram_id=99999,
        agent_phone="7001",
    )
    return result["call_id"]


# ---------------------------------------------------------------------------
# 1. initiate_ivr_bridge — originate via ari-ivr-bridge with IVR_CALL_ID
# ---------------------------------------------------------------------------


class TestInitiateIvrBridgeFunctional:
    """Verify initiate_ivr_bridge originates via ari-ivr-bridge context
    with IVR_CALL_ID variable and registers in CallTracker."""

    @pytest.mark.asyncio
    async def test_originate_uses_ivr_bridge_context(self, controller, mock_ari):
        await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=99999,
            agent_phone="7001",
        )

        mock_ari.originate_call.assert_awaited_once()
        kwargs = mock_ari.originate_call.call_args.kwargs
        assert kwargs["context"] == "ari-ivr-bridge"

    @pytest.mark.asyncio
    async def test_originate_passes_ivr_call_id_variable(self, controller, mock_ari):
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=99999,
            agent_phone="7001",
        )

        kwargs = mock_ari.originate_call.call_args.kwargs
        assert "IVR_CALL_ID" in kwargs["variables"]
        assert kwargs["variables"]["IVR_CALL_ID"] == result["call_id"]

    @pytest.mark.asyncio
    async def test_registers_call_in_tracker(self, controller, mock_tracker):
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=99999,
            agent_phone="7001",
        )

        mock_tracker.register_call.assert_awaited_once()
        record = mock_tracker.register_call.call_args[0][0]
        assert record.call_id == result["call_id"]
        assert record.agent_telegram_id == 99999
        assert record.target_phone == "+15551234567"
        assert record.status == "ringing"

    @pytest.mark.asyncio
    async def test_originate_builds_correct_endpoint(self, controller, mock_ari):
        await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=99999,
            agent_phone="7001",
        )

        kwargs = mock_ari.originate_call.call_args.kwargs
        assert kwargs["endpoint"] == "PJSIP/+15551234567@main-trunk"
        assert kwargs["extension"] == "start"


# ---------------------------------------------------------------------------
# 2. handle_stasis_start with ivr_bridge — starts IVR on callee channel
# ---------------------------------------------------------------------------


class TestStasisStartIvrBridge:
    """Verify handle_stasis_start with ivr_bridge channel type starts IVR."""

    @pytest.mark.asyncio
    async def test_starts_ivr_on_callee_channel(self, controller, mock_ivr):
        call_id = await _initiate(controller)

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-200"},
        }
        await controller.handle_stasis_start(event)

        mock_ivr.start_ivr.assert_awaited_once_with(
            "callee-ch-200", f"ivr_bridge_{call_id}"
        )

    @pytest.mark.asyncio
    async def test_updates_tracker_to_connected(self, controller, mock_ivr, mock_tracker):
        call_id = await _initiate(controller)

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-200"},
        }
        await controller.handle_stasis_start(event)

        # At least one update_status call with "connected"
        connected_calls = [
            c for c in mock_tracker.update_status.call_args_list
            if c[0] == (call_id, "connected")
        ]
        assert len(connected_calls) >= 1


# ---------------------------------------------------------------------------
# 3. IVR TRANSFER_TO_AGENT — _bridge_callee_to_agent is called
# ---------------------------------------------------------------------------


class TestTransferToAgentOutcome:
    """When IVR returns TRANSFER_TO_AGENT, verify _bridge_callee_to_agent
    is invoked (agent call originated, whisper played, bridge created)."""

    @pytest.mark.asyncio
    async def test_agent_call_originated_on_transfer(self, controller, mock_ari):
        call_id = await _initiate(controller)

        # Reset after initial originate
        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-func-1"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-300"},
        }
        await controller.handle_stasis_start(event)

        # Agent originate should have been called
        mock_ari.originate_call.assert_awaited_once()
        kwargs = mock_ari.originate_call.call_args.kwargs
        assert kwargs["context"] == "ari-ivr-bridge"
        assert kwargs["extension"] == "agent"

    @pytest.mark.asyncio
    async def test_whisper_played_on_transfer(self, controller, mock_ari, mock_whisper):
        call_id = await _initiate(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-func-1"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-300"},
        }
        await controller.handle_stasis_start(event)

        mock_whisper.play_whisper.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_conference_created_on_transfer(self, controller, mock_ari, mock_conference):
        call_id = await _initiate(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-func-1"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-300"},
        }
        await controller.handle_stasis_start(event)

        mock_conference.create_conference.assert_awaited_once()


# ---------------------------------------------------------------------------
# 4. _bridge_callee_to_agent — full bridge flow
# ---------------------------------------------------------------------------


class TestBridgeCalleeToAgent:
    """Verify _bridge_callee_to_agent originates agent call via
    ari-ivr-bridge agent extension, plays whisper, creates conference,
    and adds both callee and agent channels."""

    @pytest.mark.asyncio
    async def test_agent_endpoint_and_context(self, controller, mock_ari):
        call_id = await _initiate(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-400"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-400"},
        }
        await controller.handle_stasis_start(event)

        kwargs = mock_ari.originate_call.call_args.kwargs
        assert kwargs["endpoint"] == "PJSIP/7001@main-trunk"
        assert kwargs["extension"] == "agent"
        assert kwargs["context"] == "ari-ivr-bridge"
        assert kwargs["variables"]["IVR_CALL_ID"] == call_id

    @pytest.mark.asyncio
    async def test_whisper_context_has_caller_number(self, controller, mock_ari, mock_whisper):
        call_id = await _initiate(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-400"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-400"},
        }
        await controller.handle_stasis_start(event)

        whisper_kwargs = mock_whisper.play_whisper.call_args.kwargs
        assert whisper_kwargs["channel_id"] == "agent-ch-400"
        ctx = whisper_kwargs["context"]
        assert isinstance(ctx, WhisperContext)
        assert ctx.caller_number == "+15551234567"

    @pytest.mark.asyncio
    async def test_both_channels_added_to_bridge(self, controller, mock_ari, mock_conference):
        call_id = await _initiate(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-400"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-400"},
        }
        await controller.handle_stasis_start(event)

        add_calls = mock_conference.add_participant.call_args_list
        assert len(add_calls) == 2

        # Callee added as "target"
        assert add_calls[0][0] == ("bridge-func-1", "callee-ch-400", "target")
        # Agent added as "agent"
        assert add_calls[1][0] == ("bridge-func-1", "agent-ch-400", "agent")

    @pytest.mark.asyncio
    async def test_bridge_id_stored_in_call(self, controller, mock_ari):
        call_id = await _initiate(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-400"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-400"},
        }
        await controller.handle_stasis_start(event)

        bridge_call = controller._active_calls.get(call_id)
        assert bridge_call is not None
        assert bridge_call.bridge_id == "bridge-func-1"


# ---------------------------------------------------------------------------
# 5. handle_stasis_start with ivr_bridge_agent — stores agent channel ID
# ---------------------------------------------------------------------------


class TestStasisStartAgentChannel:
    """Verify handle_stasis_start with ivr_bridge_agent stores the agent
    channel ID in the active call record."""

    @pytest.mark.asyncio
    async def test_stores_agent_channel_id(self, controller, mock_ivr):
        call_id = await _initiate(controller)

        # Prevent IVR from running (we only care about agent channel storage)
        mock_ivr.start_ivr.reset_mock()

        event = {
            "args": [call_id, "ivr_bridge_agent"],
            "channel": {"id": "agent-ch-500"},
        }
        await controller.handle_stasis_start(event)

        bridge_call = controller._active_calls.get(call_id)
        assert bridge_call is not None
        assert bridge_call.agent_channel_id == "agent-ch-500"

    @pytest.mark.asyncio
    async def test_agent_channel_mapped_to_call(self, controller, mock_ivr):
        call_id = await _initiate(controller)

        event = {
            "args": [call_id, "ivr_bridge_agent"],
            "channel": {"id": "agent-ch-500"},
        }
        await controller.handle_stasis_start(event)

        assert controller._channel_to_call.get("agent-ch-500") == call_id

    @pytest.mark.asyncio
    async def test_ivr_not_started_for_agent_channel(self, controller, mock_ivr):
        call_id = await _initiate(controller)
        mock_ivr.start_ivr.reset_mock()

        event = {
            "args": [call_id, "ivr_bridge_agent"],
            "channel": {"id": "agent-ch-500"},
        }
        await controller.handle_stasis_start(event)

        mock_ivr.start_ivr.assert_not_awaited()


# ---------------------------------------------------------------------------
# 6. cleanup_call — destroy bridge, hangup both, end tracker
# ---------------------------------------------------------------------------


class TestCleanupCallFunctional:
    """Verify cleanup_call destroys bridge, hangs up both channels,
    and ends call in tracker."""

    @pytest.mark.asyncio
    async def test_destroys_conference_bridge(self, controller, mock_ari, mock_conference, mock_tracker):
        call_id = await _initiate(controller)

        # Simulate full bridge flow to set bridge_id
        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-600"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-600"},
        }
        await controller.handle_stasis_start(event)

        mock_conference.end_conference.reset_mock()
        await controller.cleanup_call(call_id)

        mock_conference.end_conference.assert_awaited_once_with("bridge-func-1")

    @pytest.mark.asyncio
    async def test_hangs_up_both_channels(self, controller, mock_ari, mock_conference, mock_tracker):
        call_id = await _initiate(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-600"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-600"},
        }
        await controller.handle_stasis_start(event)

        mock_ari.hangup_channel.reset_mock()
        await controller.cleanup_call(call_id)

        hung_up = [c[0][0] for c in mock_ari.hangup_channel.call_args_list]
        assert "callee-ch-600" in hung_up
        assert "agent-ch-600" in hung_up

    @pytest.mark.asyncio
    async def test_ends_call_in_tracker(self, controller, mock_ari, mock_conference, mock_tracker):
        call_id = await _initiate(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-600"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-600"},
        }
        await controller.handle_stasis_start(event)

        mock_tracker.end_call.reset_mock()
        await controller.cleanup_call(call_id)

        mock_tracker.end_call.assert_awaited_once_with(call_id, "answered")

    @pytest.mark.asyncio
    async def test_cleanup_removes_from_active_calls(self, controller, mock_ari, mock_conference, mock_tracker):
        call_id = await _initiate(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-600"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-600"},
        }
        await controller.handle_stasis_start(event)

        await controller.cleanup_call(call_id)

        assert call_id not in controller._active_calls


# ---------------------------------------------------------------------------
# 7. Timeout flow — agent notified via Telegram, call ended
# ---------------------------------------------------------------------------


class TestTimeoutFlowFunctional:
    """When IVR returns TIMEOUT, verify agent is notified via Telegram
    and call is ended in tracker."""

    @pytest.mark.asyncio
    async def test_timeout_sends_telegram_notification(self, controller, mock_ivr, mock_bot, mock_tracker):
        mock_ivr.start_ivr = AsyncMock(
            return_value=IVRResult(
                outcome=IVROutcome.TIMEOUT,
                digit_pressed=None,
                channel_id="callee-ch-700",
            )
        )

        call_id = await _initiate(controller)

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-700"},
        }
        await controller.handle_stasis_start(event)

        mock_bot.send_message.assert_awaited_once()
        send_kwargs = mock_bot.send_message.call_args.kwargs
        assert send_kwargs["chat_id"] == 99999
        assert "did not respond" in send_kwargs["text"]

    @pytest.mark.asyncio
    async def test_timeout_ends_call_with_no_answer(self, controller, mock_ivr, mock_tracker):
        mock_ivr.start_ivr = AsyncMock(
            return_value=IVRResult(
                outcome=IVROutcome.TIMEOUT,
                digit_pressed=None,
                channel_id="callee-ch-700",
            )
        )

        call_id = await _initiate(controller)

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-700"},
        }
        await controller.handle_stasis_start(event)

        mock_tracker.end_call.assert_awaited_once_with(call_id, "no-answer")

    @pytest.mark.asyncio
    async def test_timeout_removes_call_from_active(self, controller, mock_ivr, mock_tracker):
        mock_ivr.start_ivr = AsyncMock(
            return_value=IVRResult(
                outcome=IVROutcome.TIMEOUT,
                digit_pressed=None,
                channel_id="callee-ch-700",
            )
        )

        call_id = await _initiate(controller)

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-700"},
        }
        await controller.handle_stasis_start(event)

        assert call_id not in controller._active_calls
