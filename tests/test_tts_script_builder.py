"""Consolidated unit tests for TTSScriptBuilder — Task 4.5.

Verifies the four required test cases for the TTSScriptBuilder:
1. Template rendering with placeholder substitution (Req 13.1)
2. Builtin templates count >= 5 (Req 13.1)
3. Audio file deletion with usage_count > 0 warns without force (Req 21.3, 21.4)
4. generate_audio returns valid metadata (Req 11.1)

Requirements: 11.1, 13.1, 21.3, 21.4
"""

import os
import uuid
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select

from bot.database import init_db, get_session, dispose
from bot.models import TTSAudioFile
from bot.tts.script_builder import (
    BUILTIN_TEMPLATES,
    TTSBackend,
    TTSConfig,
    TTSScriptBuilder,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture(autouse=True)
async def _setup_db():
    """Initialise an in-memory SQLite database before each test."""
    await init_db("sqlite+aiosqlite:///:memory:")
    yield
    await dispose()


@pytest.fixture
def tmp_dirs(tmp_path):
    """Create temporary store and sounds directories."""
    store = tmp_path / "tts_store"
    sounds = tmp_path / "asterisk_sounds"
    store.mkdir()
    sounds.mkdir()
    return str(store), str(sounds)


@pytest.fixture
def builder(tmp_dirs):
    """Create a TTSScriptBuilder with temporary directories."""
    store_path, sounds_path = tmp_dirs
    return TTSScriptBuilder(
        store_path=store_path,
        asterisk_sounds_path=sounds_path,
        default_backend=TTSBackend.PIPER,
    )


@pytest.fixture
def piper_config():
    """Return a TTSConfig for the piper backend."""
    return TTSConfig(
        backend=TTSBackend.PIPER,
        voice="en_US-lessac-medium",
        language="en-US",
        sample_rate=8000,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _create_audio_record(
    builder,
    audio_id="test-audio-001",
    text_content="Hello world",
    usage_count=0,
):
    """Helper to create a TTSAudioFile record and a fake WAV file on disk."""
    filename = f"tts_{audio_id}.wav"
    file_path = os.path.join(builder.store_path, filename)

    with open(file_path, "wb") as f:
        f.write(b"RIFF" + b"\x00" * 100)

    async with get_session() as session:
        record = TTSAudioFile(
            audio_id=audio_id,
            text_content=text_content,
            voice="en_US-lessac-medium",
            language="en-US",
            backend="piper",
            file_path=file_path,
            file_size_bytes=104,
            usage_count=usage_count,
            deployment_status="generated",
        )
        session.add(record)
        await session.commit()

    return file_path


def _fake_piper_subprocess():
    """Return a side_effect function that simulates piper-tts creating a WAV."""
    async def fake_subprocess(*args, **kwargs):
        mock_proc = MagicMock()
        for i, arg in enumerate(args):
            if arg == "--output_file" and i + 1 < len(args):
                with open(args[i + 1], "wb") as f:
                    f.write(b"RIFF" + b"\x00" * 50)
                break

        async def communicate(input=None):
            return b"", b""

        mock_proc.communicate = communicate
        mock_proc.returncode = 0
        return mock_proc

    return fake_subprocess


# ---------------------------------------------------------------------------
# 1. Template rendering with placeholder substitution (Req 13.1)
# ---------------------------------------------------------------------------

class TestTemplateRendering:
    """Validates: Requirements 13.1"""

    @pytest.mark.asyncio
    async def test_render_template_substitutes_placeholders(self, builder):
        """render_template should replace [placeholder] tokens with values."""
        rendered = await builder.render_template(
            "builtin-greeting-transfer",
            {"company_name": "Acme Corp", "agent_name": "Alice"},
        )
        assert "Acme Corp" in rendered
        assert "Alice" in rendered
        assert "[company_name]" not in rendered
        assert "[agent_name]" not in rendered

    @pytest.mark.asyncio
    async def test_render_template_partial_substitution(self, builder):
        """render_template should leave unmatched placeholders intact."""
        rendered = await builder.render_template(
            "builtin-callback-request",
            {"company_name": "TestCo"},
        )
        assert "TestCo" in rendered
        assert "[callback_number]" in rendered


# ---------------------------------------------------------------------------
# 2. Builtin templates count >= 5 (Req 13.1)
# ---------------------------------------------------------------------------

class TestBuiltinTemplatesCount:
    """Validates: Requirements 13.1"""

    def test_builtin_templates_count_at_least_five(self):
        """BUILTIN_TEMPLATES should contain at least 5 templates."""
        assert len(BUILTIN_TEMPLATES) >= 5

    def test_builtin_templates_have_required_categories(self):
        """Builtin templates should cover greeting, voicemail, announcement, callback, survey."""
        categories = {t.category for t in BUILTIN_TEMPLATES}
        for expected in ("greeting", "voicemail", "announcement", "callback", "survey"):
            assert expected in categories, f"Missing builtin template category: {expected}"

    def test_builder_class_attribute_matches_module_level(self, builder):
        """TTSScriptBuilder.BUILTIN_TEMPLATES should match the module-level list."""
        assert len(builder.BUILTIN_TEMPLATES) >= 5
        assert builder.BUILTIN_TEMPLATES is BUILTIN_TEMPLATES


# ---------------------------------------------------------------------------
# 3. Audio file deletion with usage_count > 0 warns without force (Req 21.3, 21.4)
# ---------------------------------------------------------------------------

class TestDeleteAudioWarnsOnUsage:
    """Validates: Requirements 21.3, 21.4"""

    @pytest.mark.asyncio
    async def test_delete_warns_when_usage_count_positive(self, builder):
        """delete_audio should warn and refuse when usage_count > 0 and force=False."""
        file_path = await _create_audio_record(builder, usage_count=3)

        result = await builder.delete_audio("test-audio-001", force=False)

        assert result["success"] is False
        assert "3" in result["message"]
        assert len(result["affected_configs"]) > 0
        # File must still exist on disk
        assert os.path.exists(file_path)

        # DB record must still exist
        async with get_session() as session:
            db_result = await session.execute(
                select(TTSAudioFile).where(
                    TTSAudioFile.audio_id == "test-audio-001"
                )
            )
            assert db_result.scalar_one_or_none() is not None

    @pytest.mark.asyncio
    async def test_delete_succeeds_with_force_despite_usage(self, builder):
        """delete_audio with force=True should delete even when usage_count > 0."""
        file_path = await _create_audio_record(builder, usage_count=5)

        result = await builder.delete_audio("test-audio-001", force=True)

        assert result["success"] is True
        assert not os.path.exists(file_path)


# ---------------------------------------------------------------------------
# 4. generate_audio returns valid metadata (Req 11.1)
# ---------------------------------------------------------------------------

class TestGenerateAudioMetadata:
    """Validates: Requirements 11.1"""

    @pytest.mark.asyncio
    async def test_generate_audio_returns_valid_metadata(self, builder, piper_config):
        """generate_audio should return a TTSAudioFile with all expected fields."""
        with patch(
            "asyncio.create_subprocess_exec",
            side_effect=_fake_piper_subprocess(),
        ):
            result = await builder.generate_audio("Hello world", piper_config)

        assert result is not None
        assert isinstance(result.audio_id, str)
        # audio_id should be a valid UUID4
        parsed = uuid.UUID(result.audio_id, version=4)
        assert str(parsed) == result.audio_id

        assert result.text_content == "Hello world"
        assert result.voice == "en_US-lessac-medium"
        assert result.language == "en-US"
        assert result.backend == "piper"
        assert result.deployment_status == "generated"
        assert result.file_size_bytes is not None
        assert result.file_size_bytes > 0
        assert os.path.exists(result.file_path)
        assert result.file_path.startswith(builder.store_path)

    @pytest.mark.asyncio
    async def test_generate_audio_persists_to_database(self, builder, piper_config):
        """generate_audio should persist the metadata record in the database."""
        with patch(
            "asyncio.create_subprocess_exec",
            side_effect=_fake_piper_subprocess(),
        ):
            result = await builder.generate_audio("DB check", piper_config)

        assert result is not None

        async with get_session() as session:
            db_result = await session.execute(
                select(TTSAudioFile).where(TTSAudioFile.audio_id == result.audio_id)
            )
            record = db_result.scalar_one_or_none()
            assert record is not None
            assert record.text_content == "DB check"
            assert record.backend == "piper"
