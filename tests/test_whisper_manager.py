"""Unit tests for bot.telephony.whisper_manager — WhisperManager.

Covers:
- Template rendering with all WhisperContext fields populated
- Template rendering with None fields replaced by "unknown"
- Template rendering with unknown template_id falls back to default
- Template rendering for each template type
- play_whisper blocks until PlaybackFinished event
- Fallback to pre-recorded template when TTS unavailable

Requirements: 23.1, 23.5, 23.6
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.telephony.whisper_manager import (
    DEFAULT_WHISPER_TEMPLATES,
    WhisperContext,
    WhisperManager,
)
from bot.utils.ari_manager import ARIManager


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def ari() -> ARIManager:
    """Create an ARIManager mock with async methods."""
    mock = MagicMock(spec=ARIManager)
    mock.play_media = AsyncMock(return_value={"id": "playback-1"})
    mock.stop_playback = AsyncMock(return_value=True)
    mock.register_event_handler = MagicMock()
    mock.unregister_event_handler = MagicMock()
    return mock


@pytest.fixture
def tts_builder() -> MagicMock:
    """Create a mock TTSScriptBuilder."""
    mock = MagicMock()
    mock.generate_audio = AsyncMock(return_value=MagicMock(audio_id="audio-123"))
    mock.deploy_audio = AsyncMock(return_value="sound:custom/whisper_audio_123")
    return mock


@pytest.fixture
def manager(ari) -> WhisperManager:
    """Create a WhisperManager with no TTS (fallback mode)."""
    return WhisperManager(ari_manager=ari, tts_builder=None)


@pytest.fixture
def manager_with_tts(ari, tts_builder) -> WhisperManager:
    """Create a WhisperManager with a mock TTS builder."""
    return WhisperManager(ari_manager=ari, tts_builder=tts_builder)


@pytest.fixture
def full_context() -> WhisperContext:
    """Create a WhisperContext with all fields populated."""
    return WhisperContext(
        campaign_name="Summer Sale",
        caller_number="+15551234567",
        lead_name="John Doe",
        transferring_agent_name="Agent Smith",
        call_duration_seconds=120,
        participant_count=3,
        call_purpose="Sales follow-up",
    )


# ---------------------------------------------------------------------------
# Template rendering — all context fields populated
# ---------------------------------------------------------------------------

class TestRenderTemplateAllFields:
    """Test _render_template with all WhisperContext fields populated.

    **Validates: Requirements 23.5**
    """

    def test_default_template_with_all_fields(self, manager, full_context):
        """Default template should render caller_number from context."""
        result = manager._render_template("default", full_context)
        assert "+15551234567" in result
        assert "Incoming call from" in result

    def test_campaign_bridge_template_with_all_fields(self, manager, full_context):
        """campaign_bridge template should include campaign_name, caller_number, lead_name."""
        result = manager._render_template("campaign_bridge", full_context)
        assert "Summer Sale" in result
        assert "+15551234567" in result
        assert "John Doe" in result

    def test_warm_transfer_template_with_all_fields(self, manager, full_context):
        """warm_transfer template should include agent name, caller number, duration."""
        result = manager._render_template("warm_transfer", full_context)
        assert "Agent Smith" in result
        assert "+15551234567" in result
        assert "120" in result

    def test_blind_transfer_template_with_all_fields(self, manager, full_context):
        """blind_transfer template should include agent name and caller number."""
        result = manager._render_template("blind_transfer", full_context)
        assert "Agent Smith" in result
        assert "+15551234567" in result

    def test_add_party_template_with_all_fields(self, manager, full_context):
        """add_party template should include participant count and call purpose."""
        result = manager._render_template("add_party", full_context)
        assert "3" in result
        assert "Sales follow-up" in result


# ---------------------------------------------------------------------------
# Template rendering — None fields replaced by "unknown"
# ---------------------------------------------------------------------------

class TestRenderTemplateNoneFields:
    """Test _render_template with None fields replaced by 'unknown'.

    **Validates: Requirements 23.5**
    """

    def test_none_caller_number_becomes_unknown(self, manager):
        """When caller_number is None, it should be replaced with 'unknown'."""
        ctx = WhisperContext()
        result = manager._render_template("default", ctx)
        assert "unknown" in result

    def test_none_campaign_name_becomes_unknown(self, manager):
        """When campaign_name is None, it should be replaced with 'unknown'."""
        ctx = WhisperContext(caller_number="+15559999999")
        result = manager._render_template("campaign_bridge", ctx)
        assert "unknown" in result
        assert "+15559999999" in result

    def test_all_none_fields_become_unknown(self, manager):
        """All None fields should be replaced with 'unknown' in the rendered text."""
        ctx = WhisperContext()
        result = manager._render_template("warm_transfer", ctx)
        # transferring_agent_name, caller_number, call_duration_seconds all None
        assert result.count("unknown") >= 3


# ---------------------------------------------------------------------------
# Template rendering — unknown template_id falls back to default
# ---------------------------------------------------------------------------

class TestRenderTemplateUnknownId:
    """Test _render_template with unknown template_id falls back to default.

    **Validates: Requirements 23.5**
    """

    def test_unknown_template_id_uses_default(self, manager, full_context):
        """An unrecognised template_id should fall back to the default template."""
        result = manager._render_template("nonexistent_template", full_context)
        expected = DEFAULT_WHISPER_TEMPLATES["default"].format(
            campaign_name="Summer Sale",
            caller_number="+15551234567",
            lead_name="John Doe",
            transferring_agent_name="Agent Smith",
            call_duration_seconds="120",
            participant_count="3",
            call_purpose="Sales follow-up",
        )
        assert result == expected

    def test_unknown_template_id_still_substitutes_fields(self, manager):
        """Fallback to default should still substitute context fields."""
        ctx = WhisperContext(caller_number="+15550001111")
        result = manager._render_template("totally_bogus", ctx)
        assert "+15550001111" in result


# ---------------------------------------------------------------------------
# Template rendering — each template type
# ---------------------------------------------------------------------------

class TestRenderTemplateTypes:
    """Test each template type renders correctly.

    **Validates: Requirements 23.5**
    """

    def test_all_template_ids_exist(self):
        """All expected template IDs should be present in DEFAULT_WHISPER_TEMPLATES."""
        expected_ids = {"default", "campaign_bridge", "warm_transfer", "blind_transfer", "add_party"}
        assert expected_ids == set(DEFAULT_WHISPER_TEMPLATES.keys())

    def test_default_template_format(self, manager):
        """Default template should mention 'Incoming call from'."""
        ctx = WhisperContext(caller_number="+15550000000")
        result = manager._render_template("default", ctx)
        assert "Incoming call from +15550000000" in result

    def test_campaign_bridge_template_format(self, manager):
        """campaign_bridge template should mention 'Campaign' and 'Caller'."""
        ctx = WhisperContext(
            campaign_name="Test Campaign",
            caller_number="+15551112222",
            lead_name="Jane Doe",
        )
        result = manager._render_template("campaign_bridge", ctx)
        assert "Campaign Test Campaign" in result
        assert "Caller +15551112222" in result
        assert "Jane Doe" in result

    def test_warm_transfer_template_format(self, manager):
        """warm_transfer template should mention 'Warm transfer from'."""
        ctx = WhisperContext(
            transferring_agent_name="Bob",
            caller_number="+15553334444",
            call_duration_seconds=60,
        )
        result = manager._render_template("warm_transfer", ctx)
        assert "Warm transfer from Bob" in result
        assert "60 seconds" in result

    def test_blind_transfer_template_format(self, manager):
        """blind_transfer template should mention 'Blind transfer from'."""
        ctx = WhisperContext(
            transferring_agent_name="Alice",
            caller_number="+15555556666",
        )
        result = manager._render_template("blind_transfer", ctx)
        assert "Blind transfer from Alice" in result
        assert "+15555556666" in result

    def test_add_party_template_format(self, manager):
        """add_party template should mention 'Joining conference'."""
        ctx = WhisperContext(
            participant_count=2,
            call_purpose="Team sync",
        )
        result = manager._render_template("add_party", ctx)
        assert "Joining conference with 2 participants" in result
        assert "Team sync" in result


# ---------------------------------------------------------------------------
# play_whisper blocks until PlaybackFinished
# ---------------------------------------------------------------------------

class TestPlayWhisperBlocksUntilFinished:
    """Test play_whisper blocks until PlaybackFinished event.

    **Validates: Requirements 23.1, 23.6**
    """

    @pytest.mark.asyncio
    async def test_play_whisper_returns_true_after_playback_finished(
        self, manager, ari
    ):
        """play_whisper should return True after PlaybackFinished event fires."""
        captured_callback = None

        def capture_register(event_type, callback):
            nonlocal captured_callback
            if event_type == "PlaybackFinished":
                captured_callback = callback

        ari.register_event_handler.side_effect = capture_register

        async def simulate_playback_finished():
            """Wait briefly then fire the PlaybackFinished event."""
            await asyncio.sleep(0.05)
            assert captured_callback is not None
            await captured_callback({
                "type": "PlaybackFinished",
                "playback": {"id": "playback-1"},
            })

        ctx = WhisperContext(caller_number="+15551234567")

        # Run play_whisper and the simulated event concurrently
        task = asyncio.create_task(simulate_playback_finished())
        result = await manager.play_whisper("ch-agent-1", ctx)
        await task

        assert result is True

    @pytest.mark.asyncio
    async def test_play_whisper_calls_play_media(self, manager, ari):
        """play_whisper should call ARI play_media on the agent channel."""
        captured_callback = None

        def capture_register(event_type, callback):
            nonlocal captured_callback
            if event_type == "PlaybackFinished":
                captured_callback = callback

        ari.register_event_handler.side_effect = capture_register

        async def simulate_playback_finished():
            await asyncio.sleep(0.05)
            assert captured_callback is not None
            await captured_callback({
                "type": "PlaybackFinished",
                "playback": {"id": "playback-1"},
            })

        ctx = WhisperContext(caller_number="+15551234567")
        task = asyncio.create_task(simulate_playback_finished())
        await manager.play_whisper("ch-agent-1", ctx)
        await task

        ari.play_media.assert_awaited_once()
        call_args = ari.play_media.call_args
        assert call_args[0][0] == "ch-agent-1"

    @pytest.mark.asyncio
    async def test_play_whisper_registers_and_unregisters_handler(
        self, manager, ari
    ):
        """play_whisper should register a PlaybackFinished handler and unregister it after."""
        captured_callback = None

        def capture_register(event_type, callback):
            nonlocal captured_callback
            if event_type == "PlaybackFinished":
                captured_callback = callback

        ari.register_event_handler.side_effect = capture_register

        async def simulate_playback_finished():
            await asyncio.sleep(0.05)
            assert captured_callback is not None
            await captured_callback({
                "type": "PlaybackFinished",
                "playback": {"id": "playback-1"},
            })

        ctx = WhisperContext(caller_number="+15551234567")
        task = asyncio.create_task(simulate_playback_finished())
        await manager.play_whisper("ch-agent-1", ctx)
        await task

        ari.register_event_handler.assert_called_once()
        assert ari.register_event_handler.call_args[0][0] == "PlaybackFinished"

        ari.unregister_event_handler.assert_called_once()
        assert ari.unregister_event_handler.call_args[0][0] == "PlaybackFinished"

    @pytest.mark.asyncio
    async def test_play_whisper_returns_false_when_play_media_fails(
        self, manager, ari
    ):
        """play_whisper should return False if ARI play_media returns None."""
        ari.play_media.return_value = None

        ctx = WhisperContext(caller_number="+15551234567")
        result = await manager.play_whisper("ch-agent-1", ctx)

        assert result is False

    @pytest.mark.asyncio
    async def test_play_whisper_ignores_other_playback_ids(self, manager, ari):
        """PlaybackFinished for a different playback_id should not resolve the future."""
        captured_callback = None

        def capture_register(event_type, callback):
            nonlocal captured_callback
            if event_type == "PlaybackFinished":
                captured_callback = callback

        ari.register_event_handler.side_effect = capture_register

        async def simulate_events():
            await asyncio.sleep(0.05)
            assert captured_callback is not None
            # Fire event with wrong playback ID — should be ignored
            await captured_callback({
                "type": "PlaybackFinished",
                "playback": {"id": "wrong-playback-id"},
            })
            await asyncio.sleep(0.05)
            # Fire event with correct playback ID
            await captured_callback({
                "type": "PlaybackFinished",
                "playback": {"id": "playback-1"},
            })

        ctx = WhisperContext(caller_number="+15551234567")
        task = asyncio.create_task(simulate_events())
        result = await manager.play_whisper("ch-agent-1", ctx)
        await task

        assert result is True


# ---------------------------------------------------------------------------
# Fallback to pre-recorded template when TTS unavailable
# ---------------------------------------------------------------------------

class TestFallbackToPreRecorded:
    """Test fallback to pre-recorded template when TTS unavailable.

    **Validates: Requirements 23.5, 23.6**
    """

    @pytest.mark.asyncio
    async def test_no_tts_uses_sound_fallback_uri(self, manager, ari):
        """When tts_builder is None, play_media should use 'sound:whisper-{template_id}'."""
        captured_callback = None

        def capture_register(event_type, callback):
            nonlocal captured_callback
            if event_type == "PlaybackFinished":
                captured_callback = callback

        ari.register_event_handler.side_effect = capture_register

        async def simulate_playback_finished():
            await asyncio.sleep(0.05)
            assert captured_callback is not None
            await captured_callback({
                "type": "PlaybackFinished",
                "playback": {"id": "playback-1"},
            })

        ctx = WhisperContext(caller_number="+15551234567")
        task = asyncio.create_task(simulate_playback_finished())
        result = await manager.play_whisper("ch-agent-1", ctx, template_id="campaign_bridge")
        await task

        assert result is True
        ari.play_media.assert_awaited_once_with("ch-agent-1", "sound:whisper-campaign_bridge")

    @pytest.mark.asyncio
    async def test_no_tts_default_template_fallback_uri(self, manager, ari):
        """When no template_id is given and TTS is None, should use 'sound:whisper-default'."""
        captured_callback = None

        def capture_register(event_type, callback):
            nonlocal captured_callback
            if event_type == "PlaybackFinished":
                captured_callback = callback

        ari.register_event_handler.side_effect = capture_register

        async def simulate_playback_finished():
            await asyncio.sleep(0.05)
            assert captured_callback is not None
            await captured_callback({
                "type": "PlaybackFinished",
                "playback": {"id": "playback-1"},
            })

        ctx = WhisperContext(caller_number="+15551234567")
        task = asyncio.create_task(simulate_playback_finished())
        result = await manager.play_whisper("ch-agent-1", ctx)
        await task

        assert result is True
        ari.play_media.assert_awaited_once_with("ch-agent-1", "sound:whisper-default")

    @pytest.mark.asyncio
    async def test_tts_generate_fails_falls_back_to_prerecorded(
        self, manager_with_tts, ari, tts_builder
    ):
        """When TTS generate_audio returns None, should fall back to pre-recorded."""
        tts_builder.generate_audio.return_value = None

        captured_callback = None

        def capture_register(event_type, callback):
            nonlocal captured_callback
            if event_type == "PlaybackFinished":
                captured_callback = callback

        ari.register_event_handler.side_effect = capture_register

        async def simulate_playback_finished():
            await asyncio.sleep(0.05)
            assert captured_callback is not None
            await captured_callback({
                "type": "PlaybackFinished",
                "playback": {"id": "playback-1"},
            })

        ctx = WhisperContext(caller_number="+15551234567")
        task = asyncio.create_task(simulate_playback_finished())
        result = await manager_with_tts.play_whisper("ch-agent-1", ctx, template_id="warm_transfer")
        await task

        assert result is True
        ari.play_media.assert_awaited_once_with("ch-agent-1", "sound:whisper-warm_transfer")

    @pytest.mark.asyncio
    async def test_tts_deploy_fails_falls_back_to_prerecorded(
        self, manager_with_tts, ari, tts_builder
    ):
        """When TTS deploy_audio returns None, should fall back to pre-recorded."""
        tts_builder.deploy_audio.return_value = None

        captured_callback = None

        def capture_register(event_type, callback):
            nonlocal captured_callback
            if event_type == "PlaybackFinished":
                captured_callback = callback

        ari.register_event_handler.side_effect = capture_register

        async def simulate_playback_finished():
            await asyncio.sleep(0.05)
            assert captured_callback is not None
            await captured_callback({
                "type": "PlaybackFinished",
                "playback": {"id": "playback-1"},
            })

        ctx = WhisperContext(caller_number="+15551234567")
        task = asyncio.create_task(simulate_playback_finished())
        result = await manager_with_tts.play_whisper("ch-agent-1", ctx)
        await task

        assert result is True
        ari.play_media.assert_awaited_once_with("ch-agent-1", "sound:whisper-default")

    @pytest.mark.asyncio
    async def test_tts_available_uses_tts_uri(self, manager_with_tts, ari, tts_builder):
        """When TTS is available and succeeds, should use the TTS-generated URI."""
        captured_callback = None

        def capture_register(event_type, callback):
            nonlocal captured_callback
            if event_type == "PlaybackFinished":
                captured_callback = callback

        ari.register_event_handler.side_effect = capture_register

        async def simulate_playback_finished():
            await asyncio.sleep(0.05)
            assert captured_callback is not None
            await captured_callback({
                "type": "PlaybackFinished",
                "playback": {"id": "playback-1"},
            })

        ctx = WhisperContext(caller_number="+15551234567")
        task = asyncio.create_task(simulate_playback_finished())
        result = await manager_with_tts.play_whisper("ch-agent-1", ctx)
        await task

        assert result is True
        ari.play_media.assert_awaited_once_with("ch-agent-1", "sound:custom/whisper_audio_123")
