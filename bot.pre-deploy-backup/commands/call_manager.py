"""
Call orchestration manager for Trial Call Center Bot.

Coordinates the full call lifecycle: failover-aware trunk selection,
call origination via AMI, ARI Stasis event handling (StasisStart /
StasisEnd), call tracking, per-agent call state, automatic recording,
and the live control panel.

Requirements: 1.4, 2.1, 8.2, 9.1, 14.1, 15.1, 16.4
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, Optional

if TYPE_CHECKING:
    from panoramisk import Manager as AMIManager

from ..conference.manager import ConferenceManager
from ..handlers.callbacks import LiveControlPanel, clear_panel_state
from ..routing.failover_manager import RouteFailoverManager
from ..telephony.dialing import build_pjsip_endpoint, format_trunk_caller_id
from ..telephony.recording_manager import RecordingManager
from ..tracking.call_state_manager import CallState, CallStateManager
from ..tracking.call_tracker import ActiveCallRecord, CallTracker
from ..utils.ari_manager import ARIManager

logger = logging.getLogger(__name__)


def _ami_value(message: Any, key: str, default: Any = "") -> Any:
    """Read a field from either a dict or a panoramisk Message."""
    if isinstance(message, dict):
        return message.get(key, default)

    value = getattr(message, key, default)
    if value != default:
        return value

    getter = getattr(message, "get", None)
    if callable(getter):
        try:
            return getter(key, default)
        except Exception:
            return default

    return default


def _ami_originate_failure(response: Any) -> Optional[str]:
    """Return a human-readable AMI originate failure, if present."""
    events = response if isinstance(response, list) else [response]
    for event in events:
        response_value = str(_ami_value(event, "Response", "")).lower()
        event_name = str(_ami_value(event, "Event", "")).lower()

        if response_value == "error":
            return str(_ami_value(event, "Message", "Unknown AMI error"))

        if event_name == "originateresponse" and response_value == "failure":
            channel = _ami_value(event, "Channel", "unknown channel")
            reason = _ami_value(event, "Reason", "unknown")
            return f"Originate failed for {channel} (reason={reason})"

    return None


class CallManager:
    """Orchestrates the full outbound call lifecycle.

    Parameters
    ----------
    ami_manager : AMIManager
        panoramisk AMI client for call origination.
    ari_manager : ARIManager
        ARI client for Stasis events and channel/bridge operations.
    conference_manager : ConferenceManager
        Manages ARI mixing bridges.
    call_tracker : CallTracker
        Real-time active-call registry with CDR persistence.
    call_state_manager : CallStateManager
        Per-agent call state (async-safe).
    failover_manager : RouteFailoverManager
        Trunk failover chain selection.
    recording_manager : RecordingManager
        Call recording lifecycle manager.
    bot : optional
        Telegram Bot instance — injected after construction so the
        ``LiveControlPanel`` can send messages to agents.
    """

    def __init__(
        self,
        ami_manager: AMIManager,
        ari_manager: ARIManager,
        conference_manager: ConferenceManager | None = None,
        call_tracker: CallTracker | None = None,
        call_state_manager: CallStateManager | None = None,
        failover_manager: RouteFailoverManager | None = None,
        recording_manager: RecordingManager | None = None,
        bot: Any = None,
    ) -> None:
        self.ami = ami_manager
        self.ari = ari_manager
        self.conference_manager = (
            conference_manager
            if conference_manager is not None
            else ConferenceManager(ari_manager)
        )
        self.call_tracker = call_tracker
        self.call_state_manager = call_state_manager
        self.failover_manager = failover_manager
        self.recording_manager = recording_manager
        self.bot = bot

        # Legacy in-memory store kept for backward compatibility with
        # code that hasn't migrated to CallTracker / CallStateManager.
        self.active_calls: Dict[str, Dict] = {}

        # call_id -> recording_id for in-flight recordings
        self._active_recordings: Dict[str, str] = {}

        # call_id -> agent telegram_id (for sending the live panel)
        self._call_agents: Dict[str, int] = {}

        # Register ARI Stasis event handlers
        self.ari.register_event_handler("StasisStart", self._on_stasis_start)
        self.ari.register_event_handler("StasisEnd", self._on_stasis_end)

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    def set_bot(self, bot: Any) -> None:
        """Inject the Telegram Bot instance after construction."""
        self.bot = bot

    # ------------------------------------------------------------------
    # Call initiation (Req 1.4, 2.1, 8.2, 16.4)
    # ------------------------------------------------------------------

    async def initiate_call(
        self,
        agent_number: str,
        target_number: str,
        trunk: str,
        caller_id: str,
        caller_id_name: str = "",
        agent_telegram_id: int = 0,
    ) -> Dict[str, Any]:
        """Initiate a new outbound call with failover-aware trunk selection.

        Parameters
        ----------
        agent_number : str
            Agent's phone number / extension.
        target_number : str
            Destination phone number.
        trunk : str
            Primary PJSIP trunk name.
        caller_id : str
            Outbound caller ID number to present.
        caller_id_name : str
            Display name for caller ID (e.g. "Chase Bank ATM").
            Falls back to caller_id if empty.
        agent_telegram_id : int
            Telegram user ID of the agent (used for tracking and the
            live control panel).

        Returns
        -------
        dict
            ``{"success": True/False, "call_id": ..., "message": ...}``
        """
        try:
            # --- Failover-aware trunk selection (Req 16.4) ---
            selected_trunk = trunk
            if self.failover_manager is not None:
                available = self.failover_manager.get_available_trunk(trunk)
                if available is None:
                    logger.error(
                        "All trunks unavailable for primary '%s'", trunk
                    )
                    return {
                        "success": False,
                        "message": (
                            "No routes available — all trunks in the "
                            "failover chain are down."
                        ),
                    }
                selected_trunk = available

            # --- Create conference bridge ---
            conference = await self.conference_manager.create_conference(
                agent_number
            )
            if not conference:
                return {
                    "success": False,
                    "message": "Failed to create conference bridge.",
                }

            call_id = conference.bridge_id

            # --- Register with CallTracker (Req 8.2) ---
            if self.call_tracker is not None:
                record = ActiveCallRecord(
                    call_id=call_id,
                    agent_telegram_id=agent_telegram_id,
                    agent_phone=agent_number,
                    target_phone=target_number,
                    trunk=selected_trunk,
                    caller_id_used=caller_id,
                    status="ringing",
                    start_time=datetime.now(timezone.utc),
                    bridge_id=call_id,
                )
                await self.call_tracker.register_call(record)

            # --- Register with CallStateManager (Req 2.1) ---
            if self.call_state_manager is not None and agent_telegram_id:
                state = CallState(
                    call_id=call_id,
                    status="ringing",
                    agent_channel_id="",  # populated on StasisStart
                    target_channel_id="",  # populated on StasisStart
                    bridge_id=call_id,
                    start_time=datetime.now(timezone.utc),
                    trunk=selected_trunk,
                )
                await self.call_state_manager.set_state(
                    agent_telegram_id, state
                )

            # --- Store local metadata ---
            self.active_calls[call_id] = {
                "agent_number": agent_number,
                "target_number": target_number,
                "conference_id": call_id,
                "status": "initiating",
                "trunk": selected_trunk,
                "caller_id": caller_id,
                "caller_id_name": caller_id_name,
                "agent_telegram_id": agent_telegram_id,
            }
            self._call_agents[call_id] = agent_telegram_id

            # --- Originate agent leg via AMI ---
            # Agent should see the OUTBOUND caller ID (spoofed number)
            provider_caller_id = format_trunk_caller_id(
                caller_id, selected_trunk
            )
            display_name = caller_id_name or provider_caller_id
            variables = {
                "CONF_ID": call_id,
                "TARGET": target_number,
                "CALLER_ID": provider_caller_id,
            }

            logger.info(
                "Sending AMI Originate: agent=%s trunk=%s call_id=%s",
                agent_number,
                selected_trunk,
                call_id,
            )

            response = await self.ami.send_action(
                {
                    "Action": "Originate",
                    "Channel": build_pjsip_endpoint(
                        agent_number, selected_trunk
                    ),
                    "Context": "ari-conference",
                    "Exten": "start",
                    "Priority": 1,
                    "Callerid": f'"{display_name}" <{provider_caller_id}>',
                    "Async": "true",
                    "Variable": ",".join(
                        f"{k}={v}" for k, v in variables.items()
                    ),
                    "Timeout": 30000,
                }
            )

            logger.info("AMI Originate response: %s", response)

            failure = _ami_originate_failure(response)
            if failure:
                logger.error("AMI Originate failed: %s", failure)
                await self.cleanup_call(call_id)
                return {"success": False, "message": failure}

            logger.info(
                "Call initiated: call_id=%s agent=%s target=%s trunk=%s",
                call_id,
                agent_number,
                target_number,
                selected_trunk,
            )
            return {
                "success": True,
                "call_id": call_id,
                "message": "Call initiated",
            }

        except Exception as exc:
            logger.error("Error initiating call: %s", exc, exc_info=True)
            if "call_id" in locals():
                await self.cleanup_call(call_id)
            return {"success": False, "message": str(exc)}

    # ------------------------------------------------------------------
    # ARI Stasis event handlers
    # ------------------------------------------------------------------

    async def _on_stasis_start(self, event: Dict[str, Any]) -> None:
        """Handle StasisStart — a channel entered the Stasis application.

        Determines whether the channel is the agent or target leg and
        adds it to the conference bridge.  When both legs are present
        the call is marked *connected*, recording starts, and the live
        control panel is sent to the agent.
        """
        channel = event.get("channel", {})
        channel_id = channel.get("id", "")
        args = event.get("args", [])

        # Extract conf_id and channel_type from Stasis args
        # Expected args: ["conf_id", "channel_type"]
        conf_id = args[0] if len(args) > 0 else ""
        channel_type = args[1] if len(args) > 1 else ""

        if not conf_id:
            # Try to extract from channel variables
            channel_vars = channel.get("channelvars", {})
            conf_id = channel_vars.get("CONF_ID", "")
            channel_type = channel_vars.get("CHANNEL_TYPE", "agent")

        if not conf_id:
            logger.warning(
                "StasisStart with no conf_id — channel %s ignored",
                channel_id,
            )
            return

        call_info = self.active_calls.get(conf_id)
        if call_info is None:
            logger.warning(
                "StasisStart for unknown conf_id %s (channel %s)",
                conf_id,
                channel_id,
            )
            return

        # Add channel to conference bridge
        success = await self.conference_manager.add_participant(
            conf_id, channel_id, channel_type
        )
        if not success:
            logger.error(
                "Failed to add %s channel %s to conference %s",
                channel_type,
                channel_id,
                conf_id,
            )
            return

        if channel_type in {"agent", "target"}:
            call_info[f"{channel_type}_channel_id"] = channel_id

        agent_telegram_id = call_info.get("agent_telegram_id", 0)

        # --- Update CallStateManager with channel IDs ---
        if self.call_state_manager is not None and agent_telegram_id:
            current = await self.call_state_manager.get_state(
                agent_telegram_id
            )
            if current is not None and current.call_id == conf_id:
                if channel_type == "agent":
                    current.agent_channel_id = channel_id
                elif channel_type == "target":
                    current.target_channel_id = channel_id
                await self.call_state_manager.set_state(
                    agent_telegram_id, current
                )

        # --- If agent leg just joined, originate the target leg ---
        if channel_type == "agent":
            # Target should see the OUTBOUND caller ID
            provider_caller_id = format_trunk_caller_id(
                call_info.get("caller_id", ""),
                call_info.get("trunk", ""),
            )
            display_name = call_info.get("caller_id_name", provider_caller_id)
            target_channel = await self.ari.originate_call(
                endpoint=build_pjsip_endpoint(
                    call_info["target_number"],
                    call_info.get("trunk", ""),
                ),
                variables={
                    "CONF_ID": conf_id,
                    "CHANNEL_TYPE": "target",
                },
                app_args=f"{conf_id},target",
                caller_id=provider_caller_id,
                caller_id_name=display_name,
            )
            if not target_channel:
                logger.error(
                    "Failed to dial target %s for call %s",
                    call_info["target_number"],
                    conf_id,
                )
            return

        # --- Both parties in bridge → call connected ---
        conference = self.conference_manager.active_conferences.get(conf_id)
        if (
            conference is not None
            and conference.agent_channel
            and conference.target_channel
        ):
            await self._on_call_connected(conf_id, call_info)

    async def _on_stasis_end(self, event: Dict[str, Any]) -> None:
        """Handle StasisEnd — a channel left the Stasis application.

        When a channel leaves, it is removed from the conference.  If
        the conference becomes empty the call is cleaned up.
        """
        channel = event.get("channel", {})
        channel_id = channel.get("id", "")

        # Find which conference this channel belongs to
        conf_id = self._find_conference_for_channel(channel_id)
        if conf_id is None:
            logger.debug(
                "StasisEnd for channel %s — no matching conference",
                channel_id,
            )
            return

        conference = self.conference_manager.active_conferences.get(conf_id)
        participant_type = "participant"
        if conference is not None:
            if channel_id == conference.agent_channel:
                participant_type = "agent"
                conference.agent_channel = None
            elif channel_id == conference.target_channel:
                participant_type = "target"
                conference.target_channel = None

            if channel_id in conference.participants:
                conference.participants.remove(channel_id)

            conference.status = (
                "ended" if not conference.participants else "connecting"
            )

        logger.info(
            "%s channel %s left call %s",
            participant_type,
            channel_id,
            conf_id,
        )

        if participant_type in {"agent", "target"}:
            await self.cleanup_call(conf_id)
            return

        if conference is None or not conference.participants:
            await self.cleanup_call(conf_id)

    # ------------------------------------------------------------------
    # Call-connected hook (Req 9.1, 15.1)
    # ------------------------------------------------------------------

    async def _on_call_connected(
        self, call_id: str, call_info: Dict[str, Any]
    ) -> None:
        """Invoked when both agent and target are in the bridge.

        - Updates call status to *connected* in tracker and state manager.
        - Starts recording via RecordingManager.
        - Sends the LiveControlPanel to the agent.
        """
        agent_telegram_id = call_info.get("agent_telegram_id", 0)

        # --- Update CallTracker status (Req 8.2) ---
        if self.call_tracker is not None:
            try:
                await self.call_tracker.update_status(call_id, "connected")
            except KeyError:
                logger.warning(
                    "CallTracker has no record for call %s", call_id
                )

        # --- Update CallStateManager status ---
        if self.call_state_manager is not None and agent_telegram_id:
            current = await self.call_state_manager.get_state(
                agent_telegram_id
            )
            if current is not None and current.call_id == call_id:
                current.status = "connected"
                await self.call_state_manager.set_state(
                    agent_telegram_id, current
                )

        # --- Auto-start recording (Req 15.1) ---
        if self.recording_manager is not None:
            try:
                recording_id = await self.recording_manager.start_recording(
                    bridge_id=call_id,
                    call_id=call_id,
                    agent_telegram_id=agent_telegram_id,
                )
                if recording_id:
                    self._active_recordings[call_id] = recording_id
                    logger.info(
                        "Recording started for call %s (rec=%s)",
                        call_id,
                        recording_id,
                    )
            except Exception as exc:
                logger.error(
                    "Failed to start recording for call %s: %s",
                    call_id,
                    exc,
                )

        # --- Send LiveControlPanel to agent (Req 9.1) ---
        if self.bot is not None and agent_telegram_id:
            try:
                panel_message = await LiveControlPanel.send_panel(
                    chat_id=agent_telegram_id,
                    call_id=call_id,
                    bot=self.bot,
                )
                call_info["panel_message_id"] = panel_message.message_id
            except Exception as exc:
                logger.error(
                    "Failed to send LiveControlPanel for call %s: %s",
                    call_id,
                    exc,
                )

        call_info["status"] = "connected"
        logger.info("Call %s connected — recording and panel active", call_id)

    # ------------------------------------------------------------------
    # Call cleanup / end (Req 14.1, 15.1)
    # ------------------------------------------------------------------

    async def cleanup_call(self, call_id: str) -> None:
        """Clean up a call and all associated resources.

        - Stops recording and persists metadata.
        - Ends the call in CallTracker (persists CDR).
        - Removes per-agent state from CallStateManager.
        - Destroys the conference bridge.
        """
        call_info = self.active_calls.pop(call_id, None)
        agent_telegram_id = self._call_agents.pop(call_id, 0)

        channel_ids = set()
        if call_info:
            for key in ("agent_channel_id", "target_channel_id"):
                channel_id = call_info.get(key)
                if channel_id:
                    channel_ids.add(channel_id)

        conference = self.conference_manager.active_conferences.get(call_id)
        if conference is not None:
            channel_ids.update(conference.participants)

        for channel_id in channel_ids:
            try:
                await self.ari.hangup_channel(channel_id)
            except Exception as exc:
                logger.debug(
                    "Ignoring hangup failure for channel %s: %s",
                    channel_id,
                    exc,
                )

        # --- Stop recording (Req 15.1) ---
        recording_id = self._active_recordings.pop(call_id, None)
        if recording_id and self.recording_manager is not None:
            try:
                await self.recording_manager.stop_recording(recording_id)
                logger.info(
                    "Recording stopped for call %s (rec=%s)",
                    call_id,
                    recording_id,
                )
            except Exception as exc:
                logger.error(
                    "Failed to stop recording for call %s: %s",
                    call_id,
                    exc,
                )

        # --- End call in CallTracker → persists CDR (Req 14.1) ---
        if self.call_tracker is not None:
            try:
                disposition = "answered"
                if call_info and call_info.get("status") == "initiating":
                    disposition = "no-answer"
                await self.call_tracker.end_call(call_id, disposition)
            except KeyError:
                logger.debug(
                    "CallTracker had no record for call %s (already ended?)",
                    call_id,
                )
            except Exception as exc:
                logger.error(
                    "Failed to end call %s in tracker: %s", call_id, exc
                )

        # --- Remove from CallStateManager (Req 2.1) ---
        if self.call_state_manager is not None and agent_telegram_id:
            await self.call_state_manager.remove_state(agent_telegram_id)

        # --- Update or clear live panel state ---
        if call_info:
            panel_message_id = call_info.get("panel_message_id")
            if self.bot is not None and agent_telegram_id and panel_message_id:
                await LiveControlPanel.end_panel(
                    chat_id=agent_telegram_id,
                    call_id=call_id,
                    bot=self.bot,
                    message_id=panel_message_id,
                )
            else:
                clear_panel_state(call_id)

        # --- End conference bridge ---
        try:
            await self.conference_manager.end_conference(call_id)
        except Exception as exc:
            logger.error(
                "Failed to end conference for call %s: %s", call_id, exc
            )

        logger.info("Cleaned up call %s", call_id)

    # ------------------------------------------------------------------
    # Legacy helpers (preserved for backward compatibility)
    # ------------------------------------------------------------------

    async def handle_channel_entered_ari(
        self,
        channel_id: str,
        conf_id: str,
        channel_type: str,
    ) -> bool:
        """Handle when a channel enters ARI context (legacy path).

        New code should rely on the StasisStart event handler instead.
        """
        try:
            success = await self.conference_manager.add_participant(
                conf_id, channel_id, channel_type
            )
            if not success:
                logger.error(
                    "Failed to add %s channel to conference", channel_type
                )
                return False

            call_info = self.active_calls.get(conf_id)
            if call_info and channel_type == "agent":
                target_channel = await self.ari.originate_call(
                    endpoint=build_pjsip_endpoint(
                        call_info["target_number"],
                        call_info.get("trunk", ""),
                    ),
                    variables={
                        "CONF_ID": conf_id,
                        "CHANNEL_TYPE": "target",
                    },
                    app_args=f"{conf_id},target",
                )
                if not target_channel:
                    logger.error("Failed to dial target number")
                    return False

            # Check if both parties are now in the bridge
            conference = self.conference_manager.active_conferences.get(
                conf_id
            )
            if (
                call_info
                and conference is not None
                and conference.agent_channel
                and conference.target_channel
            ):
                await self._on_call_connected(conf_id, call_info)

            return True
        except Exception as exc:
            logger.error("Error handling channel in ARI: %s", exc)
            return False

    async def handle_channel_left(
        self, channel_id: str, conf_id: str
    ) -> None:
        """Handle when a channel leaves (legacy path)."""
        try:
            await self.conference_manager.remove_participant(
                conf_id, channel_id
            )
            status = self.conference_manager.get_conference_status(conf_id)
            if not status or status["participants"] == 0:
                await self.cleanup_call(conf_id)
        except Exception as exc:
            logger.error("Error handling channel exit: %s", exc)

    def get_call_status(self, call_id: str) -> Optional[Dict]:
        """Get current status of a call."""
        call_info = self.active_calls.get(call_id)
        if not call_info:
            return None
        conf_status = self.conference_manager.get_conference_status(call_id)
        if conf_status:
            call_info.update(conf_status)
        return call_info

    async def cleanup_all(self) -> None:
        """Clean up all active calls."""
        for call_id in list(self.active_calls.keys()):
            await self.cleanup_call(call_id)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _find_conference_for_channel(
        self, channel_id: str
    ) -> Optional[str]:
        """Find the conference ID that contains the given channel."""
        for conf_id, conf in (
            self.conference_manager.active_conferences.items()
        ):
            if channel_id in conf.participants:
                return conf_id
        return None
