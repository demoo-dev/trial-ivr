"""Agent whisper prompt manager for Trial CCaaS.

Generates and plays whisper prompts to agent channels before they are
added to a conference bridge.  The whisper is audible only to the
receiving agent — the caller never hears it.  Prompts can be generated
dynamically via the TTS Script Builder or played from pre-recorded
templates with variable substitution.

Requirements: 23.1, 23.2, 23.3, 23.4, 23.5, 23.6, 23.7
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional

from bot.utils.ari_manager import ARIManager

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Default whisper templates — {field_name} placeholders from WhisperContext
# ---------------------------------------------------------------------------

DEFAULT_WHISPER_TEMPLATES: Dict[str, str] = {
    "default": (
        "Incoming call from {caller_number}."
    ),
    "campaign_bridge": (
        "Campaign {campaign_name}. "
        "Caller {caller_number}, {lead_name}."
    ),
    "warm_transfer": (
        "Warm transfer from {transferring_agent_name}. "
        "Caller {caller_number}. "
        "Call duration {call_duration_seconds} seconds."
    ),
    "blind_transfer": (
        "Blind transfer from {transferring_agent_name}. "
        "Caller {caller_number}."
    ),
    "add_party": (
        "Joining conference with {participant_count} participants. "
        "Purpose: {call_purpose}."
    ),
}


# ---------------------------------------------------------------------------
# WhisperContext dataclass
# ---------------------------------------------------------------------------

@dataclass
class WhisperContext:
    """Data for whisper prompt generation.

    All fields are optional so that callers only supply the context
    relevant to their flow (campaign bridge, warm transfer, blind
    transfer, add-party, etc.).

    Attributes
    ----------
    campaign_name : str or None
        Name of the campaign the call belongs to (Req 23.2).
    caller_number : str or None
        The caller's phone number (Req 23.2, 23.3, 23.4).
    lead_name : str or None
        Lead name from the lead list, if available (Req 23.2).
    transferring_agent_name : str or None
        Name of the agent initiating a transfer (Req 23.3, 23.4).
    call_duration_seconds : int or None
        Duration of the call so far, in seconds (Req 23.3).
    participant_count : int or None
        Current number of participants in the conference (Req 23.9).
    call_purpose : str or None
        Purpose or description of the call (Req 23.9).
    """

    campaign_name: Optional[str] = None
    caller_number: Optional[str] = None
    lead_name: Optional[str] = None
    transferring_agent_name: Optional[str] = None
    call_duration_seconds: Optional[int] = None
    participant_count: Optional[int] = None
    call_purpose: Optional[str] = None


# ---------------------------------------------------------------------------
# WhisperManager
# ---------------------------------------------------------------------------

class WhisperManager:
    """Generates and plays whisper prompts to agent channels.

    The whisper is played on the agent's channel *before* the channel is
    added to the conference bridge, ensuring the caller cannot hear it
    (Req 23.6).  After the ``PlaybackFinished`` ARI event the caller
    knows it is safe to bridge (Req 23.7).

    Parameters
    ----------
    ari_manager : ARIManager
        ARI client used to play media on channels and listen for
        playback events.
    tts_builder : TTSScriptBuilder or None
        Optional TTS engine for dynamic whisper generation.  When
        ``None``, the manager falls back to pre-recorded templates
        (Req 23.5).
    """

    def __init__(
        self,
        ari_manager: ARIManager,
        tts_builder: Optional[Any] = None,
    ) -> None:
        self._ari = ari_manager
        self._tts_builder = tts_builder

        logger.info(
            "WhisperManager initialised (tts=%s)",
            "enabled" if self._tts_builder is not None else "disabled",
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def play_whisper(
        self,
        channel_id: str,
        context: WhisperContext,
        template_id: Optional[str] = None,
    ) -> bool:
        """Generate and play a whisper prompt on *channel_id*.

        Blocks until the ``PlaybackFinished`` ARI event so the caller
        knows when it is safe to add the channel to the conference
        bridge.

        The whisper is played on the agent channel *before* bridge join,
        so the caller never hears it (Req 23.6).

        Parameters
        ----------
        channel_id : str
            The ARI channel to play the whisper on (agent leg).
        context : WhisperContext
            Contextual data used to render the whisper text.
        template_id : str or None
            Optional whisper template identifier.  When ``None`` a
            default template is used.

        Returns
        -------
        bool
            ``True`` when playback finishes successfully, ``False`` on
            error.

        Requirements: 23.1, 23.5, 23.6, 23.7
        """
        try:
            # 1. Render the template text
            tid = template_id or "default"
            text = self._render_template(tid, context)
            logger.debug(
                "Whisper text for channel %s (template=%s): %s",
                channel_id, tid, text,
            )

            # 2. Try to generate audio via TTS
            media_uri = await self._generate_whisper_audio(text)

            # 3. Fall back to pre-recorded template if TTS failed
            if media_uri is None:
                media_uri = f"sound:whisper-{tid}"
                logger.info(
                    "TTS unavailable, using pre-recorded fallback: %s",
                    media_uri,
                )

            # 4. Play the audio on the agent channel via ARI
            playback_result = await self._ari.play_media(channel_id, media_uri)
            if playback_result is None:
                logger.error(
                    "Failed to start whisper playback on channel %s",
                    channel_id,
                )
                return False

            playback_id = playback_result.get("id", "")

            # 5. Block until PlaybackFinished using an asyncio.Future
            loop = asyncio.get_running_loop()
            finished_future: asyncio.Future[bool] = loop.create_future()

            async def _on_playback_finished(event: Dict[str, Any]) -> None:
                """Handle PlaybackFinished for our specific playback."""
                pb = event.get("playback", {})
                if pb.get("id") == playback_id:
                    if not finished_future.done():
                        finished_future.set_result(True)

            # Register the event handler
            self._ari.register_event_handler(
                "PlaybackFinished", _on_playback_finished
            )

            try:
                # Wait for playback to finish (timeout after 30s as safety)
                result = await asyncio.wait_for(finished_future, timeout=30.0)
                logger.info(
                    "Whisper playback finished on channel %s (playback=%s)",
                    channel_id, playback_id,
                )
                return result
            except asyncio.TimeoutError:
                logger.warning(
                    "Whisper playback timed out on channel %s (playback=%s)",
                    channel_id, playback_id,
                )
                # Try to stop the playback gracefully
                await self._ari.stop_playback(playback_id)
                return False
            finally:
                # Always unregister the handler
                self._ari.unregister_event_handler(
                    "PlaybackFinished", _on_playback_finished
                )

        except Exception:
            logger.exception(
                "Error playing whisper on channel %s", channel_id
            )
            return False

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _render_template(
        self, template_id: str, context: WhisperContext
    ) -> str:
        """Render a whisper template with variable substitution.

        Replaces ``{campaign_name}``, ``{caller_number}``, etc. in the
        template text with values from *context*.  If a context field is
        ``None``, the placeholder is replaced with ``"unknown"``.

        Parameters
        ----------
        template_id : str
            Identifier of the whisper template to render.  Falls back to
            ``"default"`` if not found.
        context : WhisperContext
            Data used for placeholder substitution.

        Returns
        -------
        str
            The rendered whisper text.

        Requirements: 23.5
        """
        template_text = DEFAULT_WHISPER_TEMPLATES.get(
            template_id,
            DEFAULT_WHISPER_TEMPLATES["default"],
        )

        # Build substitution dict from context fields, replacing None
        # with "unknown" so placeholders always resolve.
        ctx_dict = asdict(context)
        substitutions = {
            k: (str(v) if v is not None else "unknown")
            for k, v in ctx_dict.items()
        }

        try:
            rendered = template_text.format(**substitutions)
        except KeyError as exc:
            logger.warning(
                "Missing placeholder %s in whisper template '%s', "
                "falling back to default",
                exc, template_id,
            )
            rendered = DEFAULT_WHISPER_TEMPLATES["default"].format(
                **substitutions
            )

        return rendered

    async def _generate_whisper_audio(self, text: str) -> Optional[str]:
        """Generate whisper audio via TTS or fall back to a pre-recorded file.

        If a ``TTSScriptBuilder`` is available, generates audio using the
        piper backend with default settings, then deploys it to get an
        ARI media URI.  Returns ``None`` if TTS is unavailable or
        generation fails (the caller should use a pre-recorded fallback).

        Parameters
        ----------
        text : str
            The whisper text to synthesise.

        Returns
        -------
        str or None
            An ARI media URI (e.g. ``"sound:custom/whisper_abc123"``)
            on success, ``None`` on failure.

        Requirements: 23.5
        """
        if self._tts_builder is None:
            logger.debug("No TTS builder configured, skipping audio generation")
            return None

        try:
            from bot.tts.script_builder import TTSBackend, TTSConfig

            config = TTSConfig(
                backend=TTSBackend.PIPER,
                voice="en_US-lessac-medium",
                language="en-US",
            )

            audio_record = await self._tts_builder.generate_audio(text, config)
            if audio_record is None:
                logger.warning("TTS audio generation returned None")
                return None

            # Deploy the audio to get an ARI media URI
            media_uri = await self._tts_builder.deploy_audio(audio_record.audio_id)
            if media_uri is None:
                logger.warning(
                    "TTS audio deployment failed (audio_id=%s)",
                    audio_record.audio_id,
                )
                return None

            logger.info(
                "Whisper audio generated and deployed (uri=%s)", media_uri
            )
            return media_uri

        except Exception:
            logger.exception("Whisper audio generation failed")
            return None
