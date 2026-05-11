"""Unit tests for bot.telephony.recording_manager module.

Covers:
- start_recording: ARI call, disk threshold blocking, recording_id generation
- stop_recording: ARI stop, MP3 conversion, encryption, DB persistence
- get_recording: DB lookup and file decryption
- delete_recording: file removal and DB cleanup
- purge_older_than: bulk deletion of old recordings
- check_disk_usage: threshold detection and alerting

Requirements: 15.1, 15.2, 15.3, 15.6, 15.7, 15.9, 17.4, 17.5
"""

import os
import asyncio
import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select

from bot.database import init_db, get_session, dispose
from bot.models import Recording
from bot.encryption import FileEncryption, init_encryption
import bot.encryption as encryption_module
from bot.telephony.recording_manager import RecordingManager


# ---------------------------------------------------------------------------
# Test keys
# ---------------------------------------------------------------------------
_FERNET_KEY = Fernet.generate_key().decode()
_FILE_KEY_HEX = os.urandom(32).hex()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture(autouse=True)
async def _setup_db():
    """Initialise in-memory DB and encryption before each test."""
    encryption_module._fernet = None
    encryption_module._file_key = None
    init_encryption(_FERNET_KEY, _FILE_KEY_HEX)
    await init_db("sqlite+aiosqlite:///:memory:")
    yield
    await dispose()
    encryption_module._fernet = None
    encryption_module._file_key = None


@pytest.fixture
def store_dir(tmp_path):
    """Provide a temporary directory for the recording store."""
    return str(tmp_path / "recordings")


@pytest.fixture
def mock_ari():
    """Provide a mock ARIManager."""
    ari = AsyncMock()
    ari.start_recording = AsyncMock(return_value={"name": "test_rec"})
    ari.stop_recording = AsyncMock(return_value=True)
    return ari


@pytest.fixture
def manager(mock_ari, store_dir):
    """Provide a RecordingManager with mocked ARI."""
    return RecordingManager(
        ari=mock_ari,
        store_path=store_dir,
        disk_threshold=0.9,
        super_admin_id=12345,
    )


# ---------------------------------------------------------------------------
# start_recording
# ---------------------------------------------------------------------------

class TestStartRecording:
    @pytest.mark.asyncio
    async def test_returns_recording_id(self, manager, mock_ari):
        """start_recording should return a UUID recording_id on success."""
        with patch.object(manager, "check_disk_usage", new_callable=AsyncMock, return_value=0.5):
            rec_id = await manager.start_recording("bridge-1", "call-1", 111)
        assert rec_id is not None
        assert len(rec_id) == 36  # UUID format
        mock_ari.start_recording.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_tracks_active_recording(self, manager):
        """The recording should be tracked in _active dict."""
        with patch.object(manager, "check_disk_usage", new_callable=AsyncMock, return_value=0.5):
            rec_id = await manager.start_recording("bridge-1", "call-1", 111)
        assert rec_id in manager._active

    @pytest.mark.asyncio
    async def test_returns_none_when_ari_fails(self, manager, mock_ari):
        """If ARI fails to start recording, return None."""
        mock_ari.start_recording.return_value = None
        with patch.object(manager, "check_disk_usage", new_callable=AsyncMock, return_value=0.5):
            rec_id = await manager.start_recording("bridge-1", "call-1", 111)
        assert rec_id is None

    @pytest.mark.asyncio
    async def test_blocks_when_disk_threshold_exceeded(self, manager):
        """Should return None when disk usage exceeds threshold."""
        with patch.object(manager, "check_disk_usage", new_callable=AsyncMock, return_value=0.95):
            rec_id = await manager.start_recording("bridge-1", "call-1", 111)
        assert rec_id is None
        assert manager._recording_blocked is True


# ---------------------------------------------------------------------------
# stop_recording
# ---------------------------------------------------------------------------

class TestStopRecording:
    @pytest.mark.asyncio
    async def test_returns_none_for_unknown_id(self, manager):
        """stop_recording with unknown id should return None."""
        result = await manager.stop_recording("nonexistent-id")
        assert result is None

    @pytest.mark.asyncio
    async def test_stops_ari_recording(self, manager, mock_ari):
        """Should call ARI stop_recording with the correct name."""
        with patch.object(manager, "check_disk_usage", new_callable=AsyncMock, return_value=0.5):
            rec_id = await manager.start_recording("bridge-1", "call-1", 111)
        rec_name = manager._active[rec_id]["rec_name"]

        # Create a fake WAV file in the Asterisk spool location
        with patch(
            "bot.telephony.recording_manager._ASTERISK_SPOOL",
            manager._store_path,
        ):
            # Create fake WAV
            os.makedirs(manager._store_path, exist_ok=True)
            wav_path = os.path.join(manager._store_path, f"{rec_name}.wav")
            with open(wav_path, "wb") as f:
                f.write(b"RIFF" + b"\x00" * 100)

            # Mock ffmpeg conversion to fail (so it uses WAV directly)
            with patch.object(
                manager, "_convert_to_mp3", new_callable=AsyncMock, return_value=False
            ):
                result = await manager.stop_recording(rec_id)

        mock_ari.stop_recording.assert_awaited_once_with(rec_name)
        assert result is not None
        assert result.recording_id == rec_id

    @pytest.mark.asyncio
    async def test_persists_metadata_to_db(self, manager, mock_ari):
        """Stopped recording should have metadata in the database."""
        with patch.object(manager, "check_disk_usage", new_callable=AsyncMock, return_value=0.5):
            rec_id = await manager.start_recording("bridge-1", "call-1", 222)
        rec_name = manager._active[rec_id]["rec_name"]

        with patch(
            "bot.telephony.recording_manager._ASTERISK_SPOOL",
            manager._store_path,
        ):
            os.makedirs(manager._store_path, exist_ok=True)
            wav_path = os.path.join(manager._store_path, f"{rec_name}.wav")
            with open(wav_path, "wb") as f:
                f.write(b"fake audio data " * 50)

            with patch.object(
                manager, "_convert_to_mp3", new_callable=AsyncMock, return_value=False
            ):
                result = await manager.stop_recording(rec_id)

        assert result is not None

        # Verify DB record
        async with get_session() as session:
            db_result = await session.execute(
                select(Recording).where(Recording.recording_id == rec_id)
            )
            rec = db_result.scalar_one_or_none()
            assert rec is not None
            assert rec.call_id == "call-1"
            assert rec.agent_telegram_id == 222
            assert rec.file_size_bytes > 0


# ---------------------------------------------------------------------------
# get_recording
# ---------------------------------------------------------------------------

class TestGetRecording:
    @pytest.mark.asyncio
    async def test_returns_none_for_unknown_id(self, manager):
        """get_recording with unknown id should return None."""
        result = await manager.get_recording("nonexistent-id")
        assert result is None

    @pytest.mark.asyncio
    async def test_decrypts_and_returns_bytes(self, manager, store_dir):
        """Should decrypt the file and return original content."""
        original_data = b"test audio content for decryption"

        # Create an encrypted file manually
        os.makedirs(store_dir, exist_ok=True)
        plain_path = os.path.join(store_dir, "temp_plain.wav")
        enc_path = os.path.join(store_dir, "test-rec-id.enc")

        with open(plain_path, "wb") as f:
            f.write(original_data)

        await FileEncryption.encrypt_file(plain_path, enc_path)
        os.remove(plain_path)

        # Insert a Recording record pointing to the encrypted file
        async with get_session() as session:
            rec = Recording(
                recording_id="test-rec-id",
                call_id="call-99",
                agent_telegram_id=333,
                file_path=enc_path,
                duration_seconds=10,
                file_size_bytes=os.path.getsize(enc_path),
            )
            session.add(rec)
            await session.commit()

        result = await manager.get_recording("test-rec-id")
        assert result == original_data


# ---------------------------------------------------------------------------
# delete_recording
# ---------------------------------------------------------------------------

class TestDeleteRecording:
    @pytest.mark.asyncio
    async def test_returns_false_for_unknown_id(self, manager):
        """delete_recording with unknown id should return False."""
        result = await manager.delete_recording("nonexistent-id")
        assert result is False

    @pytest.mark.asyncio
    async def test_removes_file_and_db_record(self, manager, store_dir):
        """Should remove both the file and the DB metadata."""
        os.makedirs(store_dir, exist_ok=True)
        enc_path = os.path.join(store_dir, "del-test.enc")
        with open(enc_path, "wb") as f:
            f.write(b"encrypted data")

        async with get_session() as session:
            rec = Recording(
                recording_id="del-test",
                call_id="call-del",
                agent_telegram_id=444,
                file_path=enc_path,
                duration_seconds=5,
                file_size_bytes=14,
            )
            session.add(rec)
            await session.commit()

        result = await manager.delete_recording("del-test")
        assert result is True
        assert not os.path.exists(enc_path)

        # Verify DB record is gone
        async with get_session() as session:
            db_result = await session.execute(
                select(Recording).where(Recording.recording_id == "del-test")
            )
            assert db_result.scalar_one_or_none() is None


# ---------------------------------------------------------------------------
# purge_older_than
# ---------------------------------------------------------------------------

class TestPurgeOlderThan:
    @pytest.mark.asyncio
    async def test_deletes_old_recordings(self, manager, store_dir):
        """Should delete recordings older than the specified days."""
        os.makedirs(store_dir, exist_ok=True)

        old_path = os.path.join(store_dir, "old.enc")
        new_path = os.path.join(store_dir, "new.enc")
        with open(old_path, "wb") as f:
            f.write(b"old data")
        with open(new_path, "wb") as f:
            f.write(b"new data")

        now = datetime.now(timezone.utc)
        old_time = now - timedelta(days=40)

        async with get_session() as session:
            old_rec = Recording(
                recording_id="old-rec",
                call_id="call-old",
                agent_telegram_id=555,
                file_path=old_path,
                duration_seconds=60,
                file_size_bytes=8,
            )
            # Manually set created_at to an old date
            old_rec.created_at = old_time
            session.add(old_rec)

            new_rec = Recording(
                recording_id="new-rec",
                call_id="call-new",
                agent_telegram_id=555,
                file_path=new_path,
                duration_seconds=30,
                file_size_bytes=8,
            )
            session.add(new_rec)
            await session.commit()

        count = await manager.purge_older_than(30)
        assert count == 1
        assert not os.path.exists(old_path)
        assert os.path.exists(new_path)

        # Verify only new recording remains in DB
        async with get_session() as session:
            result = await session.execute(select(Recording))
            remaining = result.scalars().all()
            assert len(remaining) == 1
            assert remaining[0].recording_id == "new-rec"

    @pytest.mark.asyncio
    async def test_returns_zero_when_nothing_to_purge(self, manager):
        """Should return 0 when no recordings are older than threshold."""
        count = await manager.purge_older_than(30)
        assert count == 0


# ---------------------------------------------------------------------------
# check_disk_usage
# ---------------------------------------------------------------------------

class TestCheckDiskUsage:
    @pytest.mark.asyncio
    async def test_returns_usage_fraction(self, manager):
        """Should return a float between 0 and 1."""
        usage = await manager.check_disk_usage()
        assert 0.0 <= usage <= 1.0

    @pytest.mark.asyncio
    async def test_blocks_recording_when_above_threshold(self, manager):
        """Should set _recording_blocked when usage exceeds threshold."""
        manager._disk_threshold = 0.01  # Very low threshold
        usage = await manager.check_disk_usage()
        if usage >= 0.01:
            assert manager._recording_blocked is True

    @pytest.mark.asyncio
    async def test_alerts_super_admin_when_above_threshold(self, manager):
        """Should attempt to alert Super_Admin when threshold exceeded."""
        mock_bot = AsyncMock()
        manager.set_bot(mock_bot)
        manager._disk_threshold = 0.01  # Very low threshold

        usage = await manager.check_disk_usage()
        if usage >= 0.01:
            mock_bot.send_message.assert_awaited()

    @pytest.mark.asyncio
    async def test_resets_block_when_below_threshold(self, manager):
        """Should reset _recording_blocked when usage drops below threshold."""
        manager._recording_blocked = True
        manager._disk_threshold = 0.999  # Very high threshold
        await manager.check_disk_usage()
        # If actual disk usage is below 99.9%, block should be reset
        # (This is environment-dependent but should work in CI)
        assert manager._recording_blocked is False
