"""
TTS Script Builder — text-to-speech audio generation with template support.

Generates IVR audio prompts from text using configurable TTS backends
(Google Cloud TTS, Amazon Polly, piper-tts), manages predefined and
custom script templates with placeholder substitution, and handles
preview/deployment to the Asterisk sounds directory.

Requirements: 11.1, 11.2, 11.3, 12.1, 12.2, 13.1, 13.2, 13.3, 13.4,
              14.1, 14.2, 14.3, 14.4, 14.5, 21.1, 21.2, 21.3, 21.4
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# TTSBackend enum
# ---------------------------------------------------------------------------

class TTSBackend(str, Enum):
    """Supported TTS engine backends.

    Requirements: 11.3
    """

    GOOGLE = "google"
    POLLY = "polly"
    PIPER = "piper"


# ---------------------------------------------------------------------------
# TTSConfig dataclass
# ---------------------------------------------------------------------------

@dataclass
class TTSConfig:
    """TTS generation parameters.

    Attributes
    ----------
    backend : TTSBackend
        The TTS engine to use for audio synthesis.
    voice : str
        Voice identifier for the selected backend.
    language : str
        Language code (e.g. ``"en-US"``).
    sample_rate : int
        Audio sample rate in Hz.  Defaults to 8000 for Asterisk
        compatibility (WAV 8 kHz 16-bit mono).

    Requirements: 11.1, 11.2, 12.1, 12.2
    """

    backend: TTSBackend
    voice: str
    language: str
    sample_rate: int = 8000  # Asterisk-compatible


# ---------------------------------------------------------------------------
# ScriptTemplate dataclass
# ---------------------------------------------------------------------------

@dataclass
class ScriptTemplate:
    """Predefined or custom IVR script template.

    Template text may contain ``[placeholder]`` variables that are
    substituted at render time.

    Attributes
    ----------
    template_id : str
        Unique identifier for the template.
    name : str
        Human-readable template name.
    text : str
        Template body with ``[placeholder]`` variables.
    category : str
        Grouping category (e.g. ``"greeting"``, ``"campaign"``).
    placeholders : List[str]
        Ordered list of placeholder names found in *text*.

    Requirements: 13.1, 13.2
    """

    template_id: str
    name: str
    text: str
    category: str
    placeholders: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Built-in templates (Requirement 13.1)
# ---------------------------------------------------------------------------

BUILTIN_TEMPLATES: List[ScriptTemplate] = [
    ScriptTemplate(
        template_id="builtin-greeting-transfer",
        name="Greeting with Agent Transfer",
        text=(
            "Thank you for calling [company_name]. "
            "Please press 1 to speak with [agent_name], "
            "or stay on the line and we will connect you shortly."
        ),
        category="greeting",
        placeholders=["company_name", "agent_name"],
    ),
    ScriptTemplate(
        template_id="builtin-voicemail-prompt",
        name="Voicemail Prompt",
        text=(
            "You have reached [company_name]. "
            "We are unable to take your call right now. "
            "Please leave a message after the tone and we will "
            "return your call as soon as possible."
        ),
        category="voicemail",
        placeholders=["company_name"],
    ),
    ScriptTemplate(
        template_id="builtin-business-hours",
        name="Business Hours Announcement",
        text=(
            "Thank you for calling [company_name]. "
            "Our business hours are [business_hours]. "
            "Please call back during business hours or press 1 "
            "to leave a message."
        ),
        category="announcement",
        placeholders=["company_name", "business_hours"],
    ),
    ScriptTemplate(
        template_id="builtin-callback-request",
        name="Callback Request",
        text=(
            "Thank you for your interest. All of our agents are "
            "currently assisting other callers. "
            "An agent from [company_name] will call you back at "
            "[callback_number] shortly. Goodbye."
        ),
        category="callback",
        placeholders=["company_name", "callback_number"],
    ),
    ScriptTemplate(
        template_id="builtin-survey-intro",
        name="Survey Introduction",
        text=(
            "Hello, this is [company_name] calling with a brief "
            "survey. Your feedback helps us improve our service. "
            "Press 1 to participate or press 2 to opt out. "
            "This survey will take approximately [duration] minutes."
        ),
        category="survey",
        placeholders=["company_name", "duration"],
    ),
    ScriptTemplate(
        template_id="builtin-fraud-verification",
        name="Fraud Verification Alert",
        text=(
            "Hello, this is an automated call from [bank] fraud "
            "prevention department. We are calling to verify recent "
            "activity on your account ending in [card_last_4]. "
            "A transaction for [amount] at [merchant_name] was "
            "recently attempted. "
            "If you authorized this purchase, please press 1. "
            "If you did not authorize this purchase, please press 2 "
            "to speak with a specialist. "
            "To hear this information again, press 0."
        ),
        category="campaign",
        placeholders=["bank", "card_last_4", "amount", "merchant_name"],
    ),
]


# ---------------------------------------------------------------------------
# TTSScriptBuilder
# ---------------------------------------------------------------------------

class TTSScriptBuilder:
    """Text-to-speech audio generation with template support.

    Generates IVR audio prompts from text, manages a library of
    generated files, and deploys audio to the Asterisk sounds directory
    for use by the IVR engine.

    Parameters
    ----------
    store_path : str
        Directory where generated TTS audio files are stored.
    asterisk_sounds_path : str
        Asterisk custom sounds directory
        (e.g. ``/var/lib/asterisk/sounds/custom``).
    default_backend : TTSBackend
        Default TTS engine backend.  Defaults to ``TTSBackend.PIPER``.

    Requirements: 11.1, 11.2, 11.3, 13.1, 14.1, 14.2, 21.1
    """

    BUILTIN_TEMPLATES: List[ScriptTemplate] = BUILTIN_TEMPLATES

    def __init__(
        self,
        store_path: str,
        asterisk_sounds_path: str,
        default_backend: TTSBackend = TTSBackend.PIPER,
    ) -> None:
        self._store_path = store_path
        self._asterisk_sounds_path = asterisk_sounds_path
        self._default_backend = default_backend

        # Telegram bot reference — set externally after construction
        self._bot = None

        # Ensure storage directories exist
        os.makedirs(self._store_path, exist_ok=True)
        os.makedirs(self._asterisk_sounds_path, exist_ok=True)

        logger.info(
            "TTSScriptBuilder initialised (store=%s, sounds=%s, backend=%s)",
            self._store_path,
            self._asterisk_sounds_path,
            self._default_backend.value,
        )

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    def set_bot(self, bot: Any) -> None:
        """Inject the Telegram Bot instance for sending previews."""
        self._bot = bot

    @property
    def store_path(self) -> str:
        """Return the TTS audio store directory path."""
        return self._store_path

    @property
    def asterisk_sounds_path(self) -> str:
        """Return the Asterisk custom sounds directory path."""
        return self._asterisk_sounds_path

    @property
    def default_backend(self) -> TTSBackend:
        """Return the default TTS backend."""
        return self._default_backend

    # ------------------------------------------------------------------
    # Audio generation (Requirement 11.1, 11.2, 11.3, 11.4)
    # ------------------------------------------------------------------

    async def generate_audio(
        self,
        text: str,
        config: TTSConfig,
    ) -> Optional[Any]:
        """Generate audio from text using the configured TTS backend.

        Calls the selected TTS engine, saves the result as a WAV file
        (8 kHz 16-bit mono), persists a ``TTSAudioFile`` record to the
        database, and returns the metadata.

        Parameters
        ----------
        text : str
            The text to synthesise.
        config : TTSConfig
            TTS generation parameters (backend, voice, language, sample rate).

        Returns
        -------
        TTSAudioFile or None
            The persisted audio file metadata, or ``None`` on failure.

        Requirements: 11.1, 11.2, 11.3, 11.4
        """
        from bot.database import get_session
        from bot.models import TTSAudioFile

        audio_id = str(uuid.uuid4())
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        filename = f"tts_{audio_id}_{timestamp}.wav"
        output_path = os.path.join(self._store_path, filename)

        try:
            # Dispatch to the appropriate backend
            if config.backend == TTSBackend.PIPER:
                success = await self._generate_piper(text, config, output_path)
            elif config.backend == TTSBackend.GOOGLE:
                success = await self._generate_google(text, config, output_path)
            elif config.backend == TTSBackend.POLLY:
                success = await self._generate_polly(text, config, output_path)
            else:
                logger.error("Unsupported TTS backend: %s", config.backend)
                return None

            if not success:
                return None

            # Determine file size
            file_size: Optional[int] = None
            if os.path.exists(output_path):
                file_size = os.path.getsize(output_path)

            # Persist TTSAudioFile record to the database
            async with get_session() as session:
                audio_record = TTSAudioFile(
                    audio_id=audio_id,
                    text_content=text,
                    voice=config.voice,
                    language=config.language,
                    backend=config.backend.value,
                    file_path=output_path,
                    file_size_bytes=file_size,
                    deployment_status="generated",
                )
                session.add(audio_record)
                await session.commit()
                await session.refresh(audio_record)

            logger.info(
                "TTS audio generated (audio_id=%s, backend=%s, file=%s)",
                audio_id,
                config.backend.value,
                filename,
            )
            return audio_record

        except Exception:
            logger.exception(
                "TTS audio generation failed (backend=%s, audio_id=%s). "
                "Please retry or try an alternative TTS engine.",
                config.backend.value,
                audio_id,
            )
            # Clean up partial file on failure
            if os.path.exists(output_path):
                try:
                    os.remove(output_path)
                except OSError:
                    pass
            return None

    # ------------------------------------------------------------------
    # Private backend helpers (Requirement 11.3)
    # ------------------------------------------------------------------

    async def _generate_piper(
        self,
        text: str,
        config: TTSConfig,
        output_path: str,
    ) -> bool:
        """Generate audio using piper-tts subprocess.

        Runs ``piper`` as an async subprocess, piping the text via stdin
        and writing WAV to *output_path*.

        The voice model is resolved by checking:
        1. If config.voice is an absolute path to an .onnx file
        2. Otherwise, look in the piper-voices directory for a matching model

        Requirements: 11.3
        """
        try:
            # Resolve the piper binary — check venv first, then PATH
            import shutil
            project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            venv_piper = os.path.join(project_root, "venv", "bin", "piper")
            piper_bin = venv_piper if os.path.exists(venv_piper) else (shutil.which("piper") or "piper")

            # Resolve the voice model path
            voice_model = config.voice
            if not os.path.isabs(voice_model) or not voice_model.endswith(".onnx"):
                # Search common locations for the model file
                voices_dir = os.path.join(project_root, "piper-voices")
                candidate = os.path.join(voices_dir, f"{voice_model}.onnx")
                if os.path.exists(candidate):
                    voice_model = candidate
                else:
                    # Try /opt/trial-ccaas/piper-voices as fallback
                    fallback = f"/opt/trial-ccaas/piper-voices/{voice_model}.onnx"
                    if os.path.exists(fallback):
                        voice_model = fallback

            cmd = [
                piper_bin,
                "--model", voice_model,
                "--output_file", output_path,
                "--length_scale", "1.0",
                "--sentence_silence", "0.3",
            ]

            logger.debug("Running piper-tts: %s", " ".join(cmd))

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            stdout, stderr = await proc.communicate(input=text.encode("utf-8"))

            if proc.returncode != 0:
                logger.error(
                    "piper-tts failed (rc=%d): %s",
                    proc.returncode,
                    stderr.decode("utf-8", errors="replace"),
                )
                return False

            if not os.path.exists(output_path):
                logger.error("piper-tts did not produce output file: %s", output_path)
                return False

            logger.info("piper-tts generated audio: %s", output_path)
            return True

        except FileNotFoundError:
            logger.error(
                "piper-tts binary not found. Install via: pip install piper-tts"
            )
            return False
        except Exception:
            logger.exception("piper-tts generation failed unexpectedly.")
            return False

    async def _generate_google(
        self,
        text: str,
        config: TTSConfig,
        output_path: str,
    ) -> bool:
        """Generate audio using Google Cloud Text-to-Speech API (stub).

        This is a cloud backend integration stub.  A real implementation
        would POST to the Google Cloud TTS REST endpoint via aiohttp and
        write the returned audio content to *output_path*.

        Parameters
        ----------
        text : str
            The text to synthesise.
        config : TTSConfig
            TTS configuration (voice, language, sample_rate).
        output_path : str
            Destination file path for the generated WAV.

        Returns
        -------
        bool
            ``True`` if generation succeeded, ``False`` otherwise.

        Requirements: 11.3
        """
        logger.warning(
            "Google Cloud TTS backend is a stub. "
            "Configure GOOGLE_TTS_API_KEY and implement the REST call "
            "to https://texttospeech.googleapis.com/v1/text:synthesize "
            "to enable cloud TTS generation."
        )

        # --- Stub implementation ---
        # In production this would be:
        #
        # import aiohttp
        # url = "https://texttospeech.googleapis.com/v1/text:synthesize"
        # headers = {"Authorization": f"Bearer {api_key}"}
        # payload = {
        #     "input": {"text": text},
        #     "voice": {
        #         "languageCode": config.language,
        #         "name": config.voice,
        #     },
        #     "audioConfig": {
        #         "audioEncoding": "LINEAR16",
        #         "sampleRateHertz": config.sample_rate,
        #     },
        # }
        # async with aiohttp.ClientSession() as session:
        #     async with session.post(url, json=payload, headers=headers) as resp:
        #         if resp.status == 200:
        #             data = await resp.json()
        #             audio_bytes = base64.b64decode(data["audioContent"])
        #             with open(output_path, "wb") as f:
        #                 f.write(audio_bytes)
        #             return True
        #         else:
        #             logger.error("Google TTS API error: %s", await resp.text())
        #             return False

        return False

    async def _generate_polly(
        self,
        text: str,
        config: TTSConfig,
        output_path: str,
    ) -> bool:
        """Generate audio using Amazon Polly API (stub).

        This is a cloud backend integration stub.  A real implementation
        would call the Amazon Polly ``SynthesizeSpeech`` endpoint via
        aiohttp and write the returned audio stream to *output_path*.

        Parameters
        ----------
        text : str
            The text to synthesise.
        config : TTSConfig
            TTS configuration (voice, language, sample_rate).
        output_path : str
            Destination file path for the generated WAV.

        Returns
        -------
        bool
            ``True`` if generation succeeded, ``False`` otherwise.

        Requirements: 11.3
        """
        logger.warning(
            "Amazon Polly TTS backend is a stub. "
            "Configure AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, and "
            "AWS_REGION to enable Polly TTS generation."
        )

        # --- Stub implementation ---
        # In production this would be:
        #
        # import aiohttp
        # url = f"https://polly.{region}.amazonaws.com/v1/speech"
        # payload = {
        #     "Text": text,
        #     "OutputFormat": "pcm",
        #     "VoiceId": config.voice,
        #     "LanguageCode": config.language,
        #     "SampleRate": str(config.sample_rate),
        # }
        # async with aiohttp.ClientSession() as session:
        #     async with session.post(url, json=payload, headers=aws_headers) as resp:
        #         if resp.status == 200:
        #             audio_bytes = await resp.read()
        #             # Wrap raw PCM in WAV header
        #             with open(output_path, "wb") as f:
        #                 _write_wav_header(f, len(audio_bytes), config.sample_rate)
        #                 f.write(audio_bytes)
        #             return True
        #         else:
        #             logger.error("Polly API error: %s", await resp.text())
        #             return False

        return False

    # ------------------------------------------------------------------
    # Preview (Requirement 14.1)
    # ------------------------------------------------------------------

    async def preview_audio(self, audio_id: str) -> Optional[bytes]:
        """Return raw audio bytes for Telegram voice message preview.

        Parameters
        ----------
        audio_id : str
            Unique identifier of the generated audio file.

        Returns
        -------
        bytes or None
            Raw audio content, or ``None`` if the file is not found.

        Requirements: 14.1
        """
        from bot.database import get_session
        from bot.models import TTSAudioFile

        try:
            async with get_session() as session:
                from sqlalchemy import select

                result = await session.execute(
                    select(TTSAudioFile).where(TTSAudioFile.audio_id == audio_id)
                )
                audio_record = result.scalar_one_or_none()

            if audio_record is None:
                logger.warning("preview_audio: audio_id=%s not found in DB", audio_id)
                return None

            file_path = audio_record.file_path
            if not os.path.exists(file_path):
                logger.warning(
                    "preview_audio: file not found on disk (audio_id=%s, path=%s)",
                    audio_id,
                    file_path,
                )
                return None

            with open(file_path, "rb") as f:
                audio_bytes = f.read()

            logger.info(
                "preview_audio: returning %d bytes (audio_id=%s)",
                len(audio_bytes),
                audio_id,
            )
            return audio_bytes

        except Exception:
            logger.exception("preview_audio failed (audio_id=%s)", audio_id)
            return None

    # ------------------------------------------------------------------
    # Deploy (Requirement 14.2)
    # ------------------------------------------------------------------

    async def deploy_audio(self, audio_id: str) -> Optional[str]:
        """Copy audio file to Asterisk sounds directory and register it.

        Sets the ``ari_media_uri`` on the ``TTSAudioFile`` record and
        updates ``deployment_status`` to ``"deployed"``.

        Parameters
        ----------
        audio_id : str
            Unique identifier of the generated audio file.

        Returns
        -------
        str or None
            The ARI media URI for the deployed file, or ``None`` on failure.

        Requirements: 14.2
        """
        from bot.database import get_session
        from bot.models import TTSAudioFile

        try:
            async with get_session() as session:
                from sqlalchemy import select

                result = await session.execute(
                    select(TTSAudioFile).where(TTSAudioFile.audio_id == audio_id)
                )
                audio_record = result.scalar_one_or_none()

                if audio_record is None:
                    logger.warning("deploy_audio: audio_id=%s not found in DB", audio_id)
                    return None

                source_path = audio_record.file_path
                if not os.path.exists(source_path):
                    logger.warning(
                        "deploy_audio: source file not found (audio_id=%s, path=%s)",
                        audio_id,
                        source_path,
                    )
                    return None

                # Copy file to Asterisk sounds directory
                filename = os.path.basename(source_path)
                dest_path = os.path.join(self._asterisk_sounds_path, filename)
                shutil.copy2(source_path, dest_path)

                # Build ARI media URI: "sound:custom/{filename_without_extension}"
                filename_no_ext = os.path.splitext(filename)[0]
                ari_media_uri = f"sound:custom/{filename_no_ext}"

                # Update the database record
                audio_record.ari_media_uri = ari_media_uri
                audio_record.deployment_status = "deployed"
                await session.commit()

            logger.info(
                "deploy_audio: deployed (audio_id=%s, uri=%s, dest=%s)",
                audio_id,
                ari_media_uri,
                dest_path,
            )
            return ari_media_uri

        except Exception:
            logger.exception("deploy_audio failed (audio_id=%s)", audio_id)
            return None

    # ------------------------------------------------------------------
    # Delete (Requirement 21.3, 21.4)
    # ------------------------------------------------------------------

    async def delete_audio(
        self, audio_id: str, force: bool = False
    ) -> Dict[str, Any]:
        """Delete a TTS audio file.

        If the file is referenced by one or more IVR configurations and
        *force* is ``False``, returns a warning with the affected configs
        instead of deleting.

        Parameters
        ----------
        audio_id : str
            Unique identifier of the audio file to delete.
        force : bool
            If ``True``, delete even when referenced by IVR configs.

        Returns
        -------
        dict
            ``{"success": bool, "message": str, "affected_configs": list}``

        Requirements: 21.3, 21.4
        """
        from bot.database import get_session
        from bot.models import TTSAudioFile

        try:
            async with get_session() as session:
                from sqlalchemy import select

                result = await session.execute(
                    select(TTSAudioFile).where(TTSAudioFile.audio_id == audio_id)
                )
                audio_record = result.scalar_one_or_none()

                if audio_record is None:
                    return {
                        "success": False,
                        "message": f"Audio file not found: {audio_id}",
                        "affected_configs": [],
                    }

                usage_count = audio_record.usage_count or 0

                # If referenced by IVR configs and not forcing, warn
                if usage_count > 0 and not force:
                    logger.warning(
                        "delete_audio: audio_id=%s is referenced by %d IVR config(s), "
                        "use force=True to delete",
                        audio_id,
                        usage_count,
                    )
                    return {
                        "success": False,
                        "message": (
                            f"Audio file is referenced by {usage_count} IVR "
                            f"configuration(s). Use force=True to delete anyway."
                        ),
                        "affected_configs": [
                            f"{usage_count} IVR configuration(s) reference this file"
                        ],
                    }

                # Remove file from disk
                file_path = audio_record.file_path
                if os.path.exists(file_path):
                    os.remove(file_path)
                    logger.info("delete_audio: removed file %s", file_path)

                # Also remove deployed copy if it exists
                if audio_record.ari_media_uri:
                    filename = os.path.basename(file_path)
                    deployed_path = os.path.join(self._asterisk_sounds_path, filename)
                    if os.path.exists(deployed_path):
                        os.remove(deployed_path)
                        logger.info("delete_audio: removed deployed file %s", deployed_path)

                # Delete DB record
                await session.delete(audio_record)
                await session.commit()

            logger.info("delete_audio: deleted audio_id=%s", audio_id)
            return {
                "success": True,
                "message": f"Audio file {audio_id} deleted successfully.",
                "affected_configs": [],
            }

        except Exception:
            logger.exception("delete_audio failed (audio_id=%s)", audio_id)
            return {
                "success": False,
                "message": f"Failed to delete audio file: {audio_id}",
                "affected_configs": [],
            }

    # ------------------------------------------------------------------
    # Voice listing (Requirement 12.1)
    # ------------------------------------------------------------------

    def get_available_voices(self, backend: TTSBackend) -> List[Dict[str, str]]:
        """Return available voices for the specified backend.

        Parameters
        ----------
        backend : TTSBackend
            The TTS engine backend to query.

        Returns
        -------
        list of dict
            Each dict contains ``"voice_id"``, ``"name"``, and
            ``"language"`` keys.

        Requirements: 12.1
        """
        voices: Dict[TTSBackend, List[Dict[str, str]]] = {
            TTSBackend.PIPER: [
                {"voice_id": "en_US-lessac-medium", "name": "Lessac (US English)", "language": "en-US"},
                {"voice_id": "en_US-amy-medium", "name": "Amy (US English)", "language": "en-US"},
                {"voice_id": "de_DE-thorsten-medium", "name": "Thorsten (German)", "language": "de-DE"},
            ],
            TTSBackend.GOOGLE: [
                {"voice_id": "en-US-Standard-A", "name": "Standard A (US English)", "language": "en-US"},
                {"voice_id": "en-US-Standard-B", "name": "Standard B (US English)", "language": "en-US"},
                {"voice_id": "es-ES-Standard-A", "name": "Standard A (Spanish)", "language": "es-ES"},
            ],
            TTSBackend.POLLY: [
                {"voice_id": "Joanna", "name": "Joanna (US English)", "language": "en-US"},
                {"voice_id": "Matthew", "name": "Matthew (US English)", "language": "en-US"},
                {"voice_id": "Lupe", "name": "Lupe (US Spanish)", "language": "es-US"},
            ],
        }
        return voices.get(backend, [])

    # ------------------------------------------------------------------
    # Template management (Requirement 13.1, 13.2, 13.3, 13.4)
    # ------------------------------------------------------------------

    async def get_templates(self) -> List[ScriptTemplate]:
        """Return all available templates (builtin + custom from DB).

        Returns
        -------
        list of ScriptTemplate
            Combined list of built-in and user-created templates.

        Requirements: 13.1
        """
        import json

        from bot.database import get_session
        from bot.models import TTSCustomTemplate

        templates: List[ScriptTemplate] = list(self.BUILTIN_TEMPLATES)

        try:
            async with get_session() as session:
                from sqlalchemy import select

                result = await session.execute(select(TTSCustomTemplate))
                custom_records = result.scalars().all()

            for record in custom_records:
                placeholders: List[str] = []
                if record.placeholders_json:
                    try:
                        placeholders = json.loads(record.placeholders_json)
                    except (json.JSONDecodeError, TypeError):
                        placeholders = []

                templates.append(
                    ScriptTemplate(
                        template_id=record.template_id,
                        name=record.name,
                        text=record.text,
                        category=record.category,
                        placeholders=placeholders,
                    )
                )
        except Exception:
            logger.exception("Failed to load custom templates from DB")

        return templates

    async def render_template(
        self, template_id: str, variables: Dict[str, str]
    ) -> str:
        """Render a template by substituting placeholder variables.

        Placeholders in the template text use the ``[name]`` syntax.
        Each key in *variables* replaces the corresponding
        ``[key]`` token.

        Parameters
        ----------
        template_id : str
            Identifier of the template to render.
        variables : dict
            Mapping of placeholder names to replacement values.

        Returns
        -------
        str
            The rendered text with all placeholders substituted.

        Raises
        ------
        ValueError
            If the template_id is not found.

        Requirements: 13.2, 13.3
        """
        all_templates = await self.get_templates()

        template: Optional[ScriptTemplate] = None
        for t in all_templates:
            if t.template_id == template_id:
                template = t
                break

        if template is None:
            raise ValueError(f"Template not found: {template_id}")

        rendered = template.text
        for key, value in variables.items():
            rendered = rendered.replace(f"[{key}]", value)

        return rendered

    async def save_custom_template(
        self,
        name: str,
        text: str,
        category: str,
        created_by: int,
    ) -> ScriptTemplate:
        """Save a user-created template to the database.

        Parameters
        ----------
        name : str
            Human-readable template name.
        text : str
            Template body with ``[placeholder]`` variables.
        category : str
            Grouping category.
        created_by : int
            Telegram ID of the user creating the template.

        Returns
        -------
        ScriptTemplate
            The newly created template with a generated ``template_id``.

        Requirements: 13.4
        """
        import json

        from bot.database import get_session
        from bot.models import TTSCustomTemplate

        template_id = f"custom-{uuid.uuid4()}"

        # Extract placeholders from [placeholder] tokens in the text
        placeholders = re.findall(r"\[(\w+)\]", text)
        # Deduplicate while preserving order
        seen: set = set()
        unique_placeholders: List[str] = []
        for p in placeholders:
            if p not in seen:
                seen.add(p)
                unique_placeholders.append(p)

        async with get_session() as session:
            record = TTSCustomTemplate(
                template_id=template_id,
                name=name,
                text=text,
                category=category,
                placeholders_json=json.dumps(unique_placeholders),
                created_by=created_by,
            )
            session.add(record)
            await session.commit()

        logger.info(
            "Custom template saved (template_id=%s, name=%s, category=%s)",
            template_id,
            name,
            category,
        )

        return ScriptTemplate(
            template_id=template_id,
            name=name,
            text=text,
            category=category,
            placeholders=unique_placeholders,
        )
