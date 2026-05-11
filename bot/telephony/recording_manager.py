"""
Call recording lifecycle manager for Trial Call Center Bot.

Handles starting/stopping ARI bridge recordings, post-processing to MP3
via ffmpeg, encrypting files with AES-256-GCM, persisting metadata to the
database, and managing disk usage thresholds.

Requirements: 15.1, 15.2, 15.3, 15.6, 15.7, 15.9, 17.4, 17.5
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

from sqlalchemy import select, delete as sa_delete

from ..database import get_session
from ..encryption import FileEncryption
from ..models import Recording
from ..utils.ari_manager import ARIManager

logger = logging.getLogger(__name__)

# Default Asterisk recording spool where ARI writes raw files
_ASTERISK_SPOOL = "/var/spool/asterisk/recording"


class RecordingManager:
    """Manages the full lifecycle of call recordings.

    Parameters
    ----------
    ari : ARIManager
        ARI client used to start/stop bridge recordings.
    store_path : str
        Directory where encrypted recording files are stored.
    disk_threshold : float
        Fraction (0.0–1.0) of disk usage above which new recordings are
        blocked and the Super_Admin is alerted.  Default ``0.9`` (90 %).
    super_admin_id : Optional[int]
        Telegram user ID of the Super_Admin for disk-usage alerts.
        If ``None``, alerts are logged but not sent via Telegram.
    """

    def __init__(
        self,
        ari: ARIManager,
        store_path: str,
        disk_threshold: float = 0.9,
        super_admin_id: Optional[int] = None,
    ) -> None:
        self._ari = ari
        self._store_path = store_path
        self._disk_threshold = disk_threshold
        self._super_admin_id = super_admin_id

        # In-flight recordings: recording_id -> metadata dict
        self._active: Dict[str, Dict] = {}

        # Flag: set to True when disk threshold is exceeded
        self._recording_blocked = False

        # Telegram bot reference — set externally after construction
        self._bot = None

        # Ensure store directory exists
        os.makedirs(self._store_path, exist_ok=True)

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    def set_bot(self, bot) -> None:
        """Inject the Telegram Bot instance for sending alerts."""
        self._bot = bot

    # ------------------------------------------------------------------
    # start_recording
    # ------------------------------------------------------------------

    async def start_recording(
        self,
        bridge_id: str,
        call_id: str,
        agent_telegram_id: int,
    ) -> Optional[str]:
        """Start recording a bridge via ARI.

        Parameters
        ----------
        bridge_id : str
            The ARI bridge to record.
        call_id : str
            Unique call identifier (used in the filename and DB record).
        agent_telegram_id : int
            Telegram ID of the agent owning this recording.

        Returns
        -------
        str or None
            A unique ``recording_id`` on success, ``None`` if recording
            could not be started (e.g. disk threshold exceeded).
        """
        # Check disk threshold before starting
        usage = await self.check_disk_usage()
        if usage >= self._disk_threshold:
            self._recording_blocked = True
            logger.warning(
                "Disk usage %.1f%% exceeds threshold %.1f%% — "
                "refusing to start new recording.",
                usage * 100,
                self._disk_threshold * 100,
            )
            await self._alert_super_admin(
                f"⚠️ Disk usage is at {usage * 100:.1f}% "
                f"(threshold {self._disk_threshold * 100:.0f}%). "
                "New recordings have been stopped."
            )
            return None

        recording_id = str(uuid.uuid4())
        # ARI recording name — must be unique; Asterisk writes to spool
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        rec_name = f"{call_id}_{agent_telegram_id}_{ts}_{recording_id[:8]}"

        result = await self._ari.start_recording(
            bridge_id=bridge_id,
            name=rec_name,
            format="wav",
        )
        if result is None:
            logger.error(
                "ARI failed to start recording on bridge %s", bridge_id
            )
            return None

        self._active[recording_id] = {
            "rec_name": rec_name,
            "bridge_id": bridge_id,
            "call_id": call_id,
            "agent_telegram_id": agent_telegram_id,
            "started_at": datetime.now(timezone.utc),
        }

        logger.info(
            "Started recording %s (ARI name=%s) on bridge %s",
            recording_id,
            rec_name,
            bridge_id,
        )
        return recording_id

    # ------------------------------------------------------------------
    # stop_recording
    # ------------------------------------------------------------------

    async def stop_recording(self, recording_id: str) -> Optional[Recording]:
        """Stop a live recording, post-process to MP3, encrypt, and persist.

        Parameters
        ----------
        recording_id : str
            The recording identifier returned by :meth:`start_recording`.

        Returns
        -------
        Recording or None
            The persisted ``Recording`` ORM object, or ``None`` on failure.
        """
        meta = self._active.pop(recording_id, None)
        if meta is None:
            logger.warning("stop_recording called for unknown id %s", recording_id)
            return None

        rec_name: str = meta["rec_name"]

        # 1. Tell ARI to stop the live recording
        stopped = await self._ari.stop_recording(rec_name)
        if not stopped:
            logger.error("ARI failed to stop recording '%s'", rec_name)
            # Continue anyway — the file may still have been written

        # 2. Locate the raw WAV file in Asterisk spool
        raw_path = os.path.join(_ASTERISK_SPOOL, f"{rec_name}.wav")

        # 3. Post-process to MP3 via ffmpeg
        mp3_path = os.path.join(_ASTERISK_SPOOL, f"{rec_name}.mp3")
        converted = await self._convert_to_mp3(raw_path, mp3_path)
        source_path = mp3_path if converted else raw_path

        # 4. Encrypt the file with AES-256-GCM
        encrypted_filename = f"{recording_id}.enc"
        encrypted_path = os.path.join(self._store_path, encrypted_filename)

        try:
            await FileEncryption.encrypt_file(source_path, encrypted_path)
        except Exception as exc:
            logger.error(
                "Failed to encrypt recording %s: %s", recording_id, exc
            )
            return None

        # 5. Compute metadata
        duration_seconds = int(
            (datetime.now(timezone.utc) - meta["started_at"]).total_seconds()
        )
        try:
            file_size_bytes = os.path.getsize(encrypted_path)
        except OSError:
            file_size_bytes = 0

        # 6. Persist Recording metadata to DB
        recording = Recording(
            recording_id=recording_id,
            call_id=meta["call_id"],
            agent_telegram_id=meta["agent_telegram_id"],
            file_path=encrypted_path,
            duration_seconds=duration_seconds,
            file_size_bytes=file_size_bytes,
        )

        try:
            async with get_session() as session:
                session.add(recording)
                await session.commit()
                await session.refresh(recording)
        except Exception as exc:
            logger.error(
                "Failed to persist recording metadata %s: %s",
                recording_id,
                exc,
            )
            return None

        # 7. Clean up intermediate files
        await self._cleanup_temp_files(raw_path, mp3_path, source_path)

        logger.info(
            "Recording %s stopped, encrypted, and persisted (%d s, %d bytes).",
            recording_id,
            duration_seconds,
            file_size_bytes,
        )
        return recording

    # ------------------------------------------------------------------
    # get_recording
    # ------------------------------------------------------------------

    async def get_recording(self, recording_id: str) -> Optional[bytes]:
        """Decrypt and return the recording bytes for playback/download.

        Parameters
        ----------
        recording_id : str
            The unique recording identifier.

        Returns
        -------
        bytes or None
            Decrypted recording content, or ``None`` if not found.
        """
        async with get_session() as session:
            result = await session.execute(
                select(Recording).where(Recording.recording_id == recording_id)
            )
            rec = result.scalar_one_or_none()

        if rec is None:
            logger.warning("Recording %s not found in DB.", recording_id)
            return None

        if not os.path.isfile(rec.file_path):
            logger.error(
                "Encrypted file missing for recording %s: %s",
                recording_id,
                rec.file_path,
            )
            return None

        try:
            plaintext = await FileEncryption.decrypt_file(rec.file_path)
        except Exception as exc:
            logger.error(
                "Failed to decrypt recording %s: %s", recording_id, exc
            )
            return None

        logger.debug(
            "Decrypted recording %s (%d bytes).", recording_id, len(plaintext)
        )
        return plaintext

    # ------------------------------------------------------------------
    # delete_recording
    # ------------------------------------------------------------------

    async def delete_recording(self, recording_id: str) -> bool:
        """Delete a recording file and its database metadata.

        Parameters
        ----------
        recording_id : str
            The unique recording identifier.

        Returns
        -------
        bool
            ``True`` if the recording was deleted, ``False`` otherwise.
        """
        async with get_session() as session:
            result = await session.execute(
                select(Recording).where(Recording.recording_id == recording_id)
            )
            rec = result.scalar_one_or_none()

            if rec is None:
                logger.warning(
                    "delete_recording: recording %s not found.", recording_id
                )
                return False

            file_path = rec.file_path

            # Remove DB record
            await session.delete(rec)
            await session.commit()

        # Remove file from store
        try:
            if os.path.isfile(file_path):
                await asyncio.get_running_loop().run_in_executor(
                    None, os.remove, file_path
                )
                logger.info(
                    "Deleted recording file %s for %s.", file_path, recording_id
                )
        except OSError as exc:
            logger.error(
                "Failed to delete recording file %s: %s", file_path, exc
            )

        logger.info("Deleted recording %s.", recording_id)
        return True

    # ------------------------------------------------------------------
    # purge_older_than
    # ------------------------------------------------------------------

    async def purge_older_than(self, days: int) -> int:
        """Bulk-delete recordings older than *days* days.

        Parameters
        ----------
        days : int
            Age threshold in days.

        Returns
        -------
        int
            Number of recordings deleted.
        """
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        deleted_count = 0

        async with get_session() as session:
            result = await session.execute(
                select(Recording).where(Recording.created_at < cutoff)
            )
            old_recordings = result.scalars().all()

            for rec in old_recordings:
                # Remove file
                try:
                    if os.path.isfile(rec.file_path):
                        await asyncio.get_running_loop().run_in_executor(
                            None, os.remove, rec.file_path
                        )
                except OSError as exc:
                    logger.error(
                        "Failed to delete file %s during purge: %s",
                        rec.file_path,
                        exc,
                    )

                await session.delete(rec)
                deleted_count += 1

            await session.commit()

        logger.info(
            "Purged %d recordings older than %d days.", deleted_count, days
        )
        return deleted_count

    # ------------------------------------------------------------------
    # check_disk_usage
    # ------------------------------------------------------------------

    async def check_disk_usage(self) -> float:
        """Return the disk usage fraction for the recording store partition.

        Returns
        -------
        float
            Usage as a fraction (0.0–1.0).  For example, 0.85 means 85 %.
        """

        def _usage() -> float:
            try:
                usage = shutil.disk_usage(self._store_path)
                return usage.used / usage.total if usage.total > 0 else 0.0
            except OSError as exc:
                logger.error("Failed to check disk usage: %s", exc)
                return 0.0

        fraction = await asyncio.get_running_loop().run_in_executor(
            None, _usage
        )

        if fraction >= self._disk_threshold:
            self._recording_blocked = True
            await self._alert_super_admin(
                f"⚠️ Recording store disk usage is at {fraction * 100:.1f}% "
                f"(threshold {self._disk_threshold * 100:.0f}%). "
                "New recordings have been stopped until space is freed."
            )
        else:
            # Reset block if usage drops below threshold
            if self._recording_blocked:
                self._recording_blocked = False
                logger.info(
                    "Disk usage %.1f%% is below threshold — "
                    "recordings re-enabled.",
                    fraction * 100,
                )

        return fraction

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _convert_to_mp3(
        self, wav_path: str, mp3_path: str
    ) -> bool:
        """Convert a WAV file to MP3 using ffmpeg.

        Returns ``True`` if conversion succeeded, ``False`` otherwise
        (caller should fall back to the original WAV).
        """
        if not os.path.isfile(wav_path):
            logger.warning("WAV file not found for conversion: %s", wav_path)
            return False

        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-y",           # overwrite output
                "-i", wav_path,
                "-codec:a", "libmp3lame",
                "-qscale:a", "2",
                mp3_path,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()

            if proc.returncode != 0:
                logger.warning(
                    "ffmpeg conversion failed (rc=%d): %s",
                    proc.returncode,
                    stderr.decode(errors="replace")[:500],
                )
                return False

            logger.debug("Converted %s → %s", wav_path, mp3_path)
            return True
        except FileNotFoundError:
            logger.warning(
                "ffmpeg not found — skipping MP3 conversion, "
                "recording will remain in WAV format."
            )
            return False
        except Exception as exc:
            logger.error("Unexpected error during ffmpeg conversion: %s", exc)
            return False

    async def _cleanup_temp_files(
        self, raw_path: str, mp3_path: str, source_path: str
    ) -> None:
        """Remove intermediate WAV/MP3 files from the Asterisk spool."""
        loop = asyncio.get_running_loop()
        for path in {raw_path, mp3_path, source_path}:
            try:
                if os.path.isfile(path):
                    await loop.run_in_executor(None, os.remove, path)
            except OSError:
                pass

    async def _alert_super_admin(self, message: str) -> None:
        """Send a Telegram alert to the Super_Admin (best-effort)."""
        if self._bot is not None and self._super_admin_id is not None:
            try:
                await self._bot.send_message(
                    chat_id=self._super_admin_id, text=message
                )
            except Exception as exc:
                logger.error("Failed to alert Super_Admin: %s", exc)
        else:
            logger.warning("Super_Admin alert (no bot configured): %s", message)
