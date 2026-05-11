"""IVR (Interactive Voice Response) menu engine for ARI-based call flows.

Orchestrates IVR menus by playing audio prompts via ARI and collecting
DTMF input from callers through the DTMFHandler.  Supports multi-step
menus with configurable timeouts, retry limits, sub-menus, and action
mapping.

Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional

from bot.telephony.dtmf_handler import DTMFHandler
from bot.utils.ari_manager import ARIManager

logger = logging.getLogger(__name__)

# Default audio prompts
DEFAULT_INVALID_INPUT_AUDIO = "sound:invalid"
DEFAULT_GOODBYE_AUDIO = "sound:goodbye"


# ------------------------------------------------------------------
# Data classes
# ------------------------------------------------------------------


class IVROutcome(str, Enum):
    """Possible outcomes of an IVR session."""

    TRANSFER_TO_AGENT = "transfer_to_agent"
    SUB_MENU = "sub_menu"
    REPLAY = "replay"
    HANGUP = "hangup"
    TIMEOUT = "timeout"
    COMPLETED = "completed"


@dataclass
class IVRAction:
    """An action to execute when a caller presses a mapped DTMF digit.

    Attributes
    ----------
    action_type : str
        One of ``"transfer_to_agent"``, ``"sub_menu"``, ``"replay"``,
        or ``"hangup"``.
    target : str or None
        Optional target — e.g. a sub-menu ID or agent queue name.
    """

    action_type: str  # "transfer_to_agent", "sub_menu", "replay", "hangup"
    target: Optional[str] = None


@dataclass
class IVRMenuStep:
    """A single step in an IVR menu.

    Attributes
    ----------
    audio_file : str
        ARI media URI to play, e.g. ``"sound:welcome-message"``.
    valid_digits : dict
        Mapping of DTMF digit → :class:`IVRAction`.
    timeout_seconds : int
        Seconds to wait for DTMF input before retrying (default 10).
    max_retries : int
        Maximum number of retries on timeout before hanging up (default 3).
    invalid_input_audio : str
        ARI media URI played when the caller presses an unmapped digit.
    input_type : str
        Input collection method — ``"dtmf"`` (default) or ``"asr"``
        (future).  The IVREngine passes this through without hardcoding
        so the interface is extensible.  Requirements: 22.1, 22.2, 22.3.
    """

    audio_file: str
    valid_digits: Dict[str, IVRAction] = field(default_factory=dict)
    timeout_seconds: int = 10
    max_retries: int = 3
    invalid_input_audio: str = DEFAULT_INVALID_INPUT_AUDIO
    input_type: str = "dtmf"


@dataclass
class IVRResult:
    """Result of an IVR session for a channel.

    Attributes
    ----------
    outcome : IVROutcome
        The final outcome of the IVR interaction.
    digit_pressed : str or None
        The DTMF digit the caller pressed (if any).
    channel_id : str
        The ARI channel that participated in the IVR.
    """

    outcome: IVROutcome
    digit_pressed: Optional[str]
    channel_id: str


# ------------------------------------------------------------------
# IVR Engine
# ------------------------------------------------------------------


class IVREngine:
    """Orchestrate IVR menu playback and DTMF collection.

    Parameters
    ----------
    ari_manager : ARIManager
        Used to play audio and hang up channels.
    dtmf_handler : DTMFHandler
        Used to register/unregister per-channel DTMF callbacks.
    """

    def __init__(
        self, ari_manager: ARIManager, dtmf_handler: DTMFHandler
    ) -> None:
        self._ari = ari_manager
        self._dtmf = dtmf_handler
        self._menus: Dict[str, List[IVRMenuStep]] = {}

    # ------------------------------------------------------------------
    # Menu management
    # ------------------------------------------------------------------

    def define_menu(
        self, menu_id: str, steps: List[IVRMenuStep]
    ) -> None:
        """Store an IVR menu definition.

        Parameters
        ----------
        menu_id : str
            Unique identifier for the menu.
        steps : list of IVRMenuStep
            Ordered sequence of menu steps.
        """
        self._menus[menu_id] = list(steps)
        logger.info(
            "IVR menu '%s' defined with %d step(s)", menu_id, len(steps)
        )

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def start_ivr(
        self, channel_id: str, menu_id: str
    ) -> IVRResult:
        """Run an IVR menu on a channel.

        Iterates through each step of the menu, playing audio and
        collecting DTMF.  Returns an :class:`IVRResult` describing the
        final outcome.

        Parameters
        ----------
        channel_id : str
            The ARI channel to interact with.
        menu_id : str
            The menu definition to execute (must have been registered
            via :meth:`define_menu`).

        Returns
        -------
        IVRResult
            Outcome of the IVR session.
        """
        steps = self._menus.get(menu_id)
        if steps is None:
            logger.error("IVR menu '%s' not found", menu_id)
            return IVRResult(
                outcome=IVROutcome.HANGUP,
                digit_pressed=None,
                channel_id=channel_id,
            )

        logger.info(
            "Starting IVR menu '%s' on channel %s", menu_id, channel_id
        )

        for step_index, step in enumerate(steps):
            result = await self._execute_step(channel_id, step, step_index)

            if result.outcome == IVROutcome.SUB_MENU:
                # Recurse into the sub-menu
                sub_menu_id = (
                    step.valid_digits.get(result.digit_pressed or "", IVRAction(action_type="hangup")).target
                )
                if sub_menu_id and sub_menu_id in self._menus:
                    logger.info(
                        "Entering sub-menu '%s' on channel %s",
                        sub_menu_id,
                        channel_id,
                    )
                    return await self.start_ivr(channel_id, sub_menu_id)
                else:
                    logger.warning(
                        "Sub-menu '%s' not found; hanging up channel %s",
                        sub_menu_id,
                        channel_id,
                    )
                    await self._ari.hangup_channel(channel_id)
                    return IVRResult(
                        outcome=IVROutcome.HANGUP,
                        digit_pressed=result.digit_pressed,
                        channel_id=channel_id,
                    )

            if result.outcome == IVROutcome.REPLAY:
                # Replay is handled inside _execute_step via retry logic;
                # if we get here the step was replayed and we should
                # re-process the same step.  We use a while-loop inside
                # _execute_step instead, so this branch is a safety net.
                continue

            if result.outcome in (
                IVROutcome.TRANSFER_TO_AGENT,
                IVROutcome.HANGUP,
                IVROutcome.TIMEOUT,
            ):
                return result

        # All steps completed without a terminal action
        logger.info(
            "IVR menu '%s' completed all steps on channel %s",
            menu_id,
            channel_id,
        )
        return IVRResult(
            outcome=IVROutcome.COMPLETED,
            digit_pressed=None,
            channel_id=channel_id,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _execute_step(
        self,
        channel_id: str,
        step: IVRMenuStep,
        step_index: int,
    ) -> IVRResult:
        """Execute a single IVR menu step with retry logic.

        Plays the step's audio, waits for DTMF input, and handles
        timeout / invalid-digit retries.
        """
        retries = 0

        while retries <= step.max_retries:
            digit = await self._play_and_collect(channel_id, step)

            if digit is None:
                # Timeout — retry
                retries += 1
                if retries > step.max_retries:
                    logger.info(
                        "Max retries (%d) exceeded on channel %s step %d — "
                        "playing goodbye and hanging up",
                        step.max_retries,
                        channel_id,
                        step_index,
                    )
                    await self._ari.play_media(
                        channel_id, DEFAULT_GOODBYE_AUDIO
                    )
                    await self._ari.hangup_channel(channel_id)
                    return IVRResult(
                        outcome=IVROutcome.TIMEOUT,
                        digit_pressed=None,
                        channel_id=channel_id,
                    )
                logger.debug(
                    "Timeout on channel %s step %d — retry %d/%d",
                    channel_id,
                    step_index,
                    retries,
                    step.max_retries,
                )
                continue

            # We got a digit — check if it's valid for this step
            action = step.valid_digits.get(digit)

            if action is None:
                # Invalid digit — play invalid-input audio and retry
                logger.info(
                    "Invalid digit '%s' on channel %s step %d — "
                    "playing invalid-input audio",
                    digit,
                    channel_id,
                    step_index,
                )
                await self._ari.play_media(
                    channel_id, step.invalid_input_audio
                )
                # Do NOT increment retries for invalid input — just
                # loop back to replay the step prompt.
                continue

            # Valid digit — execute the mapped action
            logger.info(
                "Digit '%s' on channel %s step %d → action '%s'",
                digit,
                channel_id,
                step_index,
                action.action_type,
            )

            if action.action_type == "replay":
                # Replay the current step from the top
                continue

            if action.action_type == "hangup":
                await self._ari.play_media(
                    channel_id, DEFAULT_GOODBYE_AUDIO
                )
                await self._ari.hangup_channel(channel_id)
                return IVRResult(
                    outcome=IVROutcome.HANGUP,
                    digit_pressed=digit,
                    channel_id=channel_id,
                )

            if action.action_type == "transfer_to_agent":
                return IVRResult(
                    outcome=IVROutcome.TRANSFER_TO_AGENT,
                    digit_pressed=digit,
                    channel_id=channel_id,
                )

            if action.action_type == "sub_menu":
                return IVRResult(
                    outcome=IVROutcome.SUB_MENU,
                    digit_pressed=digit,
                    channel_id=channel_id,
                )

        # Should not reach here, but safety fallback
        return IVRResult(
            outcome=IVROutcome.TIMEOUT,
            digit_pressed=None,
            channel_id=channel_id,
        )

    async def _play_and_collect(
        self,
        channel_id: str,
        step: IVRMenuStep,
    ) -> Optional[str]:
        """Play the step's audio and wait for caller input.

        Registers a temporary DTMF callback on the channel, plays the
        audio via ARI, and waits up to ``step.timeout_seconds`` for
        input.  The ``step.input_type`` field is passed through so that
        future input methods (e.g. ``"asr"``) can be handled without
        interface changes.  Requirements: 22.1, 22.2, 22.3.

        Parameters
        ----------
        channel_id : str
            The ARI channel.
        step : IVRMenuStep
            The current menu step (provides audio_file, timeout, and
            input_type).

        Returns
        -------
        str or None
            The DTMF digit pressed (or ASR result in the future), or
            ``None`` on timeout.
        """
        if step.input_type != "dtmf":
            logger.warning(
                "Unsupported input_type '%s' on channel %s — "
                "falling back to dtmf",
                step.input_type,
                channel_id,
            )

        digit_future: asyncio.Future[str] = asyncio.get_event_loop().create_future()

        async def _on_digit(digit: str, ch_id: str) -> None:
            """DTMF callback — resolve the future with the pressed digit."""
            if not digit_future.done():
                digit_future.set_result(digit)

        # Register callback before playing audio so we don't miss early input
        self._dtmf.register_callback(channel_id, _on_digit)

        try:
            # Play the prompt audio
            await self._ari.play_media(channel_id, step.audio_file)

            # Wait for a digit within the configured timeout
            digit = await asyncio.wait_for(
                digit_future, timeout=step.timeout_seconds
            )
            return digit

        except asyncio.TimeoutError:
            logger.debug(
                "No DTMF received on channel %s within %d s",
                channel_id,
                step.timeout_seconds,
            )
            return None

        finally:
            # Always clean up the callback
            self._dtmf.unregister_callback(channel_id)
