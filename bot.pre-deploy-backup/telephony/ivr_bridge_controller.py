"""IVR-to-Agent Bridge Controller for agent-initiated IVR calls.

Orchestrates agent-initiated outbound calls that play a configurable IVR
script, capture DTMF input from the callee, and bridge the callee to the
agent.  Operates independently from :class:`Press1Dialer` using a
separate Stasis context (``ari-ivr-bridge``).

The flow:
1. Agent initiates call → originate outbound to target via ``ari-ivr-bridge``
2. Callee answers → StasisStart fires → IVREngine plays configured menu
3. Callee presses bridge digit → originate agent call
4. Agent answers → play whisper → PlaybackFinished → create bridge, add both
5. Send LiveControlPanel to agent via Telegram

Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 2.1, 2.2, 3.1, 3.2, 3.3,
              3.4, 18.2, 23.1, 23.7
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from bot.conference.manager import ConferenceManager
from bot.telephony.dialing import build_pjsip_endpoint, format_trunk_caller_id
from bot.telephony.dtmf_handler import DTMFHandler
from bot.telephony.ivr_engine import (
    IVRAction,
    IVREngine,
    IVRMenuStep,
    IVROutcome,
)
from bot.telephony.whisper_manager import WhisperContext, WhisperManager
from bot.tracking.call_tracker import ActiveCallRecord, CallTracker
from bot.utils.ari_manager import ARIManager

logger = logging.getLogger(__name__)

# Default IVR prompt when no config is provided (Req 2.2)
DEFAULT_AUDIO_PROMPT = "sound:ivr-bridge-prompt"
DEFAULT_BRIDGE_DIGIT = "1"
DEFAULT_TIMEOUT_SECONDS = 10
DEFAULT_MAX_RETRIES = 3


# ------------------------------------------------------------------
# Data classes
# ------------------------------------------------------------------


@dataclass
class IVRBridgeConfig:
    """Per-call IVR configuration for the IVR-to-Agent bridge flow.

    Attributes
    ----------
    audio_prompt : str
        ARI media URI for the IVR prompt played to the callee.
    bridge_digit : str
        DTMF digit that triggers bridging to the agent (default ``"1"``).
    additional_mappings : dict
        Extra DTMF digit → :class:`IVRAction` mappings beyond the
        bridge digit.
    timeout_seconds : int
        Seconds to wait for DTMF input before retrying (default 10).
    max_retries : int
        Maximum retry count on timeout before hanging up (default 3).
    input_type : str
        Input collection method — ``"dtmf"`` now, ``"asr"`` future
        (Req 22.1, 22.2, 22.3).
    whisper_template : str or None
        Optional whisper template ID for the agent prompt.

    Requirements: 2.1, 2.2, 22.1, 22.2
    """

    audio_prompt: str = DEFAULT_AUDIO_PROMPT
    bridge_digit: str = DEFAULT_BRIDGE_DIGIT
    additional_mappings: Dict[str, IVRAction] = field(default_factory=dict)
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_MAX_RETRIES
    input_type: str = "dtmf"
    whisper_template: Optional[str] = None


# ------------------------------------------------------------------
# Internal tracking for active IVR bridge calls
# ------------------------------------------------------------------


@dataclass
class _IVRBridgeCall:
    """Internal state for a single IVR bridge call in progress."""

    call_id: str
    target_number: str
    trunk: str
    caller_id: str
    agent_telegram_id: int
    agent_phone: str
    ivr_config: IVRBridgeConfig
    callee_channel_id: Optional[str] = None
    agent_channel_id: Optional[str] = None
    bridge_id: Optional[str] = None


# ------------------------------------------------------------------
# IVRBridgeController
# ------------------------------------------------------------------


class IVRBridgeController:
    """Orchestrate agent-initiated IVR-to-bridge calls.

    Uses a separate Stasis context (``ari-ivr-bridge``) to avoid
    conflicts with campaign (``ari-press1``) and direct call
    (``ari-conference``) contexts (Req 3.1).

    Parameters
    ----------
    ari_manager : ARIManager
        ARI client for call origination, bridge, and media operations.
    ivr_engine : IVREngine
        Reused IVR menu engine for prompt playback and DTMF collection
        (Req 3.3).
    dtmf_handler : DTMFHandler
        Reused DTMF handler (Req 3.3).
    conference_manager : ConferenceManager
        Reused conference bridge manager (Req 3.4).
    call_tracker : CallTracker
        Call tracking with CDR persistence.
    whisper_manager : WhisperManager
        Agent whisper prompt manager.
    bot : telegram.Bot or None
        Telegram Bot instance for sending control panels.
    """

    def __init__(
        self,
        ari_manager: ARIManager,
        ivr_engine: IVREngine,
        dtmf_handler: DTMFHandler,
        conference_manager: ConferenceManager,
        call_tracker: CallTracker,
        whisper_manager: WhisperManager,
        bot: Optional[Any] = None,
    ) -> None:
        self._ari = ari_manager
        self._ivr = ivr_engine
        self._dtmf = dtmf_handler
        self._conference = conference_manager
        self._tracker = call_tracker
        self._whisper = whisper_manager
        self._bot = bot

        # call_id → _IVRBridgeCall for active IVR bridge calls
        self._active_calls: Dict[str, _IVRBridgeCall] = {}

        # channel_id → call_id for quick lookup on StasisStart
        self._channel_to_call: Dict[str, str] = {}

        # Register for StasisStart events filtered to ari-ivr-bridge
        self._ari.register_event_handler(
            "StasisStart", self.handle_stasis_start
        )

        logger.info("IVRBridgeController initialised")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def initiate_ivr_bridge(
        self,
        target_number: str,
        trunk: str,
        caller_id: str,
        agent_telegram_id: int,
        agent_phone: str,
        ivr_config: Optional[IVRBridgeConfig] = None,
    ) -> Dict[str, Any]:
        """Originate an outbound IVR-to-bridge call.

        Dials the target number via the configured trunk using the
        ``ari-ivr-bridge`` Stasis context.  The call is tracked in
        :class:`CallTracker` with ``call_type="ivr_bridge"`` (Req 3.2).

        Parameters
        ----------
        target_number : str
            Phone number to dial.
        trunk : str
            PJSIP trunk name for the outbound leg.
        caller_id : str
            Outbound caller ID presented to the target.
        agent_telegram_id : int
            Telegram user ID of the initiating agent.
        agent_phone : str
            Agent's phone number / extension for the agent leg.
        ivr_config : IVRBridgeConfig or None
            Per-call IVR configuration.  When ``None``, defaults are
            used (Req 2.2).

        Returns
        -------
        dict
            ``{"success": bool, "call_id": str, "message": str}``

        Requirements: 1.1, 3.2, 18.2
        """
        config = ivr_config or IVRBridgeConfig()
        call_id = str(uuid.uuid4())

        # Define the IVR menu for this call
        menu_id = f"ivr_bridge_{call_id}"
        valid_digits: Dict[str, IVRAction] = {
            config.bridge_digit: IVRAction(
                action_type="transfer_to_agent",
                target=call_id,
            ),
        }
        # Merge additional mappings
        valid_digits.update(config.additional_mappings)

        self._ivr.define_menu(
            menu_id,
            [
                IVRMenuStep(
                    audio_file=config.audio_prompt,
                    valid_digits=valid_digits,
                    timeout_seconds=config.timeout_seconds,
                    max_retries=config.max_retries,
                    input_type=config.input_type,
                ),
            ],
        )

        # Originate the outbound call to the target (Req 1.1, 18.2)
        endpoint = build_pjsip_endpoint(target_number, trunk)
        provider_caller_id = format_trunk_caller_id(caller_id, trunk)
        callee_channel_id = await self._ari.originate_call(
            endpoint=endpoint,
            extension="start",
            context="ari-ivr-bridge",
            variables={
                "IVR_CALL_ID": call_id,
            },
            caller_id=provider_caller_id,
        )

        if callee_channel_id is None:
            logger.error(
                "Failed to originate IVR bridge call to %s via %s",
                target_number,
                trunk,
            )
            return {
                "success": False,
                "call_id": call_id,
                "message": f"Failed to originate call to {target_number}",
            }

        # Track the call internally
        bridge_call = _IVRBridgeCall(
            call_id=call_id,
            target_number=target_number,
            trunk=trunk,
            caller_id=caller_id,
            agent_telegram_id=agent_telegram_id,
            agent_phone=agent_phone,
            ivr_config=config,
            callee_channel_id=callee_channel_id,
        )
        self._active_calls[call_id] = bridge_call
        self._channel_to_call[callee_channel_id] = call_id

        # Register in CallTracker with call_type="ivr_bridge" (Req 3.2)
        record = ActiveCallRecord(
            call_id=call_id,
            agent_telegram_id=agent_telegram_id,
            agent_phone=agent_phone,
            target_phone=target_number,
            trunk=trunk,
            caller_id_used=caller_id,
            status="ringing",
        )
        try:
            await self._tracker.register_call(record)
        except ValueError:
            logger.warning(
                "Call %s already registered in tracker", call_id
            )

        logger.info(
            "IVR bridge call initiated: call_id=%s target=%s trunk=%s "
            "agent=%d channel=%s",
            call_id,
            target_number,
            trunk,
            agent_telegram_id,
            callee_channel_id,
        )

        return {
            "success": True,
            "call_id": call_id,
            "message": f"IVR bridge call initiated to {target_number}",
        }

    async def handle_stasis_start(self, event: Dict[str, Any]) -> None:
        """Handle StasisStart events for the ``ari-ivr-bridge`` context.

        Determines whether the incoming channel is a callee leg or an
        agent leg by inspecting the Stasis args, then routes accordingly.

        - Callee leg (``ivr_bridge``): hand to IVREngine, on
          TRANSFER_TO_AGENT → call ``_bridge_callee_to_agent``
        - Agent leg (``ivr_bridge_agent``): store channel ID for bridging

        Parameters
        ----------
        event : dict
            The raw ARI StasisStart event payload.

        Requirements: 1.2, 1.3, 1.5, 1.6
        """
        args = event.get("args", [])
        if not args:
            return

        # Filter: only handle events for ari-ivr-bridge context
        # Stasis args format: [call_id, "ivr_bridge"] or [call_id, "ivr_bridge_agent"]
        if len(args) < 2:
            return

        call_id = args[0]
        channel_type = args[1]

        if channel_type not in ("ivr_bridge", "ivr_bridge_agent"):
            return  # Not our context

        channel_data = event.get("channel", {})
        channel_id = channel_data.get("id", "")

        if not channel_id:
            logger.warning(
                "StasisStart event missing channel ID for call %s", call_id
            )
            return

        bridge_call = self._active_calls.get(call_id)
        if bridge_call is None:
            logger.warning(
                "StasisStart for unknown IVR bridge call_id=%s", call_id
            )
            return

        if channel_type == "ivr_bridge":
            # Callee leg — run IVR
            logger.info(
                "StasisStart: callee channel %s for call %s — starting IVR",
                channel_id,
                call_id,
            )
            bridge_call.callee_channel_id = channel_id
            self._channel_to_call[channel_id] = call_id

            # Update tracker status
            try:
                await self._tracker.update_status(call_id, "connected")
            except KeyError:
                pass

            # Run the IVR menu (Req 1.2)
            menu_id = f"ivr_bridge_{call_id}"
            ivr_result = await self._ivr.start_ivr(channel_id, menu_id)

            if ivr_result.outcome == IVROutcome.TRANSFER_TO_AGENT:
                # Callee pressed bridge digit → bridge to agent (Req 1.3)
                logger.info(
                    "Call %s: callee pressed '%s' — bridging to agent",
                    call_id,
                    ivr_result.digit_pressed,
                )
                await self._bridge_callee_to_agent(
                    callee_channel_id=channel_id,
                    agent_telegram_id=bridge_call.agent_telegram_id,
                    agent_phone=bridge_call.agent_phone,
                    trunk=bridge_call.trunk,
                    call_id=call_id,
                    ivr_config=bridge_call.ivr_config,
                )

            elif ivr_result.outcome == IVROutcome.TIMEOUT:
                # Callee didn't respond — IVREngine already played goodbye
                # and hung up (Req 1.5)
                logger.info(
                    "Call %s: IVR timed out — callee did not respond",
                    call_id,
                )
                # Notify agent via Telegram
                if self._bot and bridge_call.agent_telegram_id:
                    try:
                        await self._bot.send_message(
                            chat_id=bridge_call.agent_telegram_id,
                            text=(
                                f"📞 IVR Bridge Call\n\n"
                                f"Call to {bridge_call.target_number} was not "
                                f"bridged — callee did not respond within the "
                                f"timeout and retry limit."
                            ),
                        )
                    except Exception:
                        logger.exception(
                            "Failed to notify agent %d about timeout",
                            bridge_call.agent_telegram_id,
                        )
                await self._end_call(call_id, "no-answer")

            elif ivr_result.outcome == IVROutcome.HANGUP:
                # Callee hung up or pressed unmapped digit leading to hangup
                logger.info(
                    "Call %s: callee hung up during IVR", call_id
                )
                await self._end_call(call_id, "no-answer")

            else:
                # IVR completed without terminal action
                logger.info(
                    "Call %s: IVR completed with outcome %s",
                    call_id,
                    ivr_result.outcome.value,
                )
                await self._ari.hangup_channel(channel_id)
                await self._end_call(call_id, "no-answer")

        elif channel_type == "ivr_bridge_agent":
            # Agent leg — store channel for bridging
            logger.info(
                "StasisStart: agent channel %s for call %s",
                channel_id,
                call_id,
            )
            bridge_call.agent_channel_id = channel_id
            self._channel_to_call[channel_id] = call_id

    async def _bridge_callee_to_agent(
        self,
        callee_channel_id: str,
        agent_telegram_id: int,
        agent_phone: str,
        trunk: str,
        call_id: str,
        ivr_config: IVRBridgeConfig,
    ) -> None:
        """Originate agent call, play whisper, then bridge both channels.

        1. Originate call to agent via ``ari-ivr-bridge`` agent extension
        2. Play whisper to agent channel via WhisperManager (Req 23.1)
        3. After PlaybackFinished: create conference bridge, add callee
           and agent channels (Req 23.7)
        4. Send LiveControlPanel to agent via Telegram (Req 1.4)

        Parameters
        ----------
        callee_channel_id : str
            The callee's ARI channel (already in Stasis).
        agent_telegram_id : int
            Telegram user ID of the agent.
        agent_phone : str
            Agent's phone number / extension.
        trunk : str
            PJSIP trunk for the agent leg.
        call_id : str
            Unique call identifier.
        ivr_config : IVRBridgeConfig
            The IVR configuration for this call.

        Requirements: 1.3, 1.4, 23.1, 23.7
        """
        bridge_call = self._active_calls.get(call_id)
        if bridge_call is None:
            logger.error(
                "Cannot bridge — call %s not found in active calls", call_id
            )
            return

        # Originate call to agent via ari-ivr-bridge agent extension
        agent_endpoint = build_pjsip_endpoint(agent_phone, trunk)
        agent_channel_id = await self._ari.originate_call(
            endpoint=agent_endpoint,
            extension="agent",
            context="ari-ivr-bridge",
            variables={
                "IVR_CALL_ID": call_id,
            },
        )

        if agent_channel_id is None:
            logger.error(
                "Call %s: failed to originate agent call to %s",
                call_id,
                agent_phone,
            )
            # Notify agent and clean up
            if self._bot:
                try:
                    await self._bot.send_message(
                        chat_id=agent_telegram_id,
                        text=(
                            f"📞 IVR Bridge Call\n\n"
                            f"Failed to connect you to the call with "
                            f"{bridge_call.target_number}. "
                            f"Could not originate agent leg."
                        ),
                    )
                except Exception:
                    logger.exception(
                        "Failed to notify agent %d about origination failure",
                        agent_telegram_id,
                    )
            await self._ari.hangup_channel(callee_channel_id)
            await self._end_call(call_id, "failed")
            return

        bridge_call.agent_channel_id = agent_channel_id
        self._channel_to_call[agent_channel_id] = call_id

        # Play whisper to agent channel before bridging (Req 23.1, 23.6)
        whisper_context = WhisperContext(
            caller_number=bridge_call.target_number,
            campaign_name=None,
            lead_name=None,
        )
        whisper_played = await self._whisper.play_whisper(
            channel_id=agent_channel_id,
            context=whisper_context,
            template_id=ivr_config.whisper_template,
        )

        if not whisper_played:
            logger.warning(
                "Call %s: whisper playback failed — proceeding to bridge",
                call_id,
            )

        # Create conference bridge and add both channels (Req 23.7)
        conference = await self._conference.create_conference(
            agent_number=agent_phone
        )

        if conference is None:
            logger.error(
                "Call %s: failed to create conference bridge", call_id
            )
            await self._ari.hangup_channel(callee_channel_id)
            await self._ari.hangup_channel(agent_channel_id)
            await self._end_call(call_id, "failed")
            return

        bridge_call.bridge_id = conference.bridge_id

        # Add callee channel to bridge
        callee_added = await self._conference.add_participant(
            conference.bridge_id, callee_channel_id, "target"
        )
        if not callee_added:
            logger.error(
                "Call %s: failed to add callee channel %s to bridge %s",
                call_id,
                callee_channel_id,
                conference.bridge_id,
            )
            await self._ari.hangup_channel(callee_channel_id)
            await self._ari.hangup_channel(agent_channel_id)
            await self._conference.end_conference(conference.bridge_id)
            await self._end_call(call_id, "failed")
            return

        # Add agent channel to bridge
        agent_added = await self._conference.add_participant(
            conference.bridge_id, agent_channel_id, "agent"
        )
        if not agent_added:
            logger.error(
                "Call %s: failed to add agent channel %s to bridge %s",
                call_id,
                agent_channel_id,
                conference.bridge_id,
            )
            await self._ari.hangup_channel(callee_channel_id)
            await self._ari.hangup_channel(agent_channel_id)
            await self._conference.end_conference(conference.bridge_id)
            await self._end_call(call_id, "failed")
            return

        # Update tracker status to connected
        try:
            await self._tracker.update_status(call_id, "connected")
        except KeyError:
            pass

        logger.info(
            "Call %s: callee %s and agent %s bridged on %s",
            call_id,
            callee_channel_id,
            agent_channel_id,
            conference.bridge_id,
        )

        # Send LiveControlPanel to agent via Telegram (Req 1.4)
        if self._bot:
            try:
                from bot.handlers.callbacks import LiveControlPanel

                await LiveControlPanel.send_panel(
                    chat_id=agent_telegram_id,
                    call_id=call_id,
                    bot=self._bot,
                )
            except Exception:
                logger.exception(
                    "Call %s: failed to send LiveControlPanel to agent %d",
                    call_id,
                    agent_telegram_id,
                )

    async def cleanup_call(self, call_id: str) -> None:
        """Tear down bridge and hang up all channels for an IVR bridge call.

        Destroys the conference bridge, hangs up callee and agent
        channels, and ends the call in :class:`CallTracker` with the
        appropriate disposition.

        Parameters
        ----------
        call_id : str
            Identifier of the IVR bridge call to clean up.

        Requirements: 1.5
        """
        bridge_call = self._active_calls.get(call_id)
        if bridge_call is None:
            logger.warning(
                "cleanup_call: call %s not found in active calls", call_id
            )
            return

        logger.info("Cleaning up IVR bridge call %s", call_id)

        # Destroy the conference bridge
        if bridge_call.bridge_id:
            try:
                await self._conference.end_conference(bridge_call.bridge_id)
            except Exception:
                logger.exception(
                    "Call %s: error destroying bridge %s",
                    call_id,
                    bridge_call.bridge_id,
                )

        # Hang up callee channel
        if bridge_call.callee_channel_id:
            try:
                await self._ari.hangup_channel(bridge_call.callee_channel_id)
            except Exception:
                logger.exception(
                    "Call %s: error hanging up callee channel %s",
                    call_id,
                    bridge_call.callee_channel_id,
                )

        # Hang up agent channel
        if bridge_call.agent_channel_id:
            try:
                await self._ari.hangup_channel(bridge_call.agent_channel_id)
            except Exception:
                logger.exception(
                    "Call %s: error hanging up agent channel %s",
                    call_id,
                    bridge_call.agent_channel_id,
                )

        # End call in tracker
        await self._end_call(call_id, "answered")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _end_call(self, call_id: str, disposition: str) -> None:
        """Remove call from internal tracking and end in CallTracker.

        Parameters
        ----------
        call_id : str
            The call to end.
        disposition : str
            Final call outcome for the CDR.
        """
        bridge_call = self._active_calls.pop(call_id, None)
        if bridge_call is not None:
            # Clean up channel-to-call mappings
            if bridge_call.callee_channel_id:
                self._channel_to_call.pop(
                    bridge_call.callee_channel_id, None
                )
            if bridge_call.agent_channel_id:
                self._channel_to_call.pop(
                    bridge_call.agent_channel_id, None
                )

        # End in CallTracker
        try:
            await self._tracker.end_call(call_id, disposition)
        except KeyError:
            logger.debug(
                "Call %s not found in tracker (may already be ended)",
                call_id,
            )
        except Exception:
            logger.exception(
                "Failed to end call %s in tracker", call_id
            )
