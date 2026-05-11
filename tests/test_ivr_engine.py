"""Unit tests for bot.telephony.ivr_engine — IVR menu orchestration.

Tests cover:
- Menu definition and storage
- start_ivr with unknown menu returns HANGUP
- Valid digit triggers correct action (transfer_to_agent, hangup, replay, sub_menu)
- Invalid digit plays invalid-input audio and retries
- Timeout retries up to max_retries then plays goodbye and hangs up
- Sub-menu navigation
- All steps completed returns COMPLETED

Requirements: 5.4, 5.5, 5.6
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch, call

import pytest

from bot.telephony.ivr_engine import (
    DEFAULT_GOODBYE_AUDIO,
    DEFAULT_INVALID_INPUT_AUDIO,
    IVRAction,
    IVREngine,
    IVRMenuStep,
    IVROutcome,
    IVRResult,
)
from bot.utils.ari_manager import ARIManager
from bot.telephony.dtmf_handler import DTMFHandler


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_step(
    audio: str = "sound:welcome",
    digits: dict | None = None,
    timeout: int = 10,
    max_retries: int = 3,
) -> IVRMenuStep:
    """Build an IVRMenuStep with sensible defaults."""
    return IVRMenuStep(
        audio_file=audio,
        valid_digits=digits or {},
        timeout_seconds=timeout,
        max_retries=max_retries,
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def ari() -> ARIManager:
    """Create an ARIManager mock with async methods."""
    mock = MagicMock(spec=ARIManager)
    mock.play_media = AsyncMock(return_value={"id": "playback-1"})
    mock.hangup_channel = AsyncMock(return_value=True)
    return mock


@pytest.fixture
def dtmf() -> DTMFHandler:
    """Create a DTMFHandler mock."""
    mock = MagicMock(spec=DTMFHandler)
    mock.register_callback = MagicMock()
    mock.unregister_callback = MagicMock()
    return mock


@pytest.fixture
def engine(ari, dtmf) -> IVREngine:
    """Create an IVREngine wired to mock ARI and DTMF."""
    return IVREngine(ari, dtmf)


# ---------------------------------------------------------------------------
# Menu definition
# ---------------------------------------------------------------------------

class TestDefineMenu:
    def test_define_menu_stores_steps(self, engine: IVREngine):
        """define_menu should store the menu steps under the given ID."""
        steps = [_make_step("sound:hello"), _make_step("sound:options")]
        engine.define_menu("main", steps)

        assert "main" in engine._menus
        assert len(engine._menus["main"]) == 2

    def test_define_menu_copies_list(self, engine: IVREngine):
        """define_menu should store a copy, not a reference to the original list."""
        steps = [_make_step()]
        engine.define_menu("main", steps)

        steps.append(_make_step("sound:extra"))
        assert len(engine._menus["main"]) == 1

    def test_define_multiple_menus(self, engine: IVREngine):
        """Multiple menus can be defined independently."""
        engine.define_menu("menu-a", [_make_step("sound:a")])
        engine.define_menu("menu-b", [_make_step("sound:b")])

        assert "menu-a" in engine._menus
        assert "menu-b" in engine._menus

    def test_redefine_menu_overwrites(self, engine: IVREngine):
        """Redefining a menu replaces the previous definition."""
        engine.define_menu("main", [_make_step("sound:old")])
        engine.define_menu("main", [_make_step("sound:new1"), _make_step("sound:new2")])

        assert len(engine._menus["main"]) == 2
        assert engine._menus["main"][0].audio_file == "sound:new1"


# ---------------------------------------------------------------------------
# start_ivr — unknown menu
# ---------------------------------------------------------------------------

class TestStartIvrUnknownMenu:
    @pytest.mark.asyncio
    async def test_unknown_menu_returns_hangup(self, engine: IVREngine):
        """start_ivr with an unregistered menu_id should return HANGUP."""
        result = await engine.start_ivr("ch-1", "nonexistent")

        assert result.outcome == IVROutcome.HANGUP
        assert result.digit_pressed is None
        assert result.channel_id == "ch-1"


# ---------------------------------------------------------------------------
# Valid digit actions
# ---------------------------------------------------------------------------

class TestValidDigitActions:
    @pytest.mark.asyncio
    async def test_transfer_to_agent(self, engine: IVREngine, ari, dtmf):
        """Pressing a digit mapped to transfer_to_agent returns TRANSFER_TO_AGENT."""
        step = _make_step(digits={
            "1": IVRAction(action_type="transfer_to_agent", target="queue-sales"),
        })
        engine.define_menu("main", [step])

        # Simulate the DTMF callback: when register_callback is called,
        # capture the callback and invoke it with digit "1"
        async def _simulate_digit(*args, **kwargs):
            # _play_and_collect registers a callback then plays media.
            # We intercept register_callback to get the callback function.
            pass

        captured_cb = None

        def capture_register(channel_id, callback):
            nonlocal captured_cb
            captured_cb = callback

        dtmf.register_callback.side_effect = capture_register

        # We need to patch _play_and_collect to simulate digit input
        async def mock_play_and_collect(channel_id, step):
            return "1"

        with patch.object(engine, "_play_and_collect", side_effect=mock_play_and_collect):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT
        assert result.digit_pressed == "1"
        assert result.channel_id == "ch-1"

    @pytest.mark.asyncio
    async def test_hangup_action(self, engine: IVREngine, ari):
        """Pressing a digit mapped to hangup plays goodbye and returns HANGUP."""
        step = _make_step(digits={
            "9": IVRAction(action_type="hangup"),
        })
        engine.define_menu("main", [step])

        async def mock_play_and_collect(channel_id, step):
            return "9"

        with patch.object(engine, "_play_and_collect", side_effect=mock_play_and_collect):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.HANGUP
        assert result.digit_pressed == "9"
        # Should have played goodbye audio and hung up
        ari.play_media.assert_any_call("ch-1", DEFAULT_GOODBYE_AUDIO)
        ari.hangup_channel.assert_awaited_once_with("ch-1")

    @pytest.mark.asyncio
    async def test_replay_action_continues_step(self, engine: IVREngine, ari):
        """Pressing a digit mapped to replay should replay the step, then proceed."""
        call_count = 0

        async def mock_play_and_collect(channel_id, step):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return "0"  # replay digit
            return "1"  # transfer digit on second play

        step = _make_step(digits={
            "0": IVRAction(action_type="replay"),
            "1": IVRAction(action_type="transfer_to_agent"),
        })
        engine.define_menu("main", [step])

        with patch.object(engine, "_play_and_collect", side_effect=mock_play_and_collect):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT
        assert result.digit_pressed == "1"
        assert call_count == 2


# ---------------------------------------------------------------------------
# Invalid digit handling
# ---------------------------------------------------------------------------

class TestInvalidDigit:
    @pytest.mark.asyncio
    async def test_invalid_digit_plays_invalid_audio_and_retries(self, engine: IVREngine, ari):
        """An invalid digit should play invalid-input audio and retry the step."""
        call_count = 0

        async def mock_play_and_collect(channel_id, step):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return "5"  # invalid digit (not in valid_digits)
            return "1"  # valid digit on retry

        step = _make_step(digits={
            "1": IVRAction(action_type="transfer_to_agent"),
        })
        engine.define_menu("main", [step])

        with patch.object(engine, "_play_and_collect", side_effect=mock_play_and_collect):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT
        assert result.digit_pressed == "1"
        # Invalid-input audio should have been played once
        ari.play_media.assert_any_call("ch-1", DEFAULT_INVALID_INPUT_AUDIO)


# ---------------------------------------------------------------------------
# Timeout and retry logic
# ---------------------------------------------------------------------------

class TestTimeoutRetry:
    @pytest.mark.asyncio
    async def test_timeout_retries_then_hangup(self, engine: IVREngine, ari):
        """After max_retries timeouts, should play goodbye and hangup."""
        step = _make_step(
            digits={"1": IVRAction(action_type="transfer_to_agent")},
            max_retries=2,
        )
        engine.define_menu("main", [step])

        # Always return None (timeout)
        async def mock_play_and_collect(channel_id, step):
            return None

        with patch.object(engine, "_play_and_collect", side_effect=mock_play_and_collect):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.TIMEOUT
        assert result.digit_pressed is None
        assert result.channel_id == "ch-1"
        # Should have played goodbye and hung up
        ari.play_media.assert_any_call("ch-1", DEFAULT_GOODBYE_AUDIO)
        ari.hangup_channel.assert_awaited_once_with("ch-1")

    @pytest.mark.asyncio
    async def test_timeout_then_valid_digit(self, engine: IVREngine, ari):
        """A timeout followed by a valid digit on retry should succeed."""
        call_count = 0

        async def mock_play_and_collect(channel_id, step):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return None  # timeout
            return "1"  # valid digit on retry

        step = _make_step(
            digits={"1": IVRAction(action_type="transfer_to_agent")},
            max_retries=3,
        )
        engine.define_menu("main", [step])

        with patch.object(engine, "_play_and_collect", side_effect=mock_play_and_collect):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT
        assert result.digit_pressed == "1"

    @pytest.mark.asyncio
    async def test_max_retries_zero_hangs_up_immediately(self, engine: IVREngine, ari):
        """With max_retries=0, a single timeout should trigger hangup."""
        step = _make_step(
            digits={"1": IVRAction(action_type="transfer_to_agent")},
            max_retries=0,
        )
        engine.define_menu("main", [step])

        async def mock_play_and_collect(channel_id, step):
            return None  # timeout

        with patch.object(engine, "_play_and_collect", side_effect=mock_play_and_collect):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.TIMEOUT
        ari.hangup_channel.assert_awaited_once()


# ---------------------------------------------------------------------------
# Sub-menu navigation
# ---------------------------------------------------------------------------

class TestSubMenu:
    @pytest.mark.asyncio
    async def test_sub_menu_navigation(self, engine: IVREngine, ari):
        """Pressing a digit mapped to sub_menu should enter the sub-menu."""
        main_step = _make_step(digits={
            "2": IVRAction(action_type="sub_menu", target="support"),
        })
        sub_step = _make_step(digits={
            "1": IVRAction(action_type="transfer_to_agent", target="support-queue"),
        })

        engine.define_menu("main", [main_step])
        engine.define_menu("support", [sub_step])

        call_count = 0

        async def mock_play_and_collect(channel_id, step):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return "2"  # go to sub-menu
            return "1"  # transfer in sub-menu

        with patch.object(engine, "_play_and_collect", side_effect=mock_play_and_collect):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT
        assert result.digit_pressed == "1"

    @pytest.mark.asyncio
    async def test_sub_menu_not_found_hangs_up(self, engine: IVREngine, ari):
        """If the sub-menu target doesn't exist, should hangup."""
        step = _make_step(digits={
            "2": IVRAction(action_type="sub_menu", target="nonexistent"),
        })
        engine.define_menu("main", [step])

        async def mock_play_and_collect(channel_id, step):
            return "2"

        with patch.object(engine, "_play_and_collect", side_effect=mock_play_and_collect):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.HANGUP
        ari.hangup_channel.assert_awaited_once_with("ch-1")


# ---------------------------------------------------------------------------
# All steps completed
# ---------------------------------------------------------------------------

class TestAllStepsCompleted:
    @pytest.mark.asyncio
    async def test_all_steps_completed_returns_completed(self, engine: IVREngine, ari):
        """When all steps complete without a terminal action, return COMPLETED."""
        # Steps with replay action — after replay, the step loop continues
        # to the next step. We'll use steps that just get replayed once
        # then the loop moves on.
        step1 = _make_step(audio="sound:step1", digits={
            "0": IVRAction(action_type="replay"),
        })
        step2 = _make_step(audio="sound:step2", digits={
            "0": IVRAction(action_type="replay"),
        })

        engine.define_menu("main", [step1, step2])

        # For each step, first press replay, then on the second call
        # the step returns replay outcome which causes `continue` in the
        # main loop. We need to simulate the _execute_step returning REPLAY.
        # Actually, looking at the code more carefully: replay is handled
        # inside _execute_step (the while loop continues). The outer loop
        # only sees REPLAY as a safety net and does `continue`.
        #
        # The simplest way to get COMPLETED: define steps with no terminal
        # actions where the digit leads to replay, and eventually the step
        # finishes. But actually, looking at the code, _execute_step only
        # returns when it hits a terminal action or exceeds retries.
        # The replay action just `continue`s the inner while loop.
        #
        # To get COMPLETED, we need steps that don't return terminal actions.
        # The only way _execute_step returns non-terminal is REPLAY (safety net).
        # Let's mock _execute_step directly to return REPLAY for each step.

        async def mock_execute_step(channel_id, step, step_index):
            return IVRResult(
                outcome=IVROutcome.REPLAY,
                digit_pressed=None,
                channel_id=channel_id,
            )

        with patch.object(engine, "_execute_step", side_effect=mock_execute_step):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.COMPLETED
        assert result.channel_id == "ch-1"

    @pytest.mark.asyncio
    async def test_empty_menu_returns_completed(self, engine: IVREngine):
        """A menu with no steps should immediately return COMPLETED."""
        engine.define_menu("empty", [])

        result = await engine.start_ivr("ch-1", "empty")

        assert result.outcome == IVROutcome.COMPLETED
        assert result.digit_pressed is None


# ---------------------------------------------------------------------------
# _play_and_collect integration
# ---------------------------------------------------------------------------

class TestPlayAndCollect:
    @pytest.mark.asyncio
    async def test_play_and_collect_registers_and_unregisters_callback(
        self, engine: IVREngine, ari, dtmf
    ):
        """_play_and_collect should register a DTMF callback and unregister on completion."""
        step = _make_step(timeout=1)

        # Simulate a digit press by resolving the future when register_callback is called
        def simulate_register(channel_id, callback):
            # Schedule the callback to fire shortly after registration
            async def _fire():
                await asyncio.sleep(0.05)
                await callback("5", channel_id)
            asyncio.ensure_future(_fire())

        dtmf.register_callback.side_effect = simulate_register

        digit = await engine._play_and_collect("ch-1", step)

        assert digit == "5"
        dtmf.register_callback.assert_called_once()
        dtmf.unregister_callback.assert_called_once_with("ch-1")
        ari.play_media.assert_awaited_once_with("ch-1", "sound:welcome")

    @pytest.mark.asyncio
    async def test_play_and_collect_timeout_returns_none(
        self, engine: IVREngine, ari, dtmf
    ):
        """_play_and_collect should return None on timeout."""
        step = _make_step(timeout=0)  # immediate timeout

        # Don't simulate any digit press — let it time out
        dtmf.register_callback.side_effect = None

        digit = await engine._play_and_collect("ch-1", step)

        assert digit is None
        dtmf.unregister_callback.assert_called_once_with("ch-1")

    @pytest.mark.asyncio
    async def test_play_and_collect_plays_audio(
        self, engine: IVREngine, ari, dtmf
    ):
        """_play_and_collect should play the step's audio file via ARI."""
        step = _make_step(audio="sound:custom-prompt", timeout=0)

        digit = await engine._play_and_collect("ch-1", step)

        ari.play_media.assert_awaited_once_with("ch-1", "sound:custom-prompt")


# ---------------------------------------------------------------------------
# IVRResult and IVROutcome data classes
# ---------------------------------------------------------------------------

class TestDataClasses:
    def test_ivr_result_fields(self):
        """IVRResult should store outcome, digit_pressed, and channel_id."""
        result = IVRResult(
            outcome=IVROutcome.TRANSFER_TO_AGENT,
            digit_pressed="1",
            channel_id="ch-42",
        )
        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT
        assert result.digit_pressed == "1"
        assert result.channel_id == "ch-42"

    def test_ivr_outcome_values(self):
        """IVROutcome enum should have all expected values."""
        assert IVROutcome.TRANSFER_TO_AGENT == "transfer_to_agent"
        assert IVROutcome.SUB_MENU == "sub_menu"
        assert IVROutcome.REPLAY == "replay"
        assert IVROutcome.HANGUP == "hangup"
        assert IVROutcome.TIMEOUT == "timeout"
        assert IVROutcome.COMPLETED == "completed"

    def test_ivr_action_defaults(self):
        """IVRAction target should default to None."""
        action = IVRAction(action_type="hangup")
        assert action.target is None

    def test_ivr_menu_step_defaults(self):
        """IVRMenuStep should have sensible defaults."""
        step = IVRMenuStep(audio_file="sound:test")
        assert step.timeout_seconds == 10
        assert step.max_retries == 3
        assert step.invalid_input_audio == DEFAULT_INVALID_INPUT_AUDIO
        assert step.valid_digits == {}
        assert step.input_type == "dtmf"

    def test_ivr_menu_step_custom_input_type(self):
        """IVRMenuStep should accept a custom input_type value.

        **Validates: Requirements 22.1, 22.2, 22.3**
        """
        step = IVRMenuStep(audio_file="sound:test", input_type="asr")
        assert step.input_type == "asr"

    def test_default_audio_constants(self):
        """Default audio constants should be set."""
        assert DEFAULT_INVALID_INPUT_AUDIO == "sound:invalid"
        assert DEFAULT_GOODBYE_AUDIO == "sound:goodbye"


# ---------------------------------------------------------------------------
# input_type passthrough (ASR placeholder — Req 22)
# ---------------------------------------------------------------------------

class TestInputTypePassthrough:
    """Verify that IVREngine respects the input_type field on IVRMenuStep.

    **Validates: Requirements 22.1, 22.2, 22.3**
    """

    @pytest.mark.asyncio
    async def test_dtmf_input_type_works_normally(self, engine: IVREngine, ari):
        """A step with input_type='dtmf' should behave identically to the default."""
        step = IVRMenuStep(
            audio_file="sound:prompt",
            valid_digits={"1": IVRAction(action_type="transfer_to_agent")},
            input_type="dtmf",
        )
        engine.define_menu("main", [step])

        async def mock_play_and_collect(channel_id, step):
            return "1"

        with patch.object(engine, "_play_and_collect", side_effect=mock_play_and_collect):
            result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT

    @pytest.mark.asyncio
    async def test_non_dtmf_input_type_falls_back_gracefully(self, engine: IVREngine, ari, dtmf):
        """A step with an unsupported input_type should log a warning and fall back to DTMF collection."""
        step = IVRMenuStep(
            audio_file="sound:prompt",
            valid_digits={"1": IVRAction(action_type="transfer_to_agent")},
            input_type="asr",
            timeout_seconds=1,
        )
        engine.define_menu("main", [step])

        # Simulate a digit press even though input_type is "asr" — the
        # engine should fall back to DTMF and still work.
        def simulate_register(channel_id, callback):
            async def _fire():
                await asyncio.sleep(0.05)
                await callback("1", channel_id)
            asyncio.ensure_future(_fire())

        dtmf.register_callback.side_effect = simulate_register

        result = await engine.start_ivr("ch-1", "main")

        assert result.outcome == IVROutcome.TRANSFER_TO_AGENT
        assert result.digit_pressed == "1"

    def test_input_type_preserved_in_menu_definition(self, engine: IVREngine):
        """input_type should be preserved when a menu is defined and retrieved."""
        step = IVRMenuStep(audio_file="sound:test", input_type="asr")
        engine.define_menu("main", [step])

        stored_step = engine._menus["main"][0]
        assert stored_step.input_type == "asr"
