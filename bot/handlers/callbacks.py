"""
Live Call Control Panel — Telegram inline keyboard for real-time call control.

Provides an inline keyboard with Mute, Hold, Transfer, Hang Up,
Voice Effect (disabled), and Translate (disabled) buttons.  Each button
callback triggers the corresponding ARI operation and the panel message
is edited in-place to reflect state changes.

Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7, 9.8, 9.9,
              10.1, 10.2, 10.3, 11.3, 12.3
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.ext import ContextTypes

from ..database import get_session
from ..models import Agent
from ..telephony.call_patcher import PatchMode
from ..access_control import require_authorized

logger = logging.getLogger(__name__)

# ── Internal state tracking ──────────────────────────────────────────
# call_id -> {"muted": bool, "held": bool}
_panel_states: Dict[str, Dict[str, Any]] = {}


# ── Keyboard builders ────────────────────────────────────────────────

def _build_panel_keyboard(
    call_id: str,
    muted: bool = False,
    held: bool = False,
    warm_transfer_in_progress: bool = False,
    participant_count: int = 0,
    participants: Optional[list] = None,
) -> InlineKeyboardMarkup:
    """Build the inline keyboard for an active call.

    Parameters
    ----------
    call_id : str
        Unique call identifier embedded in every callback.
    muted : bool
        Current mute state — determines button label.
    held : bool
        Current hold state — determines button label.
    warm_transfer_in_progress : bool
        Whether a warm transfer is currently active — shows
        Complete/Cancel buttons instead of transfer buttons.
    participant_count : int
        Current number of participants in the conference bridge.
        Displayed when > 0.
    participants : list or None
        List of channel IDs for added participants. Each gets a
        "Remove Party" button.

    Requirements: 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 9.5
    """
    if participants is None:
        participants = []

    mute_label = "🔊 Unmute" if muted else "🔇 Mute"
    mute_action = f"unmute:{call_id}" if muted else f"mute:{call_id}"

    hold_label = "▶️ Resume" if held else "⏸️ Hold"
    hold_action = f"resume:{call_id}" if held else f"hold:{call_id}"

    keyboard = [
        # Row 1: Mute, Hold
        [
            InlineKeyboardButton(mute_label, callback_data=mute_action),
            InlineKeyboardButton(hold_label, callback_data=hold_action),
        ],
        # Row 2: Transfer (legacy), Hang Up
        [
            InlineKeyboardButton("📲 Transfer", callback_data=f"transfer:{call_id}"),
            InlineKeyboardButton("📕 Hang Up", callback_data=f"hangup:{call_id}"),
        ],
    ]

    # Row 3: Transfer and conference buttons (Req 10.1)
    if warm_transfer_in_progress:
        # Show Complete / Cancel during warm transfer (Req 10.5)
        keyboard.append([
            InlineKeyboardButton("✅ Complete Transfer", callback_data=f"complete_transfer:{call_id}"),
            InlineKeyboardButton("❌ Cancel Transfer", callback_data=f"cancel_transfer:{call_id}"),
        ])
    else:
        keyboard.append([
            InlineKeyboardButton("🔀 Warm Transfer", callback_data=f"warm_transfer:{call_id}"),
            InlineKeyboardButton("⏩ Blind Transfer", callback_data=f"blind_transfer:{call_id}"),
            InlineKeyboardButton("➕ Add Party", callback_data=f"add_party:{call_id}"),
        ])

    # Participant count display (Req 9.5)
    if participant_count > 0:
        keyboard.append([
            InlineKeyboardButton(
                f"👥 Participants: {participant_count}",
                callback_data=f"noop:{call_id}",
            ),
        ])

    # Remove Party buttons for each added participant (Req 9.5, 10.6)
    for ch_id in participants:
        keyboard.append([
            InlineKeyboardButton(
                f"🗑️ Remove {ch_id}",
                callback_data=f"remove_party:{call_id}:{ch_id}",
            ),
        ])

    # Row: Voice Effect, Translate
    keyboard.append([
        InlineKeyboardButton("🎭 Voice Effect", callback_data=f"voice_effect:{call_id}"),
        InlineKeyboardButton("🌐 Translate", callback_data=f"translate:{call_id}"),
    ])

    return InlineKeyboardMarkup(keyboard)


def _build_hold_music_keyboard(
    call_id: str,
    options: Dict[str, str],
) -> InlineKeyboardMarkup:
    """Build an inline keyboard for hold music selection.

    Parameters
    ----------
    call_id : str
        Unique call identifier.
    options : dict[str, str]
        Mapping of display name → ARI media URI.
    """
    buttons = [
        [InlineKeyboardButton(f"🎵 {name}", callback_data=f"hold_music:{call_id}:{name}")]
        for name in options
    ]
    buttons.append(
        [InlineKeyboardButton("❌ Cancel", callback_data=f"hold_cancel:{call_id}")]
    )
    return InlineKeyboardMarkup(buttons)


def _build_ended_keyboard(call_id: str) -> InlineKeyboardMarkup:
    """Build a disabled keyboard shown after a call ends."""
    keyboard = [
        [
            InlineKeyboardButton("🔇 Mute", callback_data=f"noop:{call_id}"),
            InlineKeyboardButton("⏸️ Hold", callback_data=f"noop:{call_id}"),
        ],
        [
            InlineKeyboardButton("📲 Transfer", callback_data=f"noop:{call_id}"),
            InlineKeyboardButton("📕 Hang Up", callback_data=f"noop:{call_id}"),
        ],
        [
            InlineKeyboardButton("🎭 Voice Effect", callback_data=f"noop:{call_id}"),
            InlineKeyboardButton("🌐 Translate", callback_data=f"noop:{call_id}"),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


# ── Patch session panel state ────────────────────────────────────────
# session_id -> {"muted": bool, "mode": str}
_patch_panel_states: Dict[str, Dict[str, Any]] = {}


def _build_patch_panel_keyboard(
    session_id: str,
    mode: str = "listen_only",
    muted: bool = False,
) -> InlineKeyboardMarkup:
    """Build the inline keyboard for a patch session control panel.

    Parameters
    ----------
    session_id : str
        Unique patch session identifier embedded in every callback.
    mode : str
        Current patch mode — ``"listen_only"`` or ``"full_participation"``.
    muted : bool
        Current self-mute state — determines mute button label.

    Requirements: 5.1
    """
    # Switch Mode button — toggles between listen-only and full-participation
    if mode == "listen_only":
        switch_label = "🔄 Switch to Full Participation"
        target_mode = "full_participation"
    else:
        switch_label = "🔄 Switch to Listen Only"
        target_mode = "listen_only"

    # Mute/Unmute button — self-mute toggle
    mute_label = "🔊 Unmute" if muted else "🔇 Mute"

    keyboard = [
        [
            InlineKeyboardButton(
                switch_label,
                callback_data=f"patch_switch:{session_id}:{target_mode}",
            ),
        ],
        [
            InlineKeyboardButton(
                mute_label,
                callback_data=f"patch_mute:{session_id}",
            ),
        ],
        [
            InlineKeyboardButton(
                "🚪 Leave Call",
                callback_data=f"patch_leave:{session_id}",
            ),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


# ── Public API ───────────────────────────────────────────────────────


class LiveControlPanel:
    """Sends and manages the inline-keyboard control panel for active calls."""

    @staticmethod
    async def send_panel(chat_id: int, call_id: str, bot: Bot) -> Message:
        """Send the live control panel to an agent.

        Parameters
        ----------
        chat_id : int
            Telegram chat ID of the agent.
        call_id : str
            Unique call identifier.
        bot : Bot
            The Telegram Bot instance.

        Returns
        -------
        Message
            The sent Telegram message containing the panel.
        """
        _panel_states[call_id] = {"muted": False, "held": False}

        keyboard = _build_panel_keyboard(call_id, muted=False, held=False)
        message = await bot.send_message(
            chat_id=chat_id,
            text=(
                "📞 *Live Call Control*\n\n"
                f"Call ID: `{call_id}`\n"
                "Status: 🟢 Connected\n\n"
                "Use the buttons below to control the call."
            ),
            reply_markup=keyboard,
            parse_mode="Markdown",
        )
        logger.info("Sent live control panel for call %s to chat %d", call_id, chat_id)
        return message

    @staticmethod
    async def end_panel(chat_id: int, call_id: str, bot: Bot, message_id: int) -> None:
        """Update the panel to show "Call Ended" with all buttons disabled.

        Parameters
        ----------
        chat_id : int
            Telegram chat ID of the agent.
        call_id : str
            Unique call identifier.
        bot : Bot
            The Telegram Bot instance.
        message_id : int
            The message ID of the panel to edit.
        """
        _panel_states.pop(call_id, None)

        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=(
                    "📞 *Live Call Control*\n\n"
                    f"Call ID: `{call_id}`\n"
                    "Status: 🔴 Call Ended\n\n"
                    "This call has ended."
                ),
                reply_markup=_build_ended_keyboard(call_id),
                parse_mode="Markdown",
            )
        except Exception as exc:
            logger.error("Failed to update panel to ended state: %s", exc)


# ── Callback dispatcher ──────────────────────────────────────────────


@require_authorized
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route inline-keyboard callbacks to the appropriate handler.

    Callback data format: ``"action:call_id"`` or ``"action:call_id:extra"``.
    """
    query = update.callback_query
    if query is None:
        return

    await query.answer()

    data = query.data or ""
    parts = data.split(":", maxsplit=2)
    if len(parts) < 2:
        logger.warning("Malformed callback data: %s", data)
        return

    action = parts[0]
    call_id = parts[1]
    extra = parts[2] if len(parts) > 2 else None

    # Retrieve managers from bot_data
    ari_manager = context.bot_data.get("ari_manager")
    conference_manager = context.bot_data.get("conference_manager")
    call_tracker = context.bot_data.get("call_tracker")
    call_state_manager = context.bot_data.get("call_state_manager")

    # Resolve the agent's call state
    agent_telegram_id = update.effective_user.id if update.effective_user else None
    call_state = None
    if call_state_manager and agent_telegram_id:
        call_state = await call_state_manager.get_state(agent_telegram_id)

    # ── noop (disabled buttons) ──────────────────────────────────
    if action == "noop":
        return

    # ── Mute / Unmute (Req 9.3, 9.4) ────────────────────────────
    if action == "mute":
        await _handle_mute(query, call_id, call_state, ari_manager)
        return

    if action == "unmute":
        await _handle_unmute(query, call_id, call_state, ari_manager)
        return

    # ── Hold (Req 9.5, 10.1, 10.2) ──────────────────────────────
    if action == "hold":
        await _handle_hold(query, call_id, call_state, conference_manager, agent_telegram_id)
        return

    if action == "hold_music":
        await _handle_hold_music_selection(
            query, call_id, extra, call_state, conference_manager, agent_telegram_id,
        )
        return

    if action == "hold_cancel":
        # Agent cancelled hold music selection — restore the panel
        state = _panel_states.get(call_id, {"muted": False, "held": False})
        await _edit_panel(query, call_id, state["muted"], state["held"])
        return

    # ── Resume (Req 9.6) ─────────────────────────────────────────
    if action == "resume":
        await _handle_resume(query, call_id, call_state, conference_manager)
        return

    # ── Transfer (Req 9.7) ───────────────────────────────────────
    if action == "transfer":
        await _handle_transfer(query, call_id, call_state, ari_manager)
        return

    # ── Warm Transfer (Req 10.2) ─────────────────────────────────
    transfer_manager = context.bot_data.get("transfer_manager")

    if action == "warm_transfer":
        await _handle_warm_transfer(query, call_id, transfer_manager, agent_telegram_id)
        return

    # ── Blind Transfer (Req 10.3) ────────────────────────────────
    if action == "blind_transfer":
        await _handle_blind_transfer(query, call_id, transfer_manager, agent_telegram_id)
        return

    # ── Add Party (Req 10.4) ─────────────────────────────────────
    if action == "add_party":
        await _handle_add_party(query, call_id, transfer_manager, agent_telegram_id)
        return

    # ── Complete Transfer (Req 10.5) ─────────────────────────────
    if action == "complete_transfer":
        await _handle_complete_transfer(query, call_id, transfer_manager)
        return

    # ── Cancel Transfer (Req 10.6) ───────────────────────────────
    if action == "cancel_transfer":
        await _handle_cancel_transfer(query, call_id, transfer_manager)
        return

    # ── Remove Party (Req 9.5) ───────────────────────────────────
    if action == "remove_party":
        await _handle_remove_party(query, call_id, extra, transfer_manager)
        return

    # ── Hang Up (Req 9.8) ────────────────────────────────────────
    if action == "hangup":
        await _handle_hangup(query, call_id, call_state, ari_manager, call_tracker)
        return

    # ── Voice Effect scaffold (Req 11.3) ─────────────────────────
    if action == "voice_effect":
        await query.answer("🎭 Voice Effect — Coming Soon", show_alert=True)
        return

    # ── Translate scaffold (Req 12.3) ────────────────────────────
    if action == "translate":
        await query.answer("🌐 Translate — Coming Soon", show_alert=True)
        return

    # ── Patch Session Panel callbacks (Req 5.1) ──────────────────
    call_patcher = context.bot_data.get("call_patcher")

    if action == "patch_switch":
        await _handle_patch_switch(query, call_id, extra, call_patcher)
        return

    if action == "patch_mute":
        await _handle_patch_mute(query, call_id, call_patcher)
        return

    if action == "patch_leave":
        await _handle_patch_leave(query, call_id, call_patcher)
        return

    logger.warning("Unknown callback action: %s", action)


# ── Individual action handlers ───────────────────────────────────────


async def _handle_mute(query, call_id: str, call_state, ari_manager) -> None:
    """Mute the agent's channel and toggle the button label (Req 9.3)."""
    if not ari_manager or not call_state:
        await query.answer("⚠️ Call control unavailable", show_alert=True)
        return

    success = await ari_manager.mute_channel(call_state.agent_channel_id)
    if success:
        state = _panel_states.setdefault(call_id, {"muted": False, "held": False})
        state["muted"] = True
        await _edit_panel(query, call_id, muted=True, held=state["held"])
    else:
        await query.answer("⚠️ Failed to mute", show_alert=True)


async def _handle_unmute(query, call_id: str, call_state, ari_manager) -> None:
    """Unmute the agent's channel and toggle the button label (Req 9.4)."""
    if not ari_manager or not call_state:
        await query.answer("⚠️ Call control unavailable", show_alert=True)
        return

    success = await ari_manager.unmute_channel(call_state.agent_channel_id)
    if success:
        state = _panel_states.setdefault(call_id, {"muted": False, "held": False})
        state["muted"] = False
        await _edit_panel(query, call_id, muted=False, held=state["held"])
    else:
        await query.answer("⚠️ Failed to unmute", show_alert=True)


async def _handle_hold(
    query, call_id: str, call_state, conference_manager, agent_telegram_id: Optional[int],
) -> None:
    """Show hold music selection keyboard (Req 9.5, 10.1).

    If the agent has a default hold music preference stored in the DB,
    skip the selection and use it directly.
    """
    if not conference_manager or not call_state:
        await query.answer("⚠️ Call control unavailable", show_alert=True)
        return

    # Check for stored default hold music preference (Req 10.3)
    default_music = None
    if agent_telegram_id:
        try:
            async with get_session() as session:
                from sqlalchemy import select
                result = await session.execute(
                    select(Agent.default_hold_music).where(
                        Agent.telegram_id == agent_telegram_id
                    )
                )
                default_music = result.scalar_one_or_none()
        except Exception as exc:
            logger.error("Failed to fetch default hold music: %s", exc)

    options = conference_manager.get_hold_music_options()

    if default_music and default_music in options:
        # Use the stored default directly
        music_uri = options[default_music]
        success = await conference_manager.hold_channel(
            call_state.target_channel_id,
            call_state.bridge_id,
            music_uri,
        )
        if success:
            state = _panel_states.setdefault(call_id, {"muted": False, "held": False})
            state["held"] = True
            await _edit_panel(query, call_id, muted=state["muted"], held=True)
        else:
            await query.answer("⚠️ Failed to place on hold", show_alert=True)
    else:
        # Show hold music selection keyboard
        keyboard = _build_hold_music_keyboard(call_id, options)
        try:
            await query.edit_message_text(
                text=(
                    "📞 *Live Call Control*\n\n"
                    f"Call ID: `{call_id}`\n"
                    "🎵 Select hold music:"
                ),
                reply_markup=keyboard,
                parse_mode="Markdown",
            )
        except Exception as exc:
            logger.error("Failed to show hold music selection: %s", exc)


async def _handle_hold_music_selection(
    query,
    call_id: str,
    music_name: Optional[str],
    call_state,
    conference_manager,
    agent_telegram_id: Optional[int],
) -> None:
    """Handle hold music selection and place the target on hold (Req 10.2)."""
    if not conference_manager or not call_state or not music_name:
        await query.answer("⚠️ Call control unavailable", show_alert=True)
        return

    options = conference_manager.get_hold_music_options()
    music_uri = options.get(music_name)
    if not music_uri:
        await query.answer("⚠️ Invalid music selection", show_alert=True)
        return

    success = await conference_manager.hold_channel(
        call_state.target_channel_id,
        call_state.bridge_id,
        music_uri,
    )
    if success:
        state = _panel_states.setdefault(call_id, {"muted": False, "held": False})
        state["held"] = True
        await _edit_panel(query, call_id, muted=state["muted"], held=True)

        # Store the agent's hold music preference in DB (Req 10.3)
        if agent_telegram_id:
            try:
                async with get_session() as session:
                    from sqlalchemy import select, update as sql_update
                    result = await session.execute(
                        select(Agent).where(Agent.telegram_id == agent_telegram_id)
                    )
                    agent = result.scalar_one_or_none()
                    if agent:
                        agent.default_hold_music = music_name
                        await session.commit()
            except Exception as exc:
                logger.error("Failed to store hold music preference: %s", exc)
    else:
        await query.answer("⚠️ Failed to place on hold", show_alert=True)
        # Restore the main panel
        state = _panel_states.get(call_id, {"muted": False, "held": False})
        await _edit_panel(query, call_id, state["muted"], state["held"])


async def _handle_resume(query, call_id: str, call_state, conference_manager) -> None:
    """Resume the target channel from hold (Req 9.6)."""
    if not conference_manager or not call_state:
        await query.answer("⚠️ Call control unavailable", show_alert=True)
        return

    success = await conference_manager.resume_channel(
        call_state.target_channel_id,
        call_state.bridge_id,
    )
    if success:
        state = _panel_states.setdefault(call_id, {"muted": False, "held": False})
        state["held"] = False
        await _edit_panel(query, call_id, muted=state["muted"], held=False)
    else:
        await query.answer("⚠️ Failed to resume", show_alert=True)


async def _handle_transfer(query, call_id: str, call_state, ari_manager) -> None:
    """Prompt agent for transfer destination (Req 9.7).

    The actual transfer is a two-step process:
    1. This handler replies asking for the destination number.
    2. A separate message handler (wired in main.py) captures the number,
       originates a new call, bridges the target with the new destination,
       and removes the agent from the bridge.

    For now, we prompt the agent and store the pending transfer state.
    """
    if not ari_manager or not call_state:
        await query.answer("⚠️ Call control unavailable", show_alert=True)
        return

    try:
        await query.edit_message_text(
            text=(
                "📞 *Live Call Control — Transfer*\n\n"
                f"Call ID: `{call_id}`\n\n"
                "📲 Please reply with the destination phone number\n"
                "in E.164 format (e.g. `+1234567890`).\n\n"
                "Type /cancel to abort the transfer."
            ),
            parse_mode="Markdown",
        )
        # Store pending transfer state so a message handler can pick it up
        _panel_states.setdefault(call_id, {})["transfer_pending"] = True
    except Exception as exc:
        logger.error("Failed to show transfer prompt: %s", exc)


async def _handle_warm_transfer(query, call_id: str, transfer_manager, agent_telegram_id) -> None:
    """Prompt agent to select destination for warm transfer (Req 10.2).

    For now, acknowledges the action and shows a placeholder prompt.
    The full flow will be wired when TransferManager is integrated.
    """
    if not transfer_manager:
        await query.answer("⚠️ Transfer unavailable", show_alert=True)
        return

    try:
        await query.edit_message_text(
            text=(
                "📞 *Live Call Control — Warm Transfer*\n\n"
                f"Call ID: `{call_id}`\n\n"
                "🔀 Please select a destination agent or reply with\n"
                "the destination phone number to initiate a warm transfer.\n\n"
                "Type /cancel to abort."
            ),
            parse_mode="Markdown",
        )
        _panel_states.setdefault(call_id, {})["warm_transfer_pending"] = True
    except Exception as exc:
        logger.error("Failed to show warm transfer prompt: %s", exc)


async def _handle_blind_transfer(query, call_id: str, transfer_manager, agent_telegram_id) -> None:
    """Prompt agent to select destination for blind transfer (Req 10.3).

    For now, acknowledges the action and shows a placeholder prompt.
    """
    if not transfer_manager:
        await query.answer("⚠️ Transfer unavailable", show_alert=True)
        return

    try:
        await query.edit_message_text(
            text=(
                "📞 *Live Call Control — Blind Transfer*\n\n"
                f"Call ID: `{call_id}`\n\n"
                "⏩ Please select a destination agent or reply with\n"
                "the destination phone number to initiate a blind transfer.\n\n"
                "Type /cancel to abort."
            ),
            parse_mode="Markdown",
        )
        _panel_states.setdefault(call_id, {})["blind_transfer_pending"] = True
    except Exception as exc:
        logger.error("Failed to show blind transfer prompt: %s", exc)


async def _handle_add_party(query, call_id: str, transfer_manager, agent_telegram_id) -> None:
    """Prompt agent to select a party to add to the conference (Req 10.4).

    For now, acknowledges the action and shows a placeholder prompt.
    """
    if not transfer_manager:
        await query.answer("⚠️ Conference unavailable", show_alert=True)
        return

    try:
        await query.edit_message_text(
            text=(
                "📞 *Live Call Control — Add Party*\n\n"
                f"Call ID: `{call_id}`\n\n"
                "➕ Please select an agent to add to the conference\n"
                "or reply with the phone number.\n\n"
                "Type /cancel to abort."
            ),
            parse_mode="Markdown",
        )
        _panel_states.setdefault(call_id, {})["add_party_pending"] = True
    except Exception as exc:
        logger.error("Failed to show add party prompt: %s", exc)


async def _handle_complete_transfer(query, call_id: str, transfer_manager) -> None:
    """Complete a warm transfer by removing the originator (Req 10.5)."""
    if not transfer_manager:
        await query.answer("⚠️ Transfer unavailable", show_alert=True)
        return

    # Find the active transfer for this call
    transfer_id = None
    for tid, ctx in transfer_manager._active_transfers.items():
        if ctx.call_id == call_id:
            transfer_id = tid
            break

    if transfer_id is None:
        await query.answer("⚠️ No active transfer found", show_alert=True)
        return

    success = await transfer_manager.complete_warm_transfer(transfer_id)
    if success:
        try:
            await query.edit_message_text(
                text=(
                    "📞 *Live Call Control*\n\n"
                    f"Call ID: `{call_id}`\n"
                    "Status: ✅ Transfer Completed\n\n"
                    "You have been disconnected. The other parties remain connected."
                ),
                parse_mode="Markdown",
            )
        except Exception as exc:
            logger.error("Failed to update panel after transfer complete: %s", exc)
        _panel_states.pop(call_id, None)
    else:
        await query.answer("⚠️ Failed to complete transfer", show_alert=True)


async def _handle_cancel_transfer(query, call_id: str, transfer_manager) -> None:
    """Cancel a warm transfer, restoring the 2-party call (Req 10.6)."""
    if not transfer_manager:
        await query.answer("⚠️ Transfer unavailable", show_alert=True)
        return

    # Find the active transfer for this call
    transfer_id = None
    for tid, ctx in transfer_manager._active_transfers.items():
        if ctx.call_id == call_id:
            transfer_id = tid
            break

    if transfer_id is None:
        await query.answer("⚠️ No active transfer found", show_alert=True)
        return

    success = await transfer_manager.cancel_warm_transfer(transfer_id)
    if success:
        state = _panel_states.get(call_id, {"muted": False, "held": False})
        state.pop("warm_transfer_in_progress", None)
        await _edit_panel(query, call_id, state.get("muted", False), state.get("held", False))
        await query.answer("Transfer cancelled — 2-party call restored")
    else:
        await query.answer("⚠️ Failed to cancel transfer", show_alert=True)


async def _handle_remove_party(query, call_id: str, channel_id: Optional[str], transfer_manager) -> None:
    """Remove a specific party from the conference (Req 9.5, 9.6)."""
    if not transfer_manager or not channel_id:
        await query.answer("⚠️ Conference unavailable", show_alert=True)
        return

    success = await transfer_manager.remove_party(call_id, channel_id)
    if success:
        state = _panel_states.get(call_id, {"muted": False, "held": False})
        await _edit_panel(query, call_id, state.get("muted", False), state.get("held", False))
        await query.answer(f"Removed party {channel_id}")
    else:
        await query.answer("⚠️ Failed to remove party", show_alert=True)


async def _handle_hangup(query, call_id: str, call_state, ari_manager, call_tracker) -> None:
    """Destroy the bridge and hang up all channels (Req 9.8)."""
    if not ari_manager or not call_state:
        await query.answer("⚠️ Call control unavailable", show_alert=True)
        return

    # Destroy the bridge
    await ari_manager.destroy_bridge(call_state.bridge_id)

    # Hang up both channels
    if call_state.agent_channel_id:
        await ari_manager.hangup_channel(call_state.agent_channel_id)
    if call_state.target_channel_id:
        await ari_manager.hangup_channel(call_state.target_channel_id)

    # End the call in the tracker
    if call_tracker:
        try:
            await call_tracker.end_call(call_id, "answered")
        except (KeyError, Exception) as exc:
            logger.error("Failed to end call in tracker: %s", exc)

    # Update panel to "Call Ended" (Req 9.9)
    _panel_states.pop(call_id, None)
    try:
        await query.edit_message_text(
            text=(
                "📞 *Live Call Control*\n\n"
                f"Call ID: `{call_id}`\n"
                "Status: 🔴 Call Ended\n\n"
                "This call has ended."
            ),
            reply_markup=_build_ended_keyboard(call_id),
            parse_mode="Markdown",
        )
    except Exception as exc:
        logger.error("Failed to update panel to ended state: %s", exc)


# ── Patch session action handlers ────────────────────────────────────


async def _handle_patch_switch(query, session_id: str, target_mode: Optional[str], call_patcher) -> None:
    """Switch patch session mode between listen-only and full-participation (Req 5.1, 5.2, 5.3)."""
    if not call_patcher or not target_mode:
        await query.answer("⚠️ Patch control unavailable", show_alert=True)
        return

    new_mode = PatchMode(target_mode)
    success = await call_patcher.switch_mode(session_id, new_mode)
    if success:
        state = _patch_panel_states.setdefault(session_id, {"muted": False, "mode": "listen_only"})
        state["mode"] = target_mode
        await _edit_patch_panel(query, session_id, mode=target_mode, muted=state["muted"])
    else:
        await query.answer("⚠️ Failed to switch mode", show_alert=True)


async def _handle_patch_mute(query, session_id: str, call_patcher) -> None:
    """Toggle mute on the patcher's channel (Req 5.1)."""
    if not call_patcher:
        await query.answer("⚠️ Patch control unavailable", show_alert=True)
        return

    state = _patch_panel_states.setdefault(session_id, {"muted": False, "mode": "listen_only"})
    currently_muted = state["muted"]

    # Access the patcher's session to get the channel ID
    session = call_patcher._sessions.get(session_id)
    if session is None:
        await query.answer("⚠️ Patch session not found", show_alert=True)
        return

    ari = call_patcher._ari
    if currently_muted:
        success = await ari.unmute_channel(session.patcher_channel_id)
    else:
        success = await ari.mute_channel(session.patcher_channel_id)

    if success:
        state["muted"] = not currently_muted
        await _edit_patch_panel(query, session_id, mode=state["mode"], muted=state["muted"])
    else:
        await query.answer("⚠️ Failed to toggle mute", show_alert=True)


async def _handle_patch_leave(query, session_id: str, call_patcher) -> None:
    """Leave the patched call (Req 5.1, 5.4)."""
    if not call_patcher:
        await query.answer("⚠️ Patch control unavailable", show_alert=True)
        return

    success = await call_patcher.leave_call(session_id)
    if success:
        _patch_panel_states.pop(session_id, None)
        try:
            await query.edit_message_text(
                text=(
                    "📞 *Patch Session*\n\n"
                    "Status: 🔴 Left Call\n\n"
                    "You have left the patched call."
                ),
                parse_mode="Markdown",
            )
        except Exception as exc:
            logger.error("Failed to update patch panel to left state: %s", exc)
    else:
        await query.answer("⚠️ Failed to leave call", show_alert=True)


async def _edit_patch_panel(
    query,
    session_id: str,
    mode: str,
    muted: bool,
) -> None:
    """Edit the patch session panel message in-place to reflect current state."""
    mode_display = (
        "👂 Listen Only" if mode == "listen_only" else "🗣️ Full Participation"
    )
    mute_display = "🔇 Muted" if muted else "🔊 Active"

    keyboard = _build_patch_panel_keyboard(session_id, mode=mode, muted=muted)
    try:
        await query.edit_message_text(
            text=(
                "📞 *Patch Session*\n\n"
                f"Mode: {mode_display}\n"
                f"Mic: {mute_display}\n\n"
                "Use the buttons below to manage your session."
            ),
            reply_markup=keyboard,
            parse_mode="Markdown",
        )
    except Exception as exc:
        logger.error("Failed to edit patch panel message: %s", exc)


def get_patch_panel_state(session_id: str) -> Optional[Dict[str, Any]]:
    """Return the current patch panel state for a session, or None."""
    return _patch_panel_states.get(session_id)


def clear_patch_panel_state(session_id: str) -> None:
    """Remove patch panel state for a session."""
    _patch_panel_states.pop(session_id, None)


# ── Helpers ──────────────────────────────────────────────────────────


async def _edit_panel(
    query,
    call_id: str,
    muted: bool,
    held: bool,
    warm_transfer_in_progress: bool = False,
    participant_count: int = 0,
    participants: Optional[list] = None,
) -> None:
    """Edit the panel message in-place to reflect current state."""
    status = "🟢 Connected"
    if held:
        status = "⏸️ On Hold"

    mute_status = "🔇 Muted" if muted else "🔊 Active"

    extra_info = ""
    if participant_count > 0:
        extra_info += f"Participants: {participant_count}\n"
    if warm_transfer_in_progress:
        extra_info += "Transfer: 🔀 In Progress\n"

    keyboard = _build_panel_keyboard(
        call_id,
        muted=muted,
        held=held,
        warm_transfer_in_progress=warm_transfer_in_progress,
        participant_count=participant_count,
        participants=participants if participants else [],
    )
    try:
        await query.edit_message_text(
            text=(
                "📞 *Live Call Control*\n\n"
                f"Call ID: `{call_id}`\n"
                f"Status: {status}\n"
                f"Mic: {mute_status}\n"
                f"{extra_info}\n"
                "Use the buttons below to control the call."
            ),
            reply_markup=keyboard,
            parse_mode="Markdown",
        )
    except Exception as exc:
        logger.error("Failed to edit panel message: %s", exc)


def get_panel_state(call_id: str) -> Optional[Dict[str, Any]]:
    """Return the current panel state for a call, or None."""
    return _panel_states.get(call_id)


def clear_panel_state(call_id: str) -> None:
    """Remove panel state for a call (e.g. on external call end)."""
    _panel_states.pop(call_id, None)
