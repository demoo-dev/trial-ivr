"""Unit tests for TTSScriptBuilder preview, deploy, and delete methods.

Tests cover:
- preview_audio returns raw bytes for existing audio files
- preview_audio returns None for missing audio_id or missing file
- deploy_audio copies file to Asterisk sounds dir and sets ari_media_uri
- deploy_audio updates deployment_status to "deployed"
- deploy_audio returns None for missing audio_id
- delete_audio removes file and DB record when usage_count == 0
- delete_audio warns when usage_count > 0 and force=False
- delete_audio deletes when usage_count > 0 and force=True
- delete_audio returns failure for missing audio_id

Requirements: 14.1, 14.2, 14.3, 14.4, 14.5, 21.1, 21.2, 21.3, 21.4
"""

import os

import pytest
import pytest_asyncio
from sqlalchemy import select

from bot.database import Base, init_db, get_session, dispose
from bot.models import TTSAudioFile
from bot.tts.script_builder import (
    TTSBackend,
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


async def _create_audio_record(
    builder,
    audio_id="test-audio-001",
    text_content="Hello world",
    usage_count=0,
    deployment_status="generated",
    ari_media_uri=None,
):
    """Helper to create a TTSAudioFile record and a fake WAV file on disk."""
    filename = f"tts_{audio_id}.wav"
    file_path = os.path.join(builder.store_path, filename)

    # Write a fake WAV file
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
            deployment_status=deployment_status,
            ari_media_uri=ari_media_uri,
        )
        session.add(record)
        await session.commit()

    return file_path


# ---------------------------------------------------------------------------
# preview_audio
# ---------------------------------------------------------------------------

class TestPreviewAudio:
    """Tests for preview_audio method."""

    @pytest.mark.asyncio
    async def test_preview_returns_bytes(self, builder):
        """preview_audio should return raw bytes for an existing audio file."""
        file_path = await _create_audio_record(builder)

        result = await builder.preview_audio("test-audio-001")

        assert result is not None
        assert isinstance(result, bytes)
        assert len(result) == 104  # RIFF + 100 null bytes

    @pytest.mark.asyncio
    async def test_preview_returns_none_for_missing_id(self, builder):
        """preview_audio should return None when audio_id doesn't exist."""
        result = await builder.preview_audio("nonexistent-id")
        assert result is None

    @pytest.mark.asyncio
    async def test_preview_returns_none_for_missing_file(self, builder):
        """preview_audio should return None when the file is missing from disk."""
        await _create_audio_record(builder, audio_id="missing-file")

        # Remove the file from disk
        file_path = os.path.join(builder.store_path, "tts_missing-file.wav")
        os.remove(file_path)

        result = await builder.preview_audio("missing-file")
        assert result is None


# ---------------------------------------------------------------------------
# deploy_audio
# ---------------------------------------------------------------------------

class TestDeployAudio:
    """Tests for deploy_audio method."""

    @pytest.mark.asyncio
    async def test_deploy_copies_file_to_sounds_dir(self, builder):
        """deploy_audio should copy the file to the Asterisk sounds directory."""
        await _create_audio_record(builder)

        uri = await builder.deploy_audio("test-audio-001")

        assert uri is not None
        # Verify file exists in sounds directory
        deployed_file = os.path.join(
            builder.asterisk_sounds_path, "tts_test-audio-001.wav"
        )
        assert os.path.exists(deployed_file)

    @pytest.mark.asyncio
    async def test_deploy_returns_ari_media_uri(self, builder):
        """deploy_audio should return the correct ARI media URI."""
        await _create_audio_record(builder)

        uri = await builder.deploy_audio("test-audio-001")

        assert uri == "sound:custom/tts_test-audio-001"

    @pytest.mark.asyncio
    async def test_deploy_updates_db_record(self, builder):
        """deploy_audio should update deployment_status and ari_media_uri in DB."""
        await _create_audio_record(builder)

        await builder.deploy_audio("test-audio-001")

        async with get_session() as session:
            result = await session.execute(
                select(TTSAudioFile).where(
                    TTSAudioFile.audio_id == "test-audio-001"
                )
            )
            record = result.scalar_one()
            assert record.deployment_status == "deployed"
            assert record.ari_media_uri == "sound:custom/tts_test-audio-001"

    @pytest.mark.asyncio
    async def test_deploy_returns_none_for_missing_id(self, builder):
        """deploy_audio should return None when audio_id doesn't exist."""
        result = await builder.deploy_audio("nonexistent-id")
        assert result is None

    @pytest.mark.asyncio
    async def test_deploy_returns_none_for_missing_file(self, builder):
        """deploy_audio should return None when the source file is missing."""
        await _create_audio_record(builder, audio_id="missing-file")

        # Remove the file from disk
        file_path = os.path.join(builder.store_path, "tts_missing-file.wav")
        os.remove(file_path)

        result = await builder.deploy_audio("missing-file")
        assert result is None


# ---------------------------------------------------------------------------
# delete_audio
# ---------------------------------------------------------------------------

class TestDeleteAudio:
    """Tests for delete_audio method."""

    @pytest.mark.asyncio
    async def test_delete_removes_file_and_db_record(self, builder):
        """delete_audio should remove the file and DB record when usage_count == 0."""
        file_path = await _create_audio_record(builder, usage_count=0)

        result = await builder.delete_audio("test-audio-001")

        assert result["success"] is True
        assert not os.path.exists(file_path)

        # Verify DB record is gone
        async with get_session() as session:
            db_result = await session.execute(
                select(TTSAudioFile).where(
                    TTSAudioFile.audio_id == "test-audio-001"
                )
            )
            assert db_result.scalar_one_or_none() is None

    @pytest.mark.asyncio
    async def test_delete_warns_when_referenced(self, builder):
        """delete_audio should warn when usage_count > 0 and force=False."""
        file_path = await _create_audio_record(builder, usage_count=3)

        result = await builder.delete_audio("test-audio-001", force=False)

        assert result["success"] is False
        assert "3" in result["message"]
        assert len(result["affected_configs"]) > 0
        # File should still exist
        assert os.path.exists(file_path)

    @pytest.mark.asyncio
    async def test_delete_force_removes_referenced_file(self, builder):
        """delete_audio with force=True should delete even when usage_count > 0."""
        file_path = await _create_audio_record(builder, usage_count=5)

        result = await builder.delete_audio("test-audio-001", force=True)

        assert result["success"] is True
        assert not os.path.exists(file_path)

        # Verify DB record is gone
        async with get_session() as session:
            db_result = await session.execute(
                select(TTSAudioFile).where(
                    TTSAudioFile.audio_id == "test-audio-001"
                )
            )
            assert db_result.scalar_one_or_none() is None

    @pytest.mark.asyncio
    async def test_delete_returns_failure_for_missing_id(self, builder):
        """delete_audio should return failure for a nonexistent audio_id."""
        result = await builder.delete_audio("nonexistent-id")

        assert result["success"] is False
        assert "not found" in result["message"]
        assert result["affected_configs"] == []

    @pytest.mark.asyncio
    async def test_delete_also_removes_deployed_copy(self, builder):
        """delete_audio should remove the deployed copy from Asterisk sounds dir."""
        await _create_audio_record(
            builder,
            ari_media_uri="sound:custom/tts_test-audio-001",
        )

        # Deploy the file first
        await builder.deploy_audio("test-audio-001")
        deployed_path = os.path.join(
            builder.asterisk_sounds_path, "tts_test-audio-001.wav"
        )
        assert os.path.exists(deployed_path)

        # Now delete
        result = await builder.delete_audio("test-audio-001")

        assert result["success"] is True
        assert not os.path.exists(deployed_path)
