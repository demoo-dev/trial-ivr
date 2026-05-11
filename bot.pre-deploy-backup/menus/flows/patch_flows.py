"""Call patching command flows.

Provides:
- ``/patch <call_id> <mode>`` command handler
- ``/patchhistory`` command for Super_Admin audit queries

Requirements: 4.1, 6.1, 19.4
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ConversationHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from bot.database import get_session
from bot.models import PatchAuditRecord
from bot.telephony.call_patcher import PatchMode

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Shared keyboards
# ---------------------------------------------------------------------------

_BACK_TO_MAIN_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="nav:main_menu")],
])

_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("❌ Cancel", callback_data="patchflow:cancel")],
])


def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    return user_id == super_admin_id


# ===================================================================
# 1. /patch <call_id> <mode> command handler
# ===================================================================

async def _patch_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle ``/patch <call_id> [listen_only|full_participation]``.

    Usage:
        /patch abc123 listen_only
        /patch abc123 full_participation
        /patch abc123              (defaults to listen_only)

    Requirements: 4.1, 6.1
    """
    args = context.args or []

    if len(args) < 1:
        await update.message.reply_text(
            "📞 *Patch Into Call*\n\n"
            "Usage: `/patch <call_id> [mode]`\n\n"
            "Modes:\n"
            "• `listen_only` — hear all parties, cannot be heard (default)\n"
            "• `full_participation` — full two-way audio\n\n"
            "Example: `/patch abc123 listen_only`",
            parse_mode="Markdown",
        )
        return

    call_id = args[0]
    mode_str = args[1] if len(args) > 1 else "listen_only"

    # Validate mode
    try:
        mode = PatchMode(mode_str)
    except ValueError:
        await update.message.reply_text(
            f"❌ Invalid mode: `{mode_str}`\n\n"
            "Valid modes: `listen_only`, `full_participation`",
            parse_mode="Markdown",
        )
        return

    # Get CallPatcher from bot_data
    call_patcher = context.bot_data.get("call_patcher")
    if call_patcher is None:
        await update.message.reply_text(
            "❌ Call patching is not available.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
        return

    # Get agent's phone number from DB
    from bot.models import Agent

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(
                    Agent.telegram_id == update.effective_user.id
                )
            )
            agent = result.scalar_one_or_none()

        if agent is None or not agent.phone_number:
            await update.message.reply_text(
                "❌ You must be a registered agent with a phone number.\n"
                "Use the main menu to set your phone number first.",
                reply_markup=_BACK_TO_MAIN_KEYBOARD,
            )
            return

        phone = agent.phone_number

    except SQLAlchemyError as exc:
        logger.error("Database error in patch command: %s", exc)
        await update.message.reply_text(
            "❌ Database error. Please try again.",
        )
        return

    await update.message.reply_text(
        f"📞 Patching into call `{call_id}` in *{mode.value}* mode...",
        parse_mode="Markdown",
    )

    result = await call_patcher.patch_into_call(
        call_id=call_id,
        patcher_telegram_id=update.effective_user.id,
        patcher_phone=phone,
        mode=mode,
    )

    if result["success"]:
        await update.message.reply_text(
            f"✅ {result['message']}\n\n"
            f"Session ID: `{result['session_id']}`",
            parse_mode="Markdown",
        )
    else:
        await update.message.reply_text(
            f"❌ {result['message']}",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )


# ===================================================================
# 2. /patchhistory command — Super_Admin audit queries
# ===================================================================

# ConversationHandler states
_PH_FILTER = 0
_PH_VALUE = 1


async def _patchhistory_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point for /patchhistory — verify Super_Admin and show filter options."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text(
            "🔒 This command is restricted to administrators.",
        )
        return ConversationHandler.END

    context.user_data["patchflow_history"] = {}

    filter_keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📅 By Date", callback_data="patchflow:filter:date"),
            InlineKeyboardButton("👤 By Patcher", callback_data="patchflow:filter:patcher"),
        ],
        [
            InlineKeyboardButton("📞 By Call ID", callback_data="patchflow:filter:call"),
            InlineKeyboardButton("📋 All Recent", callback_data="patchflow:filter:all"),
        ],
        [InlineKeyboardButton("❌ Cancel", callback_data="patchflow:cancel")],
    ])

    await update.message.reply_text(
        "📋 *Patch History*\n\n"
        "Select a filter to query patch audit records:",
        parse_mode="Markdown",
        reply_markup=filter_keyboard,
    )
    return _PH_FILTER


async def _patchhistory_filter(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle filter selection."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _PH_FILTER

    filter_type = parts[2]
    context.user_data.setdefault("patchflow_history", {})["filter"] = filter_type

    if filter_type == "all":
        # Show all recent records directly
        return await _show_patch_records(query, context, filter_type=None, filter_value=None)

    prompts = {
        "date": "Enter a date (YYYY-MM-DD) to filter by:",
        "patcher": "Enter the patcher's Telegram ID:",
        "call": "Enter the call ID to filter by:",
    }

    await query.edit_message_text(
        f"📋 *Patch History — Filter by {filter_type}*\n\n"
        f"{prompts.get(filter_type, 'Enter filter value:')}",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _PH_VALUE


async def _patchhistory_value(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle filter value input and display results."""
    value = update.message.text.strip()
    data = context.user_data.get("patchflow_history", {})
    filter_type = data.get("filter")

    if not value:
        await update.message.reply_text(
            "❌ Value cannot be empty. Please try again:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _PH_VALUE

    # Validate based on filter type
    if filter_type == "date":
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid date format. Use YYYY-MM-DD:",
                reply_markup=_CANCEL_KEYBOARD,
            )
            return _PH_VALUE

    elif filter_type == "patcher":
        try:
            int(value)
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid Telegram ID. Enter a number:",
                reply_markup=_CANCEL_KEYBOARD,
            )
            return _PH_VALUE

    return await _show_patch_records_msg(update, context, filter_type, value)


async def _show_patch_records(query, context, filter_type, filter_value) -> int:
    """Query and display patch audit records (from callback query)."""
    try:
        async with get_session() as session:
            stmt = select(PatchAuditRecord).order_by(
                PatchAuditRecord.joined_at.desc()
            )

            if filter_type == "date" and filter_value:
                date_obj = datetime.strptime(filter_value, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc
                )
                next_day = date_obj.replace(hour=23, minute=59, second=59)
                stmt = stmt.where(
                    PatchAuditRecord.joined_at >= date_obj,
                    PatchAuditRecord.joined_at <= next_day,
                )
            elif filter_type == "patcher" and filter_value:
                stmt = stmt.where(
                    PatchAuditRecord.patcher_telegram_id == int(filter_value)
                )
            elif filter_type == "call" and filter_value:
                stmt = stmt.where(
                    PatchAuditRecord.target_call_id == filter_value
                )

            stmt = stmt.limit(20)
            result = await session.execute(stmt)
            records = result.scalars().all()

        if not records:
            await query.edit_message_text(
                "📋 *Patch History*\n\nNo records found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_MAIN_KEYBOARD,
            )
            context.user_data.pop("patchflow_history", None)
            return ConversationHandler.END

        lines = []
        for r in records:
            left_info = f"Left: {r.left_at.strftime('%H:%M:%S') if r.left_at else 'Active'}"
            reason = f" ({r.leave_reason})" if r.leave_reason else ""
            lines.append(
                f"• `{r.session_id[:8]}…` | Patcher: {r.patcher_telegram_id} | "
                f"Call: `{r.target_call_id[:8]}…` | Mode: {r.mode}\n"
                f"  Joined: {r.joined_at.strftime('%Y-%m-%d %H:%M')} | "
                f"{left_info}{reason}"
            )

        text = "\n\n".join(lines)
        await query.edit_message_text(
            f"📋 *Patch History* ({len(records)} records)\n\n{text}",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in patchhistory: %s", exc)
        await query.edit_message_text(
            "❌ Error querying patch history.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )

    context.user_data.pop("patchflow_history", None)
    return ConversationHandler.END


async def _show_patch_records_msg(update, context, filter_type, filter_value) -> int:
    """Query and display patch audit records (from message)."""
    try:
        async with get_session() as session:
            stmt = select(PatchAuditRecord).order_by(
                PatchAuditRecord.joined_at.desc()
            )

            if filter_type == "date" and filter_value:
                date_obj = datetime.strptime(filter_value, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc
                )
                next_day = date_obj.replace(hour=23, minute=59, second=59)
                stmt = stmt.where(
                    PatchAuditRecord.joined_at >= date_obj,
                    PatchAuditRecord.joined_at <= next_day,
                )
            elif filter_type == "patcher" and filter_value:
                stmt = stmt.where(
                    PatchAuditRecord.patcher_telegram_id == int(filter_value)
                )
            elif filter_type == "call" and filter_value:
                stmt = stmt.where(
                    PatchAuditRecord.target_call_id == filter_value
                )

            stmt = stmt.limit(20)
            result = await session.execute(stmt)
            records = result.scalars().all()

        if not records:
            await update.message.reply_text(
                "📋 *Patch History*\n\nNo records found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_MAIN_KEYBOARD,
            )
            context.user_data.pop("patchflow_history", None)
            return ConversationHandler.END

        lines = []
        for r in records:
            left_info = f"Left: {r.left_at.strftime('%H:%M:%S') if r.left_at else 'Active'}"
            reason = f" ({r.leave_reason})" if r.leave_reason else ""
            lines.append(
                f"• `{r.session_id[:8]}…` | Patcher: {r.patcher_telegram_id} | "
                f"Call: `{r.target_call_id[:8]}…` | Mode: {r.mode}\n"
                f"  Joined: {r.joined_at.strftime('%Y-%m-%d %H:%M')} | "
                f"{left_info}{reason}"
            )

        text = "\n\n".join(lines)
        await update.message.reply_text(
            f"📋 *Patch History* ({len(records)} records)\n\n{text}",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in patchhistory: %s", exc)
        await update.message.reply_text(
            "❌ Error querying patch history.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )

    context.user_data.pop("patchflow_history", None)
    return ConversationHandler.END


# ===================================================================
# Shared fallback handlers
# ===================================================================

async def _patchflow_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Cancel button."""
    query = update.callback_query
    await query.answer()
    context.user_data.pop("patchflow_history", None)
    await query.edit_message_text(
        "❌ Cancelled.",
        reply_markup=_BACK_TO_MAIN_KEYBOARD,
    )
    return ConversationHandler.END


async def _patchflow_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout."""
    context.user_data.pop("patchflow_history", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Patch history flow timed out.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# Handler factories
# ===================================================================

def build_patch_command_handler() -> CommandHandler:
    """Build the /patch command handler.

    Returns a CommandHandler (not a ConversationHandler) since
    /patch is a single-step command.
    """
    return CommandHandler("patch", _patch_command)


def build_patchhistory_handler() -> ConversationHandler:
    """Build the /patchhistory ConversationHandler."""
    return ConversationHandler(
        entry_points=[
            CommandHandler("patchhistory", _patchhistory_entry),
        ],
        states={
            _PH_FILTER: [
                CallbackQueryHandler(
                    _patchhistory_filter, pattern=r"^patchflow:filter:"
                ),
            ],
            _PH_VALUE: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _patchhistory_value
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _patchflow_timeout),
                CallbackQueryHandler(_patchflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_patchflow_cancel, pattern=r"^patchflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
