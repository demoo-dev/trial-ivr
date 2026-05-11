"""Call Patcher — dial-in / patch into live calls.

Enables any registered agent to join a live call in listen-only (muted
inbound) or full-participation mode.  A new ``CallPatcher`` component
originates a call to the patching agent, adds them to the existing
mixing bridge, and provides a session control panel.  All patch events
are persisted for audit via :class:`PatchAuditRecord`.

Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 5.1, 5.2, 5.3, 5.4, 5.5,
              6.1, 6.2, 6.3, 19.1, 19.2, 19.3
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional

from sqlalchemy import select

from bot.conference.manager import ConferenceManager
from bot.database import get_session
from bot.models import Agent, PatchAuditRecord
from bot.telephony.dialing import build_pjsip_endpoint
from bot.tracking.call_state_manager import CallStateManager
from bot.tracking.call_tracker import CallTracker
from bot.utils.ari_manager import ARIManager

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Enums and data classes
# ---------------------------------------------------------------------------


class PatchMode(str, Enum):
    """Mode for a patched-in participant.

    Attributes
    ----------
    LISTEN_ONLY : str
        The patcher can hear all parties but cannot be heard
        (inbound direction muted).  (Req 4.2)
    FULL_PARTICIPATION : str
        The patcher has full audio in both directions.  (Req 4.3)
    """

    LISTEN_ONLY = "listen_only"
    FULL_PARTICIPATION = "full_participation"


@dataclass
class PatchSession:
    """Runtime state for a patched-in participant.

    Attributes
    ----------
    session_id : str
        Unique identifier for this patch session.
    patcher_telegram_id : int
        Telegram user ID of the patching agent.
    patcher_channel_id : str
        ARI channel ID for the patcher's phone leg.
    target_call_id : str
        Identifier of the call being patched into.
    target_bridge_id : str
        ARI bridge ID of the call's conference bridge.
    mode : PatchMode
        Current patch mode (listen-only or full-participation).
    joined_at : datetime
        UTC timestamp when the patcher joined the call.

    Requirements: 4.1, 6.1
    """

    session_id: str
    patcher_telegram_id: int
    patcher_channel_id: str
    target_call_id: str
    target_bridge_id: str
    mode: PatchMode
    joined_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )


# ---------------------------------------------------------------------------
# CallPatcher
# ---------------------------------------------------------------------------


class CallPatcher:
    """Manages dial-in / patch sessions for live calls.

    Any registered agent can join a live call in listen-only or
    full-participation mode.  The patcher's channel is originated,
    optionally muted (listen-only), and added to the existing
    conference bridge.  A :class:`PatchSessionPanel` is sent to the
    patcher via Telegram, and the call owner is notified.

    Parameters
    ----------
    ari_manager : ARIManager
        ARI client for call origination, mute, and bridge operations.
    conference_manager : ConferenceManager
        Conference bridge manager for adding/removing participants.
    call_tracker : CallTracker
        Active call registry for verifying target calls.
    call_state_manager : CallStateManager
        Per-agent call state tracker.
    bot : telegram.Bot or None
        Telegram Bot instance for sending panels and notifications.

    Requirements: 4.1, 6.1
    """

    def __init__(
        self,
        ari_manager: ARIManager,
        conference_manager: ConferenceManager,
        call_tracker: CallTracker,
        call_state_manager: CallStateManager,
        bot: Optional[Any] = None,
    ) -> None:
        self._ari = ari_manager
        self._conference = conference_manager
        self._tracker = call_tracker
        self._call_state = call_state_manager
        self._bot = bot

        # session_id → PatchSession for active patch sessions
        self._sessions: Dict[str, PatchSession] = {}

        logger.info("CallPatcher initialised")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def patch_into_call(
        self,
        call_id: str,
        patcher_telegram_id: int,
        patcher_phone: str,
        mode: PatchMode = PatchMode.LISTEN_ONLY,
    ) -> Dict[str, Any]:
        """Join a live call as a patched-in participant.

        1. Verify the target call is active via :class:`CallTracker`
           (Req 4.5, 6.2).
        2. Verify the patcher is a registered Agent in the database
           (Req 6.2, 6.3).
        3. Originate a call to the patcher's phone via the
           ``ari-conference`` context (Req 4.1).
        4. For listen-only mode, mute the patcher channel inbound
           (Req 4.2).
        5. Add the patcher channel to the existing conference bridge
           (Req 4.1).
        6. Send a PatchSessionPanel to the patcher via Telegram
           (Req 5.1).
        7. Notify the call owner agent (Req 4.4).
        8. Persist a :class:`PatchAuditRecord` (Req 19.1).

        Parameters
        ----------
        call_id : str
            Identifier of the target call to patch into.
        patcher_telegram_id : int
            Telegram user ID of the patching agent.
        patcher_phone : str
            Phone number / extension of the patcher.
        mode : PatchMode
            Patch mode — listen-only or full-participation.

        Returns
        -------
        dict
            ``{"success": bool, "session_id": str, "message": str}``

        Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 6.1, 6.2, 6.3, 19.1
        """
        session_id = str(uuid.uuid4())

        # 1. Verify target call is active (Req 4.5, 6.2)
        active_call = await self._tracker.get_call(call_id)
        if active_call is None:
            logger.warning(
                "Patch rejected: call %s is not active", call_id
            )
            return {
                "success": False,
                "session_id": session_id,
                "message": f"Call {call_id} is not active",
            }

        # 2. Verify patcher is a registered Agent (Req 6.2, 6.3)
        agent = await self._get_agent(patcher_telegram_id)
        if agent is None:
            logger.warning(
                "Patch rejected: user %d is not a registered agent",
                patcher_telegram_id,
            )
            return {
                "success": False,
                "session_id": session_id,
                "message": "You must be a registered agent to patch into calls",
            }

        # 3. Originate call to patcher's phone (Req 4.1)
        trunk = active_call.trunk or "main-trunk"
        endpoint = build_pjsip_endpoint(patcher_phone, trunk)
        patcher_channel_id = await self._ari.originate_call(
            endpoint=endpoint,
            extension="start",
            context="ari-conference",
            variables={"PATCH_CALL_ID": call_id},
        )

        if patcher_channel_id is None:
            logger.error(
                "Patch failed: could not originate call to %s for session %s",
                patcher_phone,
                session_id,
            )
            return {
                "success": False,
                "session_id": session_id,
                "message": f"Failed to originate call to {patcher_phone}",
            }

        # 4. For listen-only mode, mute patcher channel inbound (Req 4.2)
        if mode == PatchMode.LISTEN_ONLY:
            muted = await self._ari.mute_channel(
                patcher_channel_id, direction="in"
            )
            if not muted:
                logger.warning(
                    "Session %s: failed to mute patcher channel %s — "
                    "proceeding anyway",
                    session_id,
                    patcher_channel_id,
                )

        # 5. Add patcher channel to existing conference bridge (Req 4.1)
        bridge_id = active_call.bridge_id
        added = await self._conference.add_participant(
            bridge_id, patcher_channel_id, "patcher"
        )
        if not added:
            logger.error(
                "Session %s: failed to add patcher channel %s to bridge %s",
                session_id,
                patcher_channel_id,
                bridge_id,
            )
            await self._ari.hangup_channel(patcher_channel_id)
            return {
                "success": False,
                "session_id": session_id,
                "message": "Failed to add patcher to conference bridge",
            }

        # Create and store the session
        now = datetime.now(timezone.utc)
        session = PatchSession(
            session_id=session_id,
            patcher_telegram_id=patcher_telegram_id,
            patcher_channel_id=patcher_channel_id,
            target_call_id=call_id,
            target_bridge_id=bridge_id,
            mode=mode,
            joined_at=now,
        )
        self._sessions[session_id] = session

        # 6. Send PatchSessionPanel to patcher via Telegram (Req 5.1)
        await self._send_patch_panel(session)

        # 7. Notify call owner agent (Req 4.4)
        await self._notify_call_owner(active_call, agent, mode)

        # 8. Persist PatchAuditRecord (Req 19.1)
        await self._persist_audit_record(
            session_id=session_id,
            patcher_telegram_id=patcher_telegram_id,
            target_call_id=call_id,
            mode=mode.value,
            joined_at=now,
        )

        logger.info(
            "Patch session %s: agent %d joined call %s in %s mode "
            "(channel=%s, bridge=%s)",
            session_id,
            patcher_telegram_id,
            call_id,
            mode.value,
            patcher_channel_id,
            bridge_id,
        )

        return {
            "success": True,
            "session_id": session_id,
            "message": (
                f"Successfully patched into call {call_id} "
                f"in {mode.value} mode"
            ),
        }

    async def switch_mode(
        self, session_id: str, new_mode: PatchMode
    ) -> bool:
        """Toggle between listen-only and full-participation.

        Mutes or unmutes the patcher channel, notifies the call owner,
        and updates the audit record with the mode change and timestamp.

        Parameters
        ----------
        session_id : str
            Identifier of the patch session.
        new_mode : PatchMode
            The mode to switch to.

        Returns
        -------
        bool
            ``True`` on success, ``False`` on failure.

        Requirements: 5.2, 5.3, 19.2
        """
        session = self._sessions.get(session_id)
        if session is None:
            logger.warning(
                "switch_mode: session %s not found", session_id
            )
            return False

        if session.mode == new_mode:
            logger.debug(
                "Session %s: already in %s mode", session_id, new_mode.value
            )
            return True

        # Toggle mute/unmute on patcher channel
        if new_mode == PatchMode.LISTEN_ONLY:
            success = await self._ari.mute_channel(
                session.patcher_channel_id, direction="in"
            )
        else:
            success = await self._ari.unmute_channel(
                session.patcher_channel_id, direction="in"
            )

        if not success:
            logger.error(
                "Session %s: failed to %s patcher channel %s",
                session_id,
                "mute" if new_mode == PatchMode.LISTEN_ONLY else "unmute",
                session.patcher_channel_id,
            )
            return False

        old_mode = session.mode
        session.mode = new_mode

        # Notify call owner about mode change (Req 5.2, 5.3)
        active_call = await self._tracker.get_call(session.target_call_id)
        if active_call is not None:
            agent = await self._get_agent(session.patcher_telegram_id)
            agent_name = (
                agent.username or str(session.patcher_telegram_id)
                if agent
                else str(session.patcher_telegram_id)
            )
            if self._bot:
                try:
                    mode_desc = (
                        "now participating (full audio)"
                        if new_mode == PatchMode.FULL_PARTICIPATION
                        else "switched to listen-only"
                    )
                    await self._bot.send_message(
                        chat_id=active_call.agent_telegram_id,
                        text=(
                            f"🔄 *Patch Session Update*\n\n"
                            f"Agent {agent_name} has {mode_desc} "
                            f"on call `{session.target_call_id}`."
                        ),
                        parse_mode="Markdown",
                    )
                except Exception:
                    logger.exception(
                        "Failed to notify call owner about mode switch"
                    )

        # Update audit record with mode change (Req 19.2)
        now = datetime.now(timezone.utc)
        await self._update_audit_mode_change(
            session_id, new_mode.value, now
        )

        logger.info(
            "Session %s: mode switched from %s to %s",
            session_id,
            old_mode.value,
            new_mode.value,
        )
        return True

    async def leave_call(self, session_id: str) -> bool:
        """Remove the patcher from the bridge without affecting others.

        Removes the patcher's channel from the conference bridge,
        hangs up the channel, and persists the audit record with a
        leave timestamp and ``"voluntary"`` reason.

        Parameters
        ----------
        session_id : str
            Identifier of the patch session.

        Returns
        -------
        bool
            ``True`` on success, ``False`` on failure.

        Requirements: 5.4, 19.3
        """
        session = self._sessions.get(session_id)
        if session is None:
            logger.warning(
                "leave_call: session %s not found", session_id
            )
            return False

        # Remove patcher channel from bridge (Req 5.4)
        removed = await self._conference.remove_participant(
            session.target_bridge_id, session.patcher_channel_id
        )
        if not removed:
            logger.warning(
                "Session %s: failed to remove patcher channel %s "
                "from bridge %s",
                session_id,
                session.patcher_channel_id,
                session.target_bridge_id,
            )

        # Hang up the patcher channel
        await self._ari.hangup_channel(session.patcher_channel_id)

        # Persist audit record with leave timestamp (Req 19.3)
        now = datetime.now(timezone.utc)
        await self._update_audit_leave(session_id, now, "voluntary")

        # Remove from active sessions
        self._sessions.pop(session_id, None)

        logger.info(
            "Session %s: patcher %d left call %s voluntarily",
            session_id,
            session.patcher_telegram_id,
            session.target_call_id,
        )
        return True

    async def cleanup_session(
        self, session_id: str, reason: str
    ) -> None:
        """Clean up a patch session on call end or error.

        Removes the patcher channel from the bridge (if still present),
        hangs up the channel, and persists the audit record with the
        given reason.

        Parameters
        ----------
        session_id : str
            Identifier of the patch session.
        reason : str
            Reason for cleanup — e.g. ``"call_ended"`` or ``"error"``.

        Requirements: 5.5, 19.3
        """
        session = self._sessions.get(session_id)
        if session is None:
            logger.warning(
                "cleanup_session: session %s not found", session_id
            )
            return

        # Attempt to remove patcher channel from bridge
        try:
            await self._conference.remove_participant(
                session.target_bridge_id, session.patcher_channel_id
            )
        except Exception:
            logger.debug(
                "Session %s: bridge removal during cleanup failed "
                "(bridge may already be destroyed)",
                session_id,
            )

        # Attempt to hang up the patcher channel
        try:
            await self._ari.hangup_channel(session.patcher_channel_id)
        except Exception:
            logger.debug(
                "Session %s: channel hangup during cleanup failed "
                "(channel may already be gone)",
                session_id,
            )

        # Notify patcher that the call has ended (Req 5.5)
        if self._bot:
            try:
                await self._bot.send_message(
                    chat_id=session.patcher_telegram_id,
                    text=(
                        f"📞 *Patch Session Ended*\n\n"
                        f"Call `{session.target_call_id}` has ended.\n"
                        f"Reason: {reason}"
                    ),
                    parse_mode="Markdown",
                )
            except Exception:
                logger.exception(
                    "Failed to notify patcher %d about session cleanup",
                    session.patcher_telegram_id,
                )

        # Persist audit record (Req 19.3)
        now = datetime.now(timezone.utc)
        await self._update_audit_leave(session_id, now, reason)

        # Remove from active sessions
        self._sessions.pop(session_id, None)

        logger.info(
            "Session %s: cleaned up (reason=%s)", session_id, reason
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _get_agent(self, telegram_id: int) -> Optional[Agent]:
        """Query the Agent model from the database by telegram_id."""
        try:
            async with get_session() as session:
                result = await session.execute(
                    select(Agent).where(Agent.telegram_id == telegram_id)
                )
                return result.scalar_one_or_none()
        except Exception:
            logger.exception(
                "Failed to query agent with telegram_id=%d", telegram_id
            )
            return None

    async def _send_patch_panel(self, session: PatchSession) -> None:
        """Send a PatchSessionPanel to the patcher via Telegram.

        The panel provides buttons for switching mode, muting/unmuting,
        and leaving the call (Req 5.1).
        """
        if self._bot is None:
            return

        try:
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup

            mode_label = (
                "🔊 Switch to Full Participation"
                if session.mode == PatchMode.LISTEN_ONLY
                else "🔇 Switch to Listen Only"
            )
            mode_action = (
                f"patch_switch:{session.session_id}:full_participation"
                if session.mode == PatchMode.LISTEN_ONLY
                else f"patch_switch:{session.session_id}:listen_only"
            )

            keyboard = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            mode_label,
                            callback_data=mode_action,
                        ),
                    ],
                    [
                        InlineKeyboardButton(
                            "🚪 Leave Call",
                            callback_data=f"patch_leave:{session.session_id}",
                        ),
                    ],
                ]
            )

            mode_display = (
                "👂 Listen Only"
                if session.mode == PatchMode.LISTEN_ONLY
                else "🗣️ Full Participation"
            )

            await self._bot.send_message(
                chat_id=session.patcher_telegram_id,
                text=(
                    f"📞 *Patch Session*\n\n"
                    f"Call ID: `{session.target_call_id}`\n"
                    f"Mode: {mode_display}\n"
                    f"Session: `{session.session_id}`\n\n"
                    "Use the buttons below to manage your session."
                ),
                reply_markup=keyboard,
                parse_mode="Markdown",
            )
        except Exception:
            logger.exception(
                "Failed to send PatchSessionPanel to agent %d",
                session.patcher_telegram_id,
            )

    async def _notify_call_owner(
        self,
        active_call: Any,
        patcher_agent: Agent,
        mode: PatchMode,
    ) -> None:
        """Notify the call owner that another agent has joined.

        Parameters
        ----------
        active_call : ActiveCallRecord
            The active call record.
        patcher_agent : Agent
            The agent who is patching in.
        mode : PatchMode
            The patch mode.

        Requirements: 4.4
        """
        if self._bot is None:
            return

        agent_name = (
            patcher_agent.username
            or str(patcher_agent.telegram_id)
        )
        mode_desc = (
            "listen-only 👂"
            if mode == PatchMode.LISTEN_ONLY
            else "full participation 🗣️"
        )

        try:
            await self._bot.send_message(
                chat_id=active_call.agent_telegram_id,
                text=(
                    f"👤 *Agent Joined Call*\n\n"
                    f"Agent **{agent_name}** has joined call "
                    f"`{active_call.call_id}` in {mode_desc} mode."
                ),
                parse_mode="Markdown",
            )
        except Exception:
            logger.exception(
                "Failed to notify call owner %d about patch join",
                active_call.agent_telegram_id,
            )

    async def _persist_audit_record(
        self,
        session_id: str,
        patcher_telegram_id: int,
        target_call_id: str,
        mode: str,
        joined_at: datetime,
    ) -> None:
        """Persist a new PatchAuditRecord to the database.

        Requirements: 19.1
        """
        try:
            async with get_session() as db:
                record = PatchAuditRecord(
                    session_id=session_id,
                    patcher_telegram_id=patcher_telegram_id,
                    target_call_id=target_call_id,
                    mode=mode,
                    joined_at=joined_at,
                )
                db.add(record)
                await db.commit()
            logger.debug(
                "Audit record persisted for session %s", session_id
            )
        except Exception:
            logger.exception(
                "Failed to persist audit record for session %s", session_id
            )

    async def _update_audit_mode_change(
        self,
        session_id: str,
        new_mode: str,
        timestamp: datetime,
    ) -> None:
        """Update the audit record with a mode change entry.

        Appends to the ``mode_changes_json`` field.

        Requirements: 19.2
        """
        try:
            async with get_session() as db:
                result = await db.execute(
                    select(PatchAuditRecord).where(
                        PatchAuditRecord.session_id == session_id
                    )
                )
                record = result.scalar_one_or_none()
                if record is None:
                    logger.warning(
                        "Audit record not found for session %s", session_id
                    )
                    return

                # Parse existing mode changes or start fresh
                existing: list = []
                if record.mode_changes_json:
                    try:
                        existing = json.loads(record.mode_changes_json)
                    except json.JSONDecodeError:
                        existing = []

                existing.append({
                    "mode": new_mode,
                    "timestamp": timestamp.isoformat(),
                })
                record.mode_changes_json = json.dumps(existing)
                record.mode = new_mode
                await db.commit()

            logger.debug(
                "Audit record updated with mode change for session %s",
                session_id,
            )
        except Exception:
            logger.exception(
                "Failed to update audit mode change for session %s",
                session_id,
            )

    async def _update_audit_leave(
        self,
        session_id: str,
        left_at: datetime,
        reason: str,
    ) -> None:
        """Update the audit record with leave timestamp and reason.

        Requirements: 19.3
        """
        try:
            async with get_session() as db:
                result = await db.execute(
                    select(PatchAuditRecord).where(
                        PatchAuditRecord.session_id == session_id
                    )
                )
                record = result.scalar_one_or_none()
                if record is None:
                    logger.warning(
                        "Audit record not found for session %s", session_id
                    )
                    return

                record.left_at = left_at
                record.leave_reason = reason
                await db.commit()

            logger.debug(
                "Audit record updated with leave for session %s "
                "(reason=%s)",
                session_id,
                reason,
            )
        except Exception:
            logger.exception(
                "Failed to update audit leave for session %s", session_id
            )
