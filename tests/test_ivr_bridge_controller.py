"""Unit tests for bot.telephony.ivr_bridge_controller — IVR-to-Agent Bridge.

Tests cover:
- initiate_ivr_bridge originates call with correct context and tracks it
- Bridge flow when callee presses bridge digit (StasisStart → IVR → bridge)
- Timeout/retry behavior when callee doesn't respond
- cleanup_call tears down all resources (bridge, channels, tracker)

Requirements: 1.1, 1.2, 1.3, 1.5, 1.6
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch, ANY

from bot.telephony.ivr_bridge_controller import (
    IVRBridgeConfig,
    IVRBridgeController,
    DEFAULT_AUDIO_PROMPT,
    DEFAULT_BRIDGE_DIGIT,
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
)
from bot.telephony.ivr_engine import IVROutcome, IVRResult
from bot.telephony.whisper_manager import WhisperContext
from bot.conference.manager import Conference


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_ari():
    """Create a mock ARIManager."""
    ari = MagicMock()
    ari.register_event_handler = MagicMock()
    ari.originate_call = AsyncMock(return_value="callee-ch-1")
    ari.hangup_channel = AsyncMock(return_value=True)
    ari.play_media = AsyncMock(return_value={"id": "playback-1"})
    return ari


@pytest.fixture
def mock_ivr():
    """Create a mock IVREngine."""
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
    """Create a mock DTMFHandler."""
    return MagicMock()


@pytest.fixture
def mock_conference():
    """Create a mock ConferenceManager."""
    conf = MagicMock()
    conference_obj = Conference(bridge_id="bridge-123")
    conf.create_conference = AsyncMock(return_value=conference_obj)
    conf.add_participant = AsyncMock(return_value=True)
    conf.end_conference = AsyncMock(return_value=True)
    return conf


@pytest.fixture
def mock_tracker():
    """Create a mock CallTracker."""
    tracker = MagicMock()
    tracker.register_call = AsyncMock()
    tracker.update_status = AsyncMock()
    tracker.end_call = AsyncMock()
    return tracker


@pytest.fixture
def mock_whisper():
    """Create a mock WhisperManager."""
    whisper = MagicMock()
    whisper.play_whisper = AsyncMock(return_value=True)
    return whisper


@pytest.fixture
def mock_bot():
    """Create a mock Telegram Bot."""
    bot = MagicMock()
    bot.send_message = AsyncMock()
    return bot


@pytest.fixture
def controller(mock_ari, mock_ivr, mock_dtmf, mock_conference, mock_tracker, mock_whisper, mock_bot):
    """Create an IVRBridgeController wired to all mocks."""
    return IVRBridgeController(
        ari_manager=mock_ari,
        ivr_engine=mock_ivr,
        dtmf_handler=mock_dtmf,
        conference_manager=mock_conference,
        call_tracker=mock_tracker,
        whisper_manager=mock_whisper,
        bot=mock_bot,
    )


# ---------------------------------------------------------------------------
# initiate_ivr_bridge
# ---------------------------------------------------------------------------


class TestInitiateIvrBridge:
    """Test initiate_ivr_bridge originates call with correct context.

    Requirements: 1.1, 1.2
    """

    @pytest.mark.asyncio
    async def test_originates_call_with_correct_params(self, controller, mock_ari):
        """originate_call should be called with the correct endpoint, extension, and context."""
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )

        mock_ari.originate_call.assert_awaited_once()
        call_kwargs = mock_ari.originate_call.call_args
        assert call_kwargs.kwargs["endpoint"] == "PJSIP/+15551234567@main-trunk"
        assert call_kwargs.kwargs["extension"] == "start"
        assert call_kwargs.kwargs["context"] == "ari-ivr-bridge"

    @pytest.mark.asyncio
    async def test_returns_success_with_call_id(self, controller):
        """Successful origination should return success=True and a call_id."""
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )

        assert result["success"] is True
        assert "call_id" in result
        assert len(result["call_id"]) > 0

    @pytest.mark.asyncio
    async def test_defines_ivr_menu_with_bridge_digit(self, controller, mock_ivr):
        """An IVR menu should be defined with the bridge digit mapped to transfer_to_agent."""
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )

        mock_ivr.define_menu.assert_called_once()
        call_args = mock_ivr.define_menu.call_args
        menu_id = call_args[0][0]
        steps = call_args[0][1]

        assert menu_id.startswith("ivr_bridge_")
        assert len(steps) == 1
        step = steps[0]
        assert DEFAULT_BRIDGE_DIGIT in step.valid_digits
        assert step.valid_digits[DEFAULT_BRIDGE_DIGIT].action_type == "transfer_to_agent"

    @pytest.mark.asyncio
    async def test_registers_call_in_tracker(self, controller, mock_tracker):
        """register_call should be called on CallTracker with correct data."""
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )

        mock_tracker.register_call.assert_awaited_once()
        record = mock_tracker.register_call.call_args[0][0]
        assert record.agent_telegram_id == 12345
        assert record.agent_phone == "6001"
        assert record.target_phone == "+15551234567"
        assert record.trunk == "main-trunk"
        assert record.caller_id_used == "+15559876543"
        assert record.status == "ringing"

    @pytest.mark.asyncio
    async def test_failure_when_originate_returns_none(self, controller, mock_ari):
        """When originate_call returns None, result should indicate failure."""
        mock_ari.originate_call = AsyncMock(return_value=None)

        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )

        assert result["success"] is False
        assert "call_id" in result

    @pytest.mark.asyncio
    async def test_custom_ivr_config_used(self, controller, mock_ivr):
        """A custom IVRBridgeConfig should override defaults."""
        config = IVRBridgeConfig(
            audio_prompt="sound:custom-prompt",
            bridge_digit="5",
            timeout_seconds=20,
            max_retries=5,
        )

        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
            ivr_config=config,
        )

        mock_ivr.define_menu.assert_called_once()
        steps = mock_ivr.define_menu.call_args[0][1]
        step = steps[0]
        assert step.audio_file == "sound:custom-prompt"
        assert "5" in step.valid_digits
        assert step.timeout_seconds == 20
        assert step.max_retries == 5

    @pytest.mark.asyncio
    async def test_default_config_when_none_provided(self, controller, mock_ivr):
        """When no IVR config is provided, defaults should be used."""
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )

        steps = mock_ivr.define_menu.call_args[0][1]
        step = steps[0]
        assert step.audio_file == DEFAULT_AUDIO_PROMPT
        assert step.timeout_seconds == DEFAULT_TIMEOUT_SECONDS
        assert step.max_retries == DEFAULT_MAX_RETRIES


# ---------------------------------------------------------------------------
# Bridge flow — callee presses bridge digit
# ---------------------------------------------------------------------------


class TestBridgeFlow:
    """Test the bridge flow when callee presses the bridge digit.

    Requirements: 1.2, 1.3, 1.6
    """

    async def _setup_call(self, controller):
        """Helper: initiate a call and return the call_id."""
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )
        return result["call_id"]

    @pytest.mark.asyncio
    async def test_stasis_start_triggers_ivr(self, controller, mock_ivr):
        """StasisStart with ivr_bridge channel type should start IVR on the callee channel."""
        call_id = await self._setup_call(controller)

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        mock_ivr.start_ivr.assert_awaited_once_with(
            "callee-ch-100", f"ivr_bridge_{call_id}"
        )

    @pytest.mark.asyncio
    async def test_transfer_to_agent_originates_agent_call(self, controller, mock_ari):
        """When IVR returns TRANSFER_TO_AGENT, an agent call should be originated."""
        call_id = await self._setup_call(controller)

        # Reset originate_call mock after the initial call setup
        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-1"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        # Agent call should have been originated
        mock_ari.originate_call.assert_awaited_once()
        agent_call_kwargs = mock_ari.originate_call.call_args.kwargs
        assert agent_call_kwargs["endpoint"] == "PJSIP/6001@main-trunk"
        assert agent_call_kwargs["extension"] == "agent"
        assert agent_call_kwargs["context"] == "ari-ivr-bridge"

    @pytest.mark.asyncio
    async def test_whisper_played_to_agent(self, controller, mock_ari, mock_whisper):
        """Whisper should be played on the agent channel before bridging."""
        call_id = await self._setup_call(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-1"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        mock_whisper.play_whisper.assert_awaited_once()
        whisper_kwargs = mock_whisper.play_whisper.call_args.kwargs
        assert whisper_kwargs["channel_id"] == "agent-ch-1"
        assert isinstance(whisper_kwargs["context"], WhisperContext)
        assert whisper_kwargs["context"].caller_number == "+15551234567"

    @pytest.mark.asyncio
    async def test_conference_bridge_created_and_both_added(
        self, controller, mock_ari, mock_conference
    ):
        """A conference bridge should be created and both channels added."""
        call_id = await self._setup_call(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-1"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        mock_conference.create_conference.assert_awaited_once_with(
            agent_number="6001"
        )
        # Both callee and agent should be added
        add_calls = mock_conference.add_participant.call_args_list
        assert len(add_calls) == 2

        # Callee added as "target"
        callee_call = add_calls[0]
        assert callee_call[0][0] == "bridge-123"
        assert callee_call[0][1] == "callee-ch-100"
        assert callee_call[0][2] == "target"

        # Agent added as "agent"
        agent_call = add_calls[1]
        assert agent_call[0][0] == "bridge-123"
        assert agent_call[0][1] == "agent-ch-1"
        assert agent_call[0][2] == "agent"

    @pytest.mark.asyncio
    async def test_tracker_updated_to_connected(self, controller, mock_ari, mock_tracker):
        """CallTracker status should be updated to 'connected' during bridge flow."""
        call_id = await self._setup_call(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-1"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        # update_status should be called at least once with "connected"
        connected_calls = [
            c for c in mock_tracker.update_status.call_args_list
            if c[0] == (call_id, "connected")
        ]
        assert len(connected_calls) >= 1

    @pytest.mark.asyncio
    async def test_stasis_start_ignores_unknown_call_id(self, controller, mock_ivr):
        """StasisStart with an unknown call_id should be ignored."""
        event = {
            "args": ["unknown-call-id", "ivr_bridge"],
            "channel": {"id": "ch-999"},
        }
        await controller.handle_stasis_start(event)

        mock_ivr.start_ivr.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_stasis_start_ignores_wrong_channel_type(self, controller, mock_ivr):
        """StasisStart with a non-ivr_bridge channel type should be ignored."""
        call_id = await self._setup_call(controller)

        event = {
            "args": [call_id, "some_other_type"],
            "channel": {"id": "ch-999"},
        }
        await controller.handle_stasis_start(event)

        mock_ivr.start_ivr.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_agent_origination_failure_cleans_up(
        self, controller, mock_ari, mock_bot
    ):
        """If agent origination fails, callee should be hung up and agent notified."""
        call_id = await self._setup_call(controller)

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = None  # Agent origination fails

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        # Callee channel should be hung up
        mock_ari.hangup_channel.assert_any_await("callee-ch-100")
        # Agent should be notified
        mock_bot.send_message.assert_awaited_once()


# ---------------------------------------------------------------------------
# Timeout behavior — callee doesn't respond
# ---------------------------------------------------------------------------


class TestTimeoutBehavior:
    """Test timeout/retry behavior when callee doesn't respond.

    Requirements: 1.5
    """

    @pytest.mark.asyncio
    async def test_timeout_notifies_agent(self, controller, mock_ivr, mock_bot, mock_tracker):
        """When IVR times out, the agent should be notified via Telegram."""
        mock_ivr.start_ivr = AsyncMock(
            return_value=IVRResult(
                outcome=IVROutcome.TIMEOUT,
                digit_pressed=None,
                channel_id="callee-ch-100",
            )
        )

        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )
        call_id = result["call_id"]

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        # Agent should be notified about the timeout
        mock_bot.send_message.assert_awaited_once()
        send_kwargs = mock_bot.send_message.call_args.kwargs
        assert send_kwargs["chat_id"] == 12345
        assert "not bridged" in send_kwargs["text"] or "did not respond" in send_kwargs["text"]

    @pytest.mark.asyncio
    async def test_timeout_ends_call_in_tracker(self, controller, mock_ivr, mock_tracker):
        """When IVR times out, the call should be ended in the tracker."""
        mock_ivr.start_ivr = AsyncMock(
            return_value=IVRResult(
                outcome=IVROutcome.TIMEOUT,
                digit_pressed=None,
                channel_id="callee-ch-100",
            )
        )

        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )
        call_id = result["call_id"]

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        mock_tracker.end_call.assert_awaited_once_with(call_id, "no-answer")

    @pytest.mark.asyncio
    async def test_hangup_outcome_ends_call(self, controller, mock_ivr, mock_tracker):
        """When callee hangs up during IVR, the call should be ended."""
        mock_ivr.start_ivr = AsyncMock(
            return_value=IVRResult(
                outcome=IVROutcome.HANGUP,
                digit_pressed=None,
                channel_id="callee-ch-100",
            )
        )

        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )
        call_id = result["call_id"]

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        mock_tracker.end_call.assert_awaited_once_with(call_id, "no-answer")


# ---------------------------------------------------------------------------
# cleanup_call
# ---------------------------------------------------------------------------


class TestCleanupCall:
    """Test cleanup_call tears down all resources.

    Requirements: 1.5
    """

    @pytest.mark.asyncio
    async def test_cleanup_destroys_conference(
        self, controller, mock_ari, mock_conference, mock_tracker
    ):
        """cleanup_call should destroy the conference bridge."""
        # Set up a call with a bridge
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )
        call_id = result["call_id"]

        # Simulate the bridge flow to set bridge_id
        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-1"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        mock_conference.end_conference.reset_mock()
        mock_ari.hangup_channel.reset_mock()
        mock_tracker.end_call.reset_mock()

        await controller.cleanup_call(call_id)

        mock_conference.end_conference.assert_awaited_once_with("bridge-123")

    @pytest.mark.asyncio
    async def test_cleanup_hangs_up_both_channels(
        self, controller, mock_ari, mock_conference, mock_tracker
    ):
        """cleanup_call should hang up both callee and agent channels."""
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )
        call_id = result["call_id"]

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-1"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        mock_ari.hangup_channel.reset_mock()

        await controller.cleanup_call(call_id)

        hangup_calls = [c[0][0] for c in mock_ari.hangup_channel.call_args_list]
        assert "callee-ch-100" in hangup_calls
        assert "agent-ch-1" in hangup_calls

    @pytest.mark.asyncio
    async def test_cleanup_ends_call_in_tracker(
        self, controller, mock_ari, mock_conference, mock_tracker
    ):
        """cleanup_call should end the call in CallTracker with 'answered' disposition."""
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )
        call_id = result["call_id"]

        mock_ari.originate_call.reset_mock()
        mock_ari.originate_call.return_value = "agent-ch-1"

        event = {
            "args": [call_id, "ivr_bridge"],
            "channel": {"id": "callee-ch-100"},
        }
        await controller.handle_stasis_start(event)

        mock_tracker.end_call.reset_mock()

        await controller.cleanup_call(call_id)

        mock_tracker.end_call.assert_awaited_once_with(call_id, "answered")

    @pytest.mark.asyncio
    async def test_cleanup_unknown_call_does_not_raise(self, controller):
        """cleanup_call with an unknown call_id should not raise."""
        # Should not raise
        await controller.cleanup_call("nonexistent-call-id")

    @pytest.mark.asyncio
    async def test_cleanup_without_bridge_still_hangs_up(
        self, controller, mock_ari, mock_conference, mock_tracker
    ):
        """cleanup_call on a call without a bridge should still hang up channels."""
        result = await controller.initiate_ivr_bridge(
            target_number="+15551234567",
            trunk="main-trunk",
            caller_id="+15559876543",
            agent_telegram_id=12345,
            agent_phone="6001",
        )
        call_id = result["call_id"]

        # Don't simulate bridge flow — no bridge_id set
        mock_ari.hangup_channel.reset_mock()
        mock_tracker.end_call.reset_mock()

        await controller.cleanup_call(call_id)

        # Conference end should not be called (no bridge_id)
        mock_conference.end_conference.assert_not_awaited()
        # But callee channel should still be hung up
        mock_ari.hangup_channel.assert_any_await("callee-ch-1")
        # Tracker should still end the call
        mock_tracker.end_call.assert_awaited_once_with(call_id, "answered")


# ---------------------------------------------------------------------------
# Event handler registration
# ---------------------------------------------------------------------------


class TestEventHandlerRegistration:
    """Verify IVRBridgeController registers for StasisStart on init."""

    def test_registers_stasis_start_handler(self, mock_ari, mock_ivr, mock_dtmf, mock_conference, mock_tracker, mock_whisper):
        ctrl = IVRBridgeController(
            ari_manager=mock_ari,
            ivr_engine=mock_ivr,
            dtmf_handler=mock_dtmf,
            conference_manager=mock_conference,
            call_tracker=mock_tracker,
            whisper_manager=mock_whisper,
        )
        mock_ari.register_event_handler.assert_called_once_with(
            "StasisStart", ctrl.handle_stasis_start
        )
