"""Unit tests for TTSScriptBuilder.generate_audio and backend helpers.

Tests cover:
- generate_audio dispatches to the correct backend
- generate_audio persists TTSAudioFile to the database
- generate_audio returns None on backend failure
- _generate_piper runs piper-tts subprocess
- _generate_google and _generate_polly are stubs that return False
- Error handling and cleanup on failure

Requirements: 11.1, 11.2, 11.3, 11.4
"""

import asyncio
import os
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select

from bot.database import Base, init_db, get_session, dispose
from bot.models import TTSAudioFile
from bot.tts.script_builder import (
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


@pytest.fixture
def google_config():
    """Return a TTSConfig for the Google backend."""
    return TTSConfig(
        backend=TTSBackend.GOOGLE,
        voice="en-US-Standard-A",
        language="en-US",
        sample_rate=8000,
    )


@pytest.fixture
def polly_config():
    """Return a TTSConfig for the Polly backend."""
    return TTSConfig(
        backend=TTSBackend.POLLY,
        voice="Joanna",
        language="en-US",
        sample_rate=8000,
    )


# ---------------------------------------------------------------------------
# generate_audio — piper backend (mocked subprocess)
# ---------------------------------------------------------------------------

class TestGenerateAudioPiper:
    """Tests for generate_audio with the piper backend."""

    @pytest.mark.asyncio
    async def test_generate_audio_piper_success(self, builder, piper_config):
        """generate_audio should persist a TTSAudioFile and return it on success."""

        async def fake_subprocess(*args, **kwargs):
            """Simulate piper-tts creating a WAV file."""
            mock_proc = MagicMock()
            # Find the output_file path from the command args
            cmd_args = args
            output_idx = None
            for i, arg in enumerate(cmd_args):
                if arg == "--output_file" and i + 1 < len(cmd_args):
                    output_idx = i + 1
                    break
            if output_idx is not None:
                output_path = cmd_args[output_idx]
                # Create a fake WAV file
                with open(output_path, "wb") as f:
                    f.write(b"RIFF" + b"\x00" * 100)

            async def communicate(input=None):
                return b"", b""

            mock_proc.communicate = communicate
            mock_proc.returncode = 0
            return mock_proc

        with patch("asyncio.create_subprocess_exec", side_effect=fake_subprocess):
            result = await builder.generate_audio("Hello world", piper_config)

        assert result is not None
        assert isinstance(result.audio_id, str)
        assert result.text_content == "Hello world"
        assert result.voice == "en_US-lessac-medium"
        assert result.language == "en-US"
        assert result.backend == "piper"
        assert result.deployment_status == "generated"
        assert result.file_size_bytes is not None
        assert result.file_size_bytes > 0
        assert os.path.exists(result.file_path)

    @pytest.mark.asyncio
    async def test_generate_audio_piper_persists_to_db(self, builder, piper_config):
        """generate_audio should persist the record in the database."""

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

        with patch("asyncio.create_subprocess_exec", side_effect=fake_subprocess):
            result = await builder.generate_audio("Test text", piper_config)

        assert result is not None

        # Verify the record exists in the database
        async with get_session() as session:
            db_result = await session.execute(
                select(TTSAudioFile).where(TTSAudioFile.audio_id == result.audio_id)
            )
            record = db_result.scalar_one_or_none()
            assert record is not None
            assert record.text_content == "Test text"
            assert record.backend == "piper"

    @pytest.mark.asyncio
    async def test_generate_audio_piper_failure_returns_none(self, builder, piper_config):
        """generate_audio should return None when piper-tts fails."""

        async def fake_subprocess(*args, **kwargs):
            mock_proc = MagicMock()

            async def communicate(input=None):
                return b"", b"Error: model not found"

            mock_proc.communicate = communicate
            mock_proc.returncode = 1
            return mock_proc

        with patch("asyncio.create_subprocess_exec", side_effect=fake_subprocess):
            result = await builder.generate_audio("Hello", piper_config)

        assert result is None

    @pytest.mark.asyncio
    async def test_generate_audio_piper_not_found_returns_none(self, builder, piper_config):
        """generate_audio should return None when piper binary is not found."""
        with patch(
            "asyncio.create_subprocess_exec",
            side_effect=FileNotFoundError("piper not found"),
        ):
            result = await builder.generate_audio("Hello", piper_config)

        assert result is None


# ---------------------------------------------------------------------------
# generate_audio — cloud backends (stubs)
# ---------------------------------------------------------------------------

class TestGenerateAudioCloudStubs:
    """Tests for generate_audio with cloud backend stubs."""

    @pytest.mark.asyncio
    async def test_generate_audio_google_stub_returns_none(self, builder, google_config):
        """Google Cloud TTS stub should return None (not implemented)."""
        result = await builder.generate_audio("Hello", google_config)
        assert result is None

    @pytest.mark.asyncio
    async def test_generate_audio_polly_stub_returns_none(self, builder, polly_config):
        """Amazon Polly stub should return None (not implemented)."""
        result = await builder.generate_audio("Hello", polly_config)
        assert result is None


# ---------------------------------------------------------------------------
# Private backend helpers
# ---------------------------------------------------------------------------

class TestGeneratePiper:
    """Tests for _generate_piper helper."""

    @pytest.mark.asyncio
    async def test_piper_creates_output_file(self, builder, piper_config, tmp_path):
        """_generate_piper should create the output WAV file."""
        output_path = str(tmp_path / "test_output.wav")

        async def fake_subprocess(*args, **kwargs):
            mock_proc = MagicMock()
            # Create the output file
            with open(output_path, "wb") as f:
                f.write(b"RIFF" + b"\x00" * 44)

            async def communicate(input=None):
                return b"", b""

            mock_proc.communicate = communicate
            mock_proc.returncode = 0
            return mock_proc

        with patch("asyncio.create_subprocess_exec", side_effect=fake_subprocess):
            result = await builder._generate_piper("Test", piper_config, output_path)

        assert result is True
        assert os.path.exists(output_path)

    @pytest.mark.asyncio
    async def test_piper_returns_false_on_nonzero_exit(self, builder, piper_config, tmp_path):
        """_generate_piper should return False when subprocess exits non-zero."""
        output_path = str(tmp_path / "test_output.wav")

        async def fake_subprocess(*args, **kwargs):
            mock_proc = MagicMock()

            async def communicate(input=None):
                return b"", b"error"

            mock_proc.communicate = communicate
            mock_proc.returncode = 1
            return mock_proc

        with patch("asyncio.create_subprocess_exec", side_effect=fake_subprocess):
            result = await builder._generate_piper("Test", piper_config, output_path)

        assert result is False


class TestGenerateGoogle:
    """Tests for _generate_google stub."""

    @pytest.mark.asyncio
    async def test_google_stub_returns_false(self, builder, google_config, tmp_path):
        """_generate_google stub should return False."""
        output_path = str(tmp_path / "test_output.wav")
        result = await builder._generate_google("Test", google_config, output_path)
        assert result is False


class TestGeneratePolly:
    """Tests for _generate_polly stub."""

    @pytest.mark.asyncio
    async def test_polly_stub_returns_false(self, builder, polly_config, tmp_path):
        """_generate_polly stub should return False."""
        output_path = str(tmp_path / "test_output.wav")
        result = await builder._generate_polly("Test", polly_config, output_path)
        assert result is False


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------

class TestGenerateAudioErrorHandling:
    """Tests for error handling in generate_audio."""

    @pytest.mark.asyncio
    async def test_exception_during_generation_returns_none(self, builder, piper_config):
        """generate_audio should return None and clean up on unexpected exception."""
        with patch(
            "asyncio.create_subprocess_exec",
            side_effect=RuntimeError("unexpected error"),
        ):
            result = await builder.generate_audio("Hello", piper_config)

        assert result is None

    @pytest.mark.asyncio
    async def test_no_db_record_on_failure(self, builder, piper_config):
        """No TTSAudioFile record should be persisted when generation fails."""
        with patch(
            "asyncio.create_subprocess_exec",
            side_effect=FileNotFoundError("piper not found"),
        ):
            result = await builder.generate_audio("Hello", piper_config)

        assert result is None

        # Verify no records in the database
        async with get_session() as session:
            db_result = await session.execute(select(TTSAudioFile))
            records = db_result.scalars().all()
            assert len(records) == 0

    @pytest.mark.asyncio
    async def test_file_path_in_store_directory(self, builder, piper_config):
        """Generated file should be stored in the configured store_path."""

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

        with patch("asyncio.create_subprocess_exec", side_effect=fake_subprocess):
            result = await builder.generate_audio("Hello", piper_config)

        assert result is not None
        assert result.file_path.startswith(builder.store_path)

    @pytest.mark.asyncio
    async def test_audio_id_is_valid_uuid(self, builder, piper_config):
        """The audio_id should be a valid UUID4 string."""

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

        with patch("asyncio.create_subprocess_exec", side_effect=fake_subprocess):
            result = await builder.generate_audio("Hello", piper_config)

        assert result is not None
        # Should not raise
        parsed = uuid.UUID(result.audio_id, version=4)
        assert str(parsed) == result.audio_id
