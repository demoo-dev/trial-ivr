"""Call history conversation flow (Super_Admin only).

Provides a ConversationHandler factory for:
- Call History    (``build_call_history_handler``)

The flow follows the same patterns established in *self_service_flows.py*:
1. Entry: Super_Admin presses "Call History" in the Admin Panel
2. Access check: verify Super_Admin status
3. Prompt: date range selection via buttons
4. Display: CDRs formatted using same logic as callhistory_command
5. Back button to Admin Panel

Requirements: 14.1, 14.2, 18.1
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from bot.database import get_session
from bot.models import CallDetailRecord

logger = logging.getLogger(__name__)

# Shared keyboard helpers

_BACK_TO_ADMIN_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton(
        "🔙 Back to Admin Panel", callback_data="menu:admin_panel",
    )],
])

_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("❌ Cancel", callback_data="chflow:cancel")],
])

_DATE_RANGE_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("Last 24 Hours", callback_data="chflow:range:1"),
        InlineKeyboardButton("Last 7 Days", callback_data="chflow:range:7"),
    ],
    [
        InlineKeyboardButton("Last 30 Days", callback_data="chflow:range:30"),
        InlineKeyboardButton("Custom", callback_data="chflow:range:custom"),
    ],
    [InlineKeyboardButton("❌ Cancel", callback_data="chflow:cancel")],
])


# Helper functions

def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    return user_id == super_admin_id


def _restriction_message() -> str:
    return "🔒 This feature is restricted to administrators."


def _format_duration(seconds: int) -> str:
    """Format *seconds* as a human-readable duration string."""
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    return f"{minutes}m {secs}s"


def _format_transfer_details(cdr) -> str:
    """Return formatted transfer detail lines for a CDR, or empty string."""
    parts: list[str] = []
    if cdr.transfer_type:
        parts.append(f"  ↳ Transfer Type: {cdr.transfer_type}")
        if cdr.transfer_destination_telegram_id:
            parts.append(
                f"  ↳ Transfer Destination: {cdr.transfer_destination_telegram_id}"
            )
        if cdr.transfer_timestamp:
            parts.append(
                f"  ↳ Transfer Time: {cdr.transfer_timestamp.strftime('%Y-%m-%d %H:%M:%S')}"
            )
        if cdr.transfer_type == "warm" and cdr.three_party_duration_seconds is not None:
            parts.append(
                f"  ↳ Three-Party Duration: {cdr.three_party_duration_seconds}s"
            )
    return "\n".join(parts)


def _format_conference_participants(cdr) -> str:
    """Return formatted conference participant lines for a CDR, or empty string."""
    if not cdr.conference_participants_json:
        return ""
    try:
        participants = json.loads(cdr.conference_participants_json)
    except (json.JSONDecodeError, TypeError):
        return ""
    if not participants:
        return ""
    participant_strs = []
    for p in participants:
        tid = p.get("telegram_id", "unknown")
        joined = p.get("joined_at", "N/A")
        participant_strs.append(f"{tid} (joined {joined})")
    return "  ↳ Conference Participants: " + ", ".join(participant_strs)


async def _display_cdrs(cdrs, days: int, query_or_message, is_query: bool = True) -> None:
    """Format and display CDR records.

    Includes transfer details (type, destination, timestamp, three-party
    duration) and conference participant lists when present on the CDR.

    Requirements: 20.4
    """
    if not cdrs:
        text = f"📋 No call records found in the last {days} day(s)."
        if is_query:
            await query_or_message.edit_message_text(
                text, reply_markup=_BACK_TO_ADMIN_KEYBOARD,
            )
        else:
            await query_or_message.reply_text(
                text, reply_markup=_BACK_TO_ADMIN_KEYBOARD,
            )
        return

    lines = [f"📋 *Call History — last {days} day(s)* (max 50)\n"]
    for cdr in cdrs:
        start_str = (
            cdr.call_start.strftime("%Y-%m-%d %H:%M")
            if cdr.call_start
            else "N/A"
        )
        dur = _format_duration(cdr.duration_seconds or 0)
        lines.append(
            f"• `{cdr.call_id[:8]}…` | {start_str} | "
            f"{dur} | {cdr.disposition or 'unknown'} | "
            f"Agent {cdr.agent_telegram_id}"
        )

        # Transfer details (Requirement 20.4)
        transfer_info = _format_transfer_details(cdr)
        if transfer_info:
            lines.append(transfer_info)

        # Conference participants (Requirement 20.4)
        conf_info = _format_conference_participants(cdr)
        if conf_info:
            lines.append(conf_info)

    text = "\n".join(lines)
    if is_query:
        await query_or_message.edit_message_text(
            text, parse_mode="Markdown",
            reply_markup=_BACK_TO_ADMIN_KEYBOARD,
        )
    else:
        await query_or_message.reply_text(
            text, parse_mode="Markdown",
            reply_markup=_BACK_TO_ADMIN_KEYBOARD,
        )


# Shared fallback handlers

async def _chflow_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Cancel button."""
    query = update.callback_query
    await query.answer()
    context.user_data.pop("flow_state", None)
    await query.edit_message_text(
        "❌ Cancelled.",
        reply_markup=_BACK_TO_ADMIN_KEYBOARD,
    )
    return ConversationHandler.END


async def _chflow_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout."""
    context.user_data.pop("flow_state", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Call History flow timed out due to inactivity.",
            reply_markup=_BACK_TO_ADMIN_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# Call History flow
# ===================================================================

_CH_SELECT_RANGE = 0
_CH_CUSTOM_DAYS = 1


async def _call_history_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - verify Super_Admin and show date range buttons."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_ADMIN_KEYBOARD,
        )
        return ConversationHandler.END

    await query.edit_message_text(
        "📋 *Call History*\n\n"
        "Select a date range:",
        parse_mode="Markdown",
        reply_markup=_DATE_RANGE_KEYBOARD,
    )
    return _CH_SELECT_RANGE


async def _call_history_select_range(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle date range selection."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _CH_SELECT_RANGE

    range_val = parts[2]

    if range_val == "custom":
        await query.edit_message_text(
            "📋 *Call History — Custom Range*\n\n"
            "Please enter the number of days to look back:",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CH_CUSTOM_DAYS

    try:
        days = int(range_val)
    except ValueError:
        return _CH_SELECT_RANGE

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    try:
        async with get_session() as session:
            result = await session.execute(
                select(CallDetailRecord)
                .where(CallDetailRecord.call_start >= cutoff)
                .order_by(CallDetailRecord.call_start.desc())
                .limit(50)
            )
            cdrs = result.scalars().all()

        await _display_cdrs(cdrs, days, query, is_query=True)

    except SQLAlchemyError as exc:
        logger.error("Database error in call_history flow: %s", exc)
        await query.edit_message_text(
            "❌ Error querying call history. Please try again later.",
            reply_markup=_BACK_TO_ADMIN_KEYBOARD,
        )

    return ConversationHandler.END


async def _call_history_custom_days(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle custom days input."""
    text = update.message.text.strip()

    try:
        days = int(text)
        if days <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid number. Please enter a positive number of days:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CH_CUSTOM_DAYS

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    try:
        async with get_session() as session:
            result = await session.execute(
                select(CallDetailRecord)
                .where(CallDetailRecord.call_start >= cutoff)
                .order_by(CallDetailRecord.call_start.desc())
                .limit(50)
            )
            cdrs = result.scalars().all()

        await _display_cdrs(cdrs, days, update.message, is_query=False)

    except SQLAlchemyError as exc:
        logger.error("Database error in call_history custom flow: %s", exc)
        await update.message.reply_text(
            "❌ Error querying call history. Please try again later.",
            reply_markup=_BACK_TO_ADMIN_KEYBOARD,
        )

    return ConversationHandler.END


# ===================================================================
# ConversationHandler factory
# ===================================================================

def build_call_history_handler() -> ConversationHandler:
    """Build the Call History ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _call_history_entry, pattern=r"^admin:call_history$"
            ),
        ],
        states={
            _CH_SELECT_RANGE: [
                CallbackQueryHandler(
                    _call_history_select_range, pattern=r"^chflow:range:"
                ),
            ],
            _CH_CUSTOM_DAYS: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _call_history_custom_days
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _chflow_timeout),
                CallbackQueryHandler(_chflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_chflow_cancel, pattern=r"^chflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
