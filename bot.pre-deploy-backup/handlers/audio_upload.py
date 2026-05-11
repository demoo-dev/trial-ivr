"""Direct audio file upload handler for Trial Call Center Bot.

Allows the Super Admin to send audio files (WAV, MP3, OGG) directly
via Telegram.  The file is downloaded, converted to Asterisk-compatible
WAV (8 kHz, 16-bit, mono) via ffmpeg, and deployed to the Asterisk
sounds directory for use as IVR prompts.

Also provides an Asterisk sound file browser that lists available
audio files in the Asterisk sounds directory.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from ..access_control import require_super_admin
from ..database import get_session
from ..models import TTSAudioFile

logger = logging.getLogger(__name__)

# Supported audio MIME types
_AUDIO_MIMES = {
    "audio/wav", "audio/x-wav", "audio/wave",
    "audio/mpeg", "audio/mp3",
    "audio/ogg", "audio/x-ogg",
    "audio/aac", "audio/x-aac",
    "audio/flac", "audio/x-flac",
}

# Default Asterisk sounds directory
_DEFAULT_ASTERISK_SOUNDS = "/usr/share/asterisk/sounds"
_CUSTOM_SOUNDS_SUBDIR = "custom"

# Temp directory for processing uploads
_UPLOAD_TEMP = "/tmp/tgpy_audio_uploads"


def _get_asterisk_sounds_path() -> str:
    """Return the Asterisk sounds base directory."""
    return os.getenv("ASTERISK_SOUNDS_PATH", _DEFAULT_ASTERISK_SOUNDS)


def _get_custom_sounds_path() -> str:
    """Return the custom sounds subdirectory inside Asterisk sounds."""
    base = _get_asterisk_sounds_path()
    custom = os.path.join(base, _CUSTOM_SOUNDS_SUBDIR)
    os.makedirs(custom, exist_ok=True)
    return custom


def _convert_to_asterisk_wav(input_path: str, output_path: str) -> bool:
    """Convert any audio file to Asterisk-compatible WAV (8kHz 16-bit mono).

    Uses ffmpeg for the conversion.  Returns True on success.
    """
    try:
        result = subprocess.run(
            [
                "ffmpeg", "-y", "-i", input_path,
                "-ar", "8000",       # 8 kHz sample rate
                "-ac", "1",          # mono
                "-sample_fmt", "s16",  # 16-bit signed
                "-f", "wav",
                output_path,
            ],
            capture_output=True,
            timeout=60,
        )
        if result.returncode != 0:
            logger.error("ffmpeg conversion failed: %s", result.stderr.decode())
            return False
        return True
    except FileNotFoundError:
        logger.error("ffmpeg not found — cannot convert audio files")
        return False
    except subprocess.TimeoutExpired:
        logger.error("ffmpeg conversion timed out")
        return False


@require_super_admin
async def audio_upload_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle audio file uploads from the Super Admin.

    Downloads the file, converts to Asterisk WAV, deploys to the
    custom sounds directory, and saves metadata to the database.
    """
    message = update.message
    if not message:
        return

    # Get the audio file from the message
    audio_file = None
    original_name = "uploaded_audio"

    if message.audio:
        audio_file = message.audio
        original_name = message.audio.file_name or "uploaded_audio"
    elif message.voice:
        audio_file = message.voice
        original_name = "voice_message.ogg"
    elif message.document:
        mime = message.document.mime_type or ""
        if mime in _AUDIO_MIMES or mime.startswith("audio/"):
            audio_file = message.document
            original_name = message.document.file_name or "uploaded_audio"

    if audio_file is None:
        return  # Not an audio file, let other handlers process it

    await message.reply_text("🎵 *Uploading audio file…*\nConverting to Asterisk format.", parse_mode="Markdown")

    # Create temp directory
    os.makedirs(_UPLOAD_TEMP, exist_ok=True)

    audio_id = uuid.uuid4().hex[:12]
    stem = Path(original_name).stem
    # Sanitize filename
    safe_stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in stem)
    safe_stem = f"{safe_stem}_{audio_id}"

    temp_input = os.path.join(_UPLOAD_TEMP, f"{safe_stem}_raw")
    temp_output = os.path.join(_UPLOAD_TEMP, f"{safe_stem}.wav")

    try:
        # Download from Telegram
        tg_file = await audio_file.get_file()
        await tg_file.download_to_drive(temp_input)

        # Convert to Asterisk WAV
        if not _convert_to_asterisk_wav(temp_input, temp_output):
            await message.reply_text(
                "❌ *Conversion failed*\n\n"
                "Could not convert the audio file to Asterisk format.\n"
                "Make sure ffmpeg is installed, or try a WAV/MP3 file.",
                parse_mode="Markdown",
            )
            return

        # Deploy to Asterisk sounds directory
        custom_dir = _get_custom_sounds_path()
        deploy_path = os.path.join(custom_dir, f"{safe_stem}.wav")
        shutil.copy2(temp_output, deploy_path)

        ari_uri = f"sound:custom/{safe_stem}"

        # Save metadata to database
        async with get_session() as session:
            record = TTSAudioFile(
                audio_id=audio_id,
                text_content=f"[Uploaded: {original_name}]",
                voice="uploaded",
                language="n/a",
                backend="upload",
                file_path=deploy_path,
                deployment_status="deployed",
                ari_media_uri=ari_uri,
            )
            session.add(record)
            await session.commit()

        await message.reply_text(
            f"✅ *Audio Deployed Successfully*\n\n"
            f"📁 *File:* `{original_name}`\n"
            f"🔊 *ARI URI:* `{ari_uri}`\n"
            f"📂 *Path:* `{deploy_path}`\n\n"
            f"You can now use this in IVR menus with the URI above.",
            parse_mode="Markdown",
        )

    except Exception as exc:
        logger.exception("Error processing audio upload: %s", exc)
        await message.reply_text(
            "❌ *Upload failed*\n\n"
            f"Error: {exc}",
            parse_mode="Markdown",
        )
    finally:
        # Cleanup temp files
        for f in (temp_input, temp_output):
            try:
                if os.path.exists(f):
                    os.remove(f)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Asterisk Sound File Browser
# ---------------------------------------------------------------------------

def _scan_sounds_directory(base_path: str, subdir: str = "") -> list[dict]:
    """Scan the Asterisk sounds directory and return file info.

    Returns a list of dicts with keys: name, path, size, ari_uri.
    """
    files = []
    scan_path = os.path.join(base_path, subdir) if subdir else base_path

    if not os.path.isdir(scan_path):
        return files

    audio_extensions = {".wav", ".gsm", ".sln", ".sln16", ".ulaw", ".alaw", ".g729", ".mp3"}

    try:
        for entry in sorted(os.scandir(scan_path), key=lambda e: e.name):
            if entry.is_file():
                ext = Path(entry.name).suffix.lower()
                if ext in audio_extensions:
                    stem = Path(entry.name).stem
                    rel_path = f"{subdir}/{stem}" if subdir else stem
                    files.append({
                        "name": entry.name,
                        "path": entry.path,
                        "size": entry.stat().st_size,
                        "ari_uri": f"sound:{rel_path}",
                    })
    except PermissionError:
        logger.warning("Permission denied scanning %s", scan_path)

    return files


@require_super_admin
async def browse_sounds_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Browse available Asterisk sound files.

    Called via callback query from the admin menu.
    """
    query = update.callback_query
    if query:
        await query.answer()

    base_path = _get_asterisk_sounds_path()

    # Scan main directory and custom subdirectory
    main_files = _scan_sounds_directory(base_path)
    custom_files = _scan_sounds_directory(base_path, _CUSTOM_SOUNDS_SUBDIR)

    # Also scan en/ subdirectory (common Asterisk layout)
    en_files = _scan_sounds_directory(base_path, "en")

    text_parts = ["🔊 *Asterisk Sound File Browser*\n"]

    if custom_files:
        text_parts.append("*📂 Custom Sounds:*")
        for f in custom_files[:20]:
            size_kb = f["size"] / 1024
            text_parts.append(f"  `{f['ari_uri']}` ({size_kb:.0f} KB)")
        if len(custom_files) > 20:
            text_parts.append(f"  _… and {len(custom_files) - 20} more_")
        text_parts.append("")

    if main_files:
        text_parts.append("*📂 Built-in Sounds:*")
        for f in main_files[:20]:
            size_kb = f["size"] / 1024
            text_parts.append(f"  `{f['ari_uri']}` ({size_kb:.0f} KB)")
        if len(main_files) > 20:
            text_parts.append(f"  _… and {len(main_files) - 20} more_")
        text_parts.append("")

    if en_files:
        text_parts.append("*📂 English Sounds (en/):*")
        for f in en_files[:20]:
            size_kb = f["size"] / 1024
            text_parts.append(f"  `{f['ari_uri']}` ({size_kb:.0f} KB)")
        if len(en_files) > 20:
            text_parts.append(f"  _… and {len(en_files) - 20} more_")
        text_parts.append("")

    if not (custom_files or main_files or en_files):
        text_parts.append(
            f"_No audio files found in_ `{base_path}`\n\n"
            "Upload audio files via Telegram or use the TTS builder "
            "to generate prompts."
        )

    text_parts.append(
        "\n💡 *Tip:* Upload a WAV/MP3 file directly in this chat "
        "to deploy it as a custom sound."
    )

    text = "\n".join(text_parts)

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Refresh", callback_data="admin:browse_sounds")],
        [InlineKeyboardButton("🔙 Back", callback_data="nav:admin_panel")],
    ])

    if query:
        try:
            await query.edit_message_text(text=text, reply_markup=keyboard, parse_mode="Markdown")
        except Exception:
            await query.message.reply_text(text=text, reply_markup=keyboard, parse_mode="Markdown")
    elif update.message:
        await update.message.reply_text(text=text, reply_markup=keyboard, parse_mode="Markdown")
