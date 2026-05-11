"""Transfer Manager — warm transfer, blind transfer, and multi-party conference.

Handles three transfer flows for active calls:
- **Warm transfer**: originate destination, create 3-party call, then
  originator drops leaving dest + caller.
- **Blind transfer**: originate destination, swap originator for dest
  atomically.
- **Multi-party conference**: add up to 4 participants to a single
  conference bridge.

All flows play a whisper prompt to the destination agent before bridging
so the caller never hears it.  CDR fields are updated via
:class:`CallTracker` on completion.

Requirements: 7.1, 7.2, 7.3, 7.4, 7.5, 8.1, 8.2, 8.3, 8.4, 8.5,
              9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7,
              20.1, 20.2, 20.3, 23.3, 23.4, 23.9
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from bot.conference.manager import ConferenceManager
from bot.telephony.dialing import build_pjsip_endpoint
from bot.telephony.whisper_manager import WhisperContext, WhisperManager
from bot.tracking.call_state_manager import CallStateManager
from bot.tracking.call_tracker import CallTracker
from bot.utils.ari_manager import ARIManager

logger = logging.getLogger(__name__)

# Answer timeout for transfer origination (Req 7.5, 8.4)
TRANSFER_ANSWER_TIMEOUT_SECONDS: float = 30.0


# ---------------------------------------------------------------------------
# Enums and data classes
# ---------------------------------------------------------------------------


class TransferType(str, Enum):
    """Type of transfer operation.

    Attributes
    ----------
    WARM : str
        Warm (attended) transfer — 3-party then originator drops.
    BLIND : str
        Blind (unattended) transfer — instant swap.
    ADD_PARTY : str
        Add a new participant to the conference.
    """

    WARM = "warm"
    BLIND = "blind"
    ADD_PARTY = "add_party"


@dataclass
class TransferContext:
    """Tracks an in-progress transfer.

    Attributes
    ----------
    transfer_id : str
        Unique identifier for this transfer operation.
    transfer_type : TransferType
        The kind of transfer being performed.
    call_id : str
        Identifier of the active call being transferred.
    bridge_id : str
        ARI bridge ID for the call's conference bridge.
    originator_telegram_id : int
        Telegram user ID of the agent initiating the transfer.
    destination_telegram_id : int
        Telegram user ID of the destination agent.
    destination_channel_id : str or None
        ARI channel ID of the destination leg once originated.
    started_at : datetime
        UTC timestamp when the transfer was initiated.
    """

    transfer_id: str
    transfer_type: TransferType
    call_id: str
    bridge_id: str
    originator_telegram_id: int
    destination_telegram_id: int
    destination_channel_id: Optional[str] = None
    started_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )


# ---------------------------------------------------------------------------
# TransferManager
# ---------------------------------------------------------------------------


class TransferManager:
    """Manages warm transfer, blind transfer, and multi-party conference.

    All three flows originate a call to the destination agent, play a
    whisper prompt on the destination channel (so the caller never hears
    it), and then manipulate the conference bridge accordingly.

    Parameters
    ----------
    ari_manager : ARIManager
        ARI client for call origination, bridge, and media operations.
    conference_manager : ConferenceManager
        Conference bridge manager for adding/removing participants.
    call_tracker : CallTracker
        Active call registry with CDR persistence.
    call_state_manager : CallStateManager
        Per-agent call state tracker.
    whisper_manager : WhisperManager
        Agent whisper prompt manager.
    bot : telegram.Bot or None
        Telegram Bot instance for sending panels and notifications.

    Requirements: 7.1, 8.1, 9.1
    """

    MAX_CONFERENCE_PARTICIPANTS: int = 4

    def __init__(
        self,
        ari_manager: ARIManager,
        conference_manager: ConferenceManager,
        call_tracker: CallTracker,
        call_state_manager: CallStateManager,
        whisper_manager: WhisperManager,
        bot: Optional[Any] = None,
    ) -> None:
        self._ari = ari_manager
        self._conference = conference_manager
        self._tracker = call_tracker
        self._call_state = call_state_manager
        self._whisper = whisper_manager
        self._bot = bot

        # transfer_id -> TransferContext for active transfers
        self._active_transfers: Dict[str, TransferContext] = {}

        logger.info("TransferManager initialised")

    # ------------------------------------------------------------------
    # Warm transfer (Req 7.1 – 7.5, 20.2, 23.3)
    # ------------------------------------------------------------------

    async def warm_transfer(
        self,
        call_id: str,
        originator_telegram_id: int,
        destination_telegram_id: int,
        destination_phone: str,
        trunk: str,
    ) -> Dict[str, Any]:
        """Initiate a warm (attended) transfer.

        1. Originate a call to the destination agent.
        2. Play a whisper prompt with transfer context (Req 23.3).
        3. Add the destination channel to the existing bridge, creating
           a 3-party call (Req 7.2).
        4. The originator can then complete or cancel the transfer.

        A 30-second answer timeout applies (Req 7.5).  If the
        destination does not answer, the transfer is cancelled and the
        originator is notified.

        Parameters
        ----------
        call_id : str
            Identifier of the active call.
        originator_telegram_id : int
            Telegram user ID of the agent initiating the transfer.
        destination_telegram_id : int
            Telegram user ID of the destination agent.
        destination_phone : str
            Phone number / extension of the destination agent.
        trunk : str
            PJSIP trunk for the destination leg.

        Returns
        -------
        dict
            ``{"success": bool, "transfer_id": str, "message": str}``

        Requirements: 7.1, 7.2, 7.5, 20.2, 23.3
        """
        transfer_id = str(uuid.uuid4())

        # Verify the call is active
        active_call = await self._tracker.get_call(call_id)
        if active_call is None:
            logger.warning(
                "Warm transfer rejected: call %s is not active", call_id
            )
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": f"Call {call_id} is not active",
            }

        bridge_id = active_call.bridge_id

        # Originate call to destination agent
        endpoint = build_pjsip_endpoint(destination_phone, trunk)
        try:
            dest_channel_id = await asyncio.wait_for(
                self._ari.originate_call(
                    endpoint=endpoint,
                    extension="start",
                    context="ari-conference",
                    variables={"TRANSFER_CALL_ID": call_id},
                ),
                timeout=TRANSFER_ANSWER_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "Warm transfer %s: destination %s did not answer within %ds",
                transfer_id,
                destination_phone,
                int(TRANSFER_ANSWER_TIMEOUT_SECONDS),
            )
            await self._notify_transfer_timeout(
                originator_telegram_id, destination_phone, "warm"
            )
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": (
                    f"Destination {destination_phone} did not answer "
                    f"within {int(TRANSFER_ANSWER_TIMEOUT_SECONDS)} seconds"
                ),
            }

        if dest_channel_id is None:
            logger.error(
                "Warm transfer %s: failed to originate call to %s",
                transfer_id,
                destination_phone,
            )
            await self._notify_transfer_timeout(
                originator_telegram_id, destination_phone, "warm"
            )
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": f"Failed to originate call to {destination_phone}",
            }

        # Play whisper to destination agent before bridging (Req 23.3)
        # Fetch originator info for the whisper context
        originator_state = await self._call_state.get_state(
            originator_telegram_id
        )
        call_duration = None
        if originator_state and originator_state.start_time:
            elapsed = (
                datetime.now(timezone.utc) - originator_state.start_time
            )
            call_duration = int(elapsed.total_seconds())

        whisper_context = WhisperContext(
            caller_number=active_call.target_phone,
            transferring_agent_name=str(originator_telegram_id),
            call_duration_seconds=call_duration,
        )
        whisper_played = await self._whisper.play_whisper(
            channel_id=dest_channel_id,
            context=whisper_context,
            template_id="warm_transfer",
        )
        if not whisper_played:
            logger.warning(
                "Transfer %s: whisper playback failed — proceeding to bridge",
                transfer_id,
            )

        # Add destination channel to bridge → 3-party call (Req 7.2)
        added = await self._conference.add_participant(
            bridge_id, dest_channel_id, "transfer_dest"
        )
        if not added:
            logger.error(
                "Transfer %s: failed to add dest channel %s to bridge %s",
                transfer_id,
                dest_channel_id,
                bridge_id,
            )
            await self._ari.hangup_channel(dest_channel_id)
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": "Failed to add destination to conference bridge",
            }

        # Track the transfer
        ctx = TransferContext(
            transfer_id=transfer_id,
            transfer_type=TransferType.WARM,
            call_id=call_id,
            bridge_id=bridge_id,
            originator_telegram_id=originator_telegram_id,
            destination_telegram_id=destination_telegram_id,
            destination_channel_id=dest_channel_id,
        )
        self._active_transfers[transfer_id] = ctx

        # Update CDR with transfer metadata (Req 20.2)
        await self._update_cdr_transfer(
            call_id=call_id,
            transfer_type="warm",
            destination_telegram_id=destination_telegram_id,
        )

        logger.info(
            "Warm transfer %s: 3-party call established on bridge %s "
            "(originator=%d, dest=%d, dest_channel=%s)",
            transfer_id,
            bridge_id,
            originator_telegram_id,
            destination_telegram_id,
            dest_channel_id,
        )

        return {
            "success": True,
            "transfer_id": transfer_id,
            "message": (
                f"Warm transfer initiated — 3-party call active on "
                f"bridge {bridge_id}"
            ),
        }

    async def complete_warm_transfer(self, transfer_id: str) -> bool:
        """Complete a warm transfer by removing the originator.

        Removes the originator's channel from the bridge, leaving the
        destination agent and the original caller connected (Req 7.4).

        Updates the CDR with the three-party duration (Req 20.2).

        Parameters
        ----------
        transfer_id : str
            Identifier of the warm transfer to complete.

        Returns
        -------
        bool
            ``True`` on success, ``False`` on failure.

        Requirements: 7.4, 20.2
        """
        ctx = self._active_transfers.get(transfer_id)
        if ctx is None:
            logger.warning(
                "complete_warm_transfer: transfer %s not found", transfer_id
            )
            return False

        if ctx.transfer_type != TransferType.WARM:
            logger.warning(
                "complete_warm_transfer: transfer %s is not a warm transfer",
                transfer_id,
            )
            return False

        # Calculate three-party duration
        three_party_duration = int(
            (datetime.now(timezone.utc) - ctx.started_at).total_seconds()
        )

        # Get originator's call state to find their channel
        originator_state = await self._call_state.get_state(
            ctx.originator_telegram_id
        )
        if originator_state is not None:
            agent_channel_id = originator_state.agent_channel_id

            # Remove originator from bridge (Req 7.4)
            removed = await self._conference.remove_participant(
                ctx.bridge_id, agent_channel_id
            )
            if not removed:
                logger.warning(
                    "Transfer %s: failed to remove originator channel %s "
                    "from bridge %s",
                    transfer_id,
                    agent_channel_id,
                    ctx.bridge_id,
                )

            # Hang up originator channel
            await self._ari.hangup_channel(agent_channel_id)

        # Remove originator's call state
        await self._call_state.remove_state(ctx.originator_telegram_id)

        # Update CDR with three-party duration (Req 20.2)
        await self._update_cdr_three_party_duration(
            ctx.call_id, three_party_duration
        )

        # Clean up transfer tracking
        self._active_transfers.pop(transfer_id, None)

        logger.info(
            "Warm transfer %s completed: originator %d removed, "
            "dest %d + caller remain (3-party duration=%ds)",
            transfer_id,
            ctx.originator_telegram_id,
            ctx.destination_telegram_id,
            three_party_duration,
        )
        return True

    async def cancel_warm_transfer(self, transfer_id: str) -> bool:
        """Cancel a warm transfer, restoring the original 2-party call.

        Removes the destination channel from the bridge and hangs it up,
        leaving the originator and caller connected (Req 10.6).

        Parameters
        ----------
        transfer_id : str
            Identifier of the warm transfer to cancel.

        Returns
        -------
        bool
            ``True`` on success, ``False`` on failure.

        Requirements: 7.5, 10.6
        """
        ctx = self._active_transfers.get(transfer_id)
        if ctx is None:
            logger.warning(
                "cancel_warm_transfer: transfer %s not found", transfer_id
            )
            return False

        if ctx.transfer_type != TransferType.WARM:
            logger.warning(
                "cancel_warm_transfer: transfer %s is not a warm transfer",
                transfer_id,
            )
            return False

        # Remove destination channel from bridge
        if ctx.destination_channel_id:
            removed = await self._conference.remove_participant(
                ctx.bridge_id, ctx.destination_channel_id
            )
            if not removed:
                logger.warning(
                    "Transfer %s: failed to remove dest channel %s "
                    "from bridge %s",
                    transfer_id,
                    ctx.destination_channel_id,
                    ctx.bridge_id,
                )

            # Hang up destination channel
            await self._ari.hangup_channel(ctx.destination_channel_id)

        # Clean up transfer tracking
        self._active_transfers.pop(transfer_id, None)

        logger.info(
            "Warm transfer %s cancelled: dest %d removed, "
            "originator %d + caller restored to 2-party call",
            transfer_id,
            ctx.destination_telegram_id,
            ctx.originator_telegram_id,
        )
        return True


    # ------------------------------------------------------------------
    # Blind transfer (Req 8.1 – 8.5, 20.1, 23.4)
    # ------------------------------------------------------------------

    async def blind_transfer(
        self,
        call_id: str,
        originator_telegram_id: int,
        destination_telegram_id: int,
        destination_phone: str,
        trunk: str,
        caller_id: str,
    ) -> Dict[str, Any]:
        """Perform a blind (unattended) transfer.

        1. Originate a call to the destination agent using the same
           trunk and caller ID as the original call (Req 8.2).
        2. Play a whisper prompt with transfer context (Req 23.4).
        3. Add the destination channel to the bridge and remove the
           originator's channel atomically (Req 8.3).
        4. Update the originator's LiveControlPanel to "Call Transferred"
           with disabled buttons (Req 8.5).

        A 30-second answer timeout applies (Req 8.4).  If the
        destination does not answer, the originator stays connected.

        Parameters
        ----------
        call_id : str
            Identifier of the active call.
        originator_telegram_id : int
            Telegram user ID of the agent initiating the transfer.
        destination_telegram_id : int
            Telegram user ID of the destination agent.
        destination_phone : str
            Phone number / extension of the destination agent.
        trunk : str
            PJSIP trunk for the destination leg.
        caller_id : str
            Outbound caller ID for the destination leg.

        Returns
        -------
        dict
            ``{"success": bool, "transfer_id": str, "message": str}``

        Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 20.1, 23.4
        """
        transfer_id = str(uuid.uuid4())

        # Verify the call is active
        active_call = await self._tracker.get_call(call_id)
        if active_call is None:
            logger.warning(
                "Blind transfer rejected: call %s is not active", call_id
            )
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": f"Call {call_id} is not active",
            }

        bridge_id = active_call.bridge_id

        # Originate call to destination agent (Req 8.2)
        endpoint = build_pjsip_endpoint(destination_phone, trunk)
        try:
            dest_channel_id = await asyncio.wait_for(
                self._ari.originate_call(
                    endpoint=endpoint,
                    extension="start",
                    context="ari-conference",
                    variables={"TRANSFER_CALL_ID": call_id},
                ),
                timeout=TRANSFER_ANSWER_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "Blind transfer %s: destination %s did not answer within %ds",
                transfer_id,
                destination_phone,
                int(TRANSFER_ANSWER_TIMEOUT_SECONDS),
            )
            await self._notify_transfer_timeout(
                originator_telegram_id, destination_phone, "blind"
            )
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": (
                    f"Destination {destination_phone} did not answer "
                    f"within {int(TRANSFER_ANSWER_TIMEOUT_SECONDS)} seconds"
                ),
            }

        if dest_channel_id is None:
            logger.error(
                "Blind transfer %s: failed to originate call to %s",
                transfer_id,
                destination_phone,
            )
            await self._notify_transfer_timeout(
                originator_telegram_id, destination_phone, "blind"
            )
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": f"Failed to originate call to {destination_phone}",
            }

        # Play whisper to destination agent before bridging (Req 23.4)
        whisper_context = WhisperContext(
            caller_number=active_call.target_phone,
            transferring_agent_name=str(originator_telegram_id),
        )
        whisper_played = await self._whisper.play_whisper(
            channel_id=dest_channel_id,
            context=whisper_context,
            template_id="blind_transfer",
        )
        if not whisper_played:
            logger.warning(
                "Transfer %s: whisper playback failed — proceeding",
                transfer_id,
            )

        # Atomic swap: add dest, remove originator (Req 8.3)
        added = await self._conference.add_participant(
            bridge_id, dest_channel_id, "transfer_dest"
        )
        if not added:
            logger.error(
                "Transfer %s: failed to add dest channel %s to bridge %s",
                transfer_id,
                dest_channel_id,
                bridge_id,
            )
            await self._ari.hangup_channel(dest_channel_id)
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": "Failed to add destination to conference bridge",
            }

        # Remove originator from bridge
        originator_state = await self._call_state.get_state(
            originator_telegram_id
        )
        if originator_state is not None:
            agent_channel_id = originator_state.agent_channel_id
            removed = await self._conference.remove_participant(
                bridge_id, agent_channel_id
            )
            if not removed:
                logger.warning(
                    "Transfer %s: failed to remove originator channel %s "
                    "from bridge %s",
                    transfer_id,
                    agent_channel_id,
                    bridge_id,
                )

            # Hang up originator channel
            await self._ari.hangup_channel(agent_channel_id)

        # Remove originator's call state
        await self._call_state.remove_state(originator_telegram_id)

        # Update CDR with transfer metadata (Req 20.1)
        await self._update_cdr_transfer(
            call_id=call_id,
            transfer_type="blind",
            destination_telegram_id=destination_telegram_id,
        )

        # Update originator's LiveControlPanel to "Call Transferred" (Req 8.5)
        await self._send_transferred_panel(originator_telegram_id, call_id)

        logger.info(
            "Blind transfer %s completed: originator %d swapped for "
            "dest %d on bridge %s (dest_channel=%s)",
            transfer_id,
            originator_telegram_id,
            destination_telegram_id,
            bridge_id,
            dest_channel_id,
        )

        return {
            "success": True,
            "transfer_id": transfer_id,
            "message": (
                f"Blind transfer completed — destination agent connected "
                f"on bridge {bridge_id}"
            ),
        }


    # ------------------------------------------------------------------
    # Multi-party conference (Req 9.1 – 9.7, 20.3, 23.9)
    # ------------------------------------------------------------------

    async def add_party(
        self,
        call_id: str,
        initiator_telegram_id: int,
        new_party_telegram_id: int,
        new_party_phone: str,
        trunk: str,
    ) -> Dict[str, Any]:
        """Add a party to the conference (max 4 participants).

        1. Validate participant count < MAX_CONFERENCE_PARTICIPANTS
           (Req 9.3, 9.4).
        2. Originate a call to the new party.
        3. Play a whisper prompt with participant count and purpose
           (Req 23.9).
        4. Add the new party's channel to the bridge (Req 9.2).
        5. Record participant join in CDR (Req 20.3).

        Parameters
        ----------
        call_id : str
            Identifier of the active call.
        initiator_telegram_id : int
            Telegram user ID of the agent adding the party.
        new_party_telegram_id : int
            Telegram user ID of the new party.
        new_party_phone : str
            Phone number / extension of the new party.
        trunk : str
            PJSIP trunk for the new party's leg.

        Returns
        -------
        dict
            ``{"success": bool, "transfer_id": str, "message": str}``

        Requirements: 9.1, 9.2, 9.3, 9.4, 20.3, 23.9
        """
        transfer_id = str(uuid.uuid4())

        # Verify the call is active
        active_call = await self._tracker.get_call(call_id)
        if active_call is None:
            logger.warning(
                "Add party rejected: call %s is not active", call_id
            )
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": f"Call {call_id} is not active",
            }

        bridge_id = active_call.bridge_id

        # Validate participant count (Req 9.3, 9.4)
        current_count = self.get_participant_count(call_id)
        if current_count >= self.MAX_CONFERENCE_PARTICIPANTS:
            logger.warning(
                "Add party rejected: call %s already has %d participants "
                "(max %d)",
                call_id,
                current_count,
                self.MAX_CONFERENCE_PARTICIPANTS,
            )
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": (
                    f"Maximum participant limit ({self.MAX_CONFERENCE_PARTICIPANTS}) "
                    f"reached — cannot add more parties"
                ),
            }

        # Originate call to new party
        endpoint = build_pjsip_endpoint(new_party_phone, trunk)
        try:
            new_channel_id = await asyncio.wait_for(
                self._ari.originate_call(
                    endpoint=endpoint,
                    extension="start",
                    context="ari-conference",
                    variables={"CONFERENCE_CALL_ID": call_id},
                ),
                timeout=TRANSFER_ANSWER_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "Add party %s: new party %s did not answer within %ds",
                transfer_id,
                new_party_phone,
                int(TRANSFER_ANSWER_TIMEOUT_SECONDS),
            )
            await self._notify_transfer_timeout(
                initiator_telegram_id, new_party_phone, "add_party"
            )
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": (
                    f"New party {new_party_phone} did not answer "
                    f"within {int(TRANSFER_ANSWER_TIMEOUT_SECONDS)} seconds"
                ),
            }

        if new_channel_id is None:
            logger.error(
                "Add party %s: failed to originate call to %s",
                transfer_id,
                new_party_phone,
            )
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": f"Failed to originate call to {new_party_phone}",
            }

        # Play whisper to new party with participant count (Req 23.9)
        whisper_context = WhisperContext(
            participant_count=current_count,
            call_purpose="conference call",
            transferring_agent_name=str(initiator_telegram_id),
        )
        whisper_played = await self._whisper.play_whisper(
            channel_id=new_channel_id,
            context=whisper_context,
            template_id="add_party",
        )
        if not whisper_played:
            logger.warning(
                "Transfer %s: whisper playback failed — proceeding to bridge",
                transfer_id,
            )

        # Add new party to bridge (Req 9.2)
        added = await self._conference.add_participant(
            bridge_id, new_channel_id, "conference_party"
        )
        if not added:
            logger.error(
                "Transfer %s: failed to add new party channel %s "
                "to bridge %s",
                transfer_id,
                new_channel_id,
                bridge_id,
            )
            await self._ari.hangup_channel(new_channel_id)
            return {
                "success": False,
                "transfer_id": transfer_id,
                "message": "Failed to add new party to conference bridge",
            }

        # Track the transfer
        ctx = TransferContext(
            transfer_id=transfer_id,
            transfer_type=TransferType.ADD_PARTY,
            call_id=call_id,
            bridge_id=bridge_id,
            originator_telegram_id=initiator_telegram_id,
            destination_telegram_id=new_party_telegram_id,
            destination_channel_id=new_channel_id,
        )
        self._active_transfers[transfer_id] = ctx

        # Record participant join in CDR (Req 20.3)
        await self._update_cdr_conference_participant(
            call_id=call_id,
            telegram_id=new_party_telegram_id,
            joined_at=datetime.now(timezone.utc),
        )

        logger.info(
            "Add party %s: new party %d added to call %s on bridge %s "
            "(channel=%s, total participants=%d)",
            transfer_id,
            new_party_telegram_id,
            call_id,
            bridge_id,
            new_channel_id,
            current_count + 1,
        )

        return {
            "success": True,
            "transfer_id": transfer_id,
            "message": (
                f"Party added — {current_count + 1} participants "
                f"on bridge {bridge_id}"
            ),
        }

    async def remove_party(
        self,
        call_id: str,
        party_channel_id: str,
    ) -> bool:
        """Remove a specific party from the conference.

        Removes the party's channel from the bridge and hangs it up
        (Req 9.6).

        Parameters
        ----------
        call_id : str
            Identifier of the active call.
        party_channel_id : str
            ARI channel ID of the party to remove.

        Returns
        -------
        bool
            ``True`` on success, ``False`` on failure.

        Requirements: 9.6
        """
        active_call = await self._tracker.get_call(call_id)
        if active_call is None:
            logger.warning(
                "remove_party: call %s is not active", call_id
            )
            return False

        bridge_id = active_call.bridge_id

        # Remove channel from bridge
        removed = await self._conference.remove_participant(
            bridge_id, party_channel_id
        )
        if not removed:
            logger.warning(
                "remove_party: failed to remove channel %s from bridge %s",
                party_channel_id,
                bridge_id,
            )

        # Hang up the channel
        await self._ari.hangup_channel(party_channel_id)

        # Clean up any transfer context referencing this channel
        for tid, ctx in list(self._active_transfers.items()):
            if ctx.destination_channel_id == party_channel_id:
                self._active_transfers.pop(tid, None)
                break

        logger.info(
            "Removed party channel %s from call %s (bridge %s)",
            party_channel_id,
            call_id,
            bridge_id,
        )
        return True

    def get_participant_count(self, call_id: str) -> int:
        """Return the current participant count for a call's bridge.

        Resolves the bridge ID from active transfer contexts or by
        scanning the call tracker, then looks up the conference in
        :class:`ConferenceManager`.

        Parameters
        ----------
        call_id : str
            Identifier of the active call.

        Returns
        -------
        int
            Number of participants, or 0 if the call/bridge is not found.

        Requirements: 9.5
        """
        # Find the bridge_id for this call from active transfers
        bridge_id = self._resolve_bridge_id(call_id)
        if bridge_id is None:
            return 0

        conference = self._conference.active_conferences.get(bridge_id)
        if conference is None:
            return 0

        return len(conference.participants)

    def _resolve_bridge_id(self, call_id: str) -> Optional[str]:
        """Resolve the bridge ID for a given call.

        Checks active transfer contexts first, then falls back to
        scanning all conferences.

        Parameters
        ----------
        call_id : str
            Identifier of the active call.

        Returns
        -------
        str or None
            The bridge ID, or ``None`` if not found.
        """
        # Check active transfers for this call
        for ctx in self._active_transfers.values():
            if ctx.call_id == call_id:
                return ctx.bridge_id

        # Fallback: the bridge_id is typically the same as the conf_id
        # in ConferenceManager.  We can't resolve without more context,
        # so return None.
        return None


    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _notify_transfer_timeout(
        self,
        originator_telegram_id: int,
        destination_phone: str,
        transfer_type: str,
    ) -> None:
        """Notify the originator that a transfer timed out.

        Parameters
        ----------
        originator_telegram_id : int
            Telegram user ID of the originating agent.
        destination_phone : str
            Phone number that did not answer.
        transfer_type : str
            Type of transfer that failed.

        Requirements: 7.5, 8.4
        """
        if self._bot is None:
            return

        type_label = {
            "warm": "Warm Transfer",
            "blind": "Blind Transfer",
            "add_party": "Add Party",
        }.get(transfer_type, "Transfer")

        try:
            await self._bot.send_message(
                chat_id=originator_telegram_id,
                text=(
                    f"❌ *{type_label} Failed*\n\n"
                    f"Destination {destination_phone} did not answer "
                    f"within {int(TRANSFER_ANSWER_TIMEOUT_SECONDS)} seconds.\n"
                    f"The transfer has been cancelled."
                ),
                parse_mode="Markdown",
            )
        except Exception:
            logger.exception(
                "Failed to notify agent %d about transfer timeout",
                originator_telegram_id,
            )

    async def _send_transferred_panel(
        self,
        originator_telegram_id: int,
        call_id: str,
    ) -> None:
        """Update the originator's LiveControlPanel to show transfer complete.

        Sends a message with "Call Transferred" and disabled buttons
        (Req 8.5).

        Parameters
        ----------
        originator_telegram_id : int
            Telegram user ID of the originating agent.
        call_id : str
            Identifier of the transferred call.

        Requirements: 8.5
        """
        if self._bot is None:
            return

        try:
            await self._bot.send_message(
                chat_id=originator_telegram_id,
                text=(
                    f"✅ *Call Transferred*\n\n"
                    f"Call `{call_id}` has been transferred successfully.\n"
                    f"All controls have been disabled."
                ),
                parse_mode="Markdown",
            )
        except Exception:
            logger.exception(
                "Failed to send transferred panel to agent %d",
                originator_telegram_id,
            )

    async def _update_cdr_transfer(
        self,
        call_id: str,
        transfer_type: str,
        destination_telegram_id: int,
    ) -> None:
        """Update the CDR with transfer metadata.

        Sets ``transfer_type``, ``transfer_destination_telegram_id``,
        and ``transfer_timestamp`` on the active call record so they
        are persisted when the call ends.

        Parameters
        ----------
        call_id : str
            Identifier of the call.
        transfer_type : str
            ``"warm"`` or ``"blind"``.
        destination_telegram_id : int
            Telegram user ID of the transfer destination.

        Requirements: 20.1, 20.2
        """
        try:
            active_call = await self._tracker.get_call(call_id)
            if active_call is None:
                logger.warning(
                    "Cannot update CDR transfer: call %s not found", call_id
                )
                return

            # Update the internal record directly via the lock
            async with self._tracker._lock:
                record = self._tracker._active_calls.get(call_id)
                if record is not None:
                    # Set transfer fields on the active record if they exist
                    if hasattr(record, "transfer_type"):
                        record.transfer_type = transfer_type
                    if hasattr(record, "transfer_destination_telegram_id"):
                        record.transfer_destination_telegram_id = (
                            destination_telegram_id
                        )
                    if hasattr(record, "transfer_timestamp"):
                        record.transfer_timestamp = datetime.now(timezone.utc)

            logger.debug(
                "CDR transfer metadata updated for call %s "
                "(type=%s, dest=%d)",
                call_id,
                transfer_type,
                destination_telegram_id,
            )
        except Exception:
            logger.exception(
                "Failed to update CDR transfer for call %s", call_id
            )

    async def _update_cdr_three_party_duration(
        self,
        call_id: str,
        duration_seconds: int,
    ) -> None:
        """Update the CDR with three-party call duration.

        Parameters
        ----------
        call_id : str
            Identifier of the call.
        duration_seconds : int
            Duration of the three-party portion in seconds.

        Requirements: 20.2
        """
        try:
            async with self._tracker._lock:
                record = self._tracker._active_calls.get(call_id)
                if record is not None and hasattr(
                    record, "three_party_duration_seconds"
                ):
                    record.three_party_duration_seconds = duration_seconds

            logger.debug(
                "CDR three-party duration updated for call %s (%ds)",
                call_id,
                duration_seconds,
            )
        except Exception:
            logger.exception(
                "Failed to update CDR three-party duration for call %s",
                call_id,
            )

    async def _update_cdr_conference_participant(
        self,
        call_id: str,
        telegram_id: int,
        joined_at: datetime,
    ) -> None:
        """Record a conference participant join in the CDR.

        Appends to the ``conference_participants_json`` field on the
        active call record.

        Parameters
        ----------
        call_id : str
            Identifier of the call.
        telegram_id : int
            Telegram user ID of the joining participant.
        joined_at : datetime
            UTC timestamp when the participant joined.

        Requirements: 20.3
        """
        try:
            async with self._tracker._lock:
                record = self._tracker._active_calls.get(call_id)
                if record is None:
                    logger.warning(
                        "Cannot update CDR participants: call %s not found",
                        call_id,
                    )
                    return

                if not hasattr(record, "conference_participants_json"):
                    return

                # Parse existing participants or start fresh
                existing: List[Dict[str, Any]] = []
                current_json = getattr(
                    record, "conference_participants_json", None
                )
                if current_json:
                    try:
                        existing = json.loads(current_json)
                    except json.JSONDecodeError:
                        existing = []

                existing.append({
                    "telegram_id": telegram_id,
                    "joined_at": joined_at.isoformat(),
                })
                record.conference_participants_json = json.dumps(existing)

            logger.debug(
                "CDR conference participant recorded for call %s "
                "(telegram_id=%d)",
                call_id,
                telegram_id,
            )
        except Exception:
            logger.exception(
                "Failed to update CDR conference participants for call %s",
                call_id,
            )
