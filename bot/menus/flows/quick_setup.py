"""Agent Quick Setup conversation flow.

Provides a 4-step sequential ConversationHandler that walks a new agent
through initial configuration in a single session:

1. **SET_PHONE** — set phone number (E.164)
2. **SET_CID** — set caller ID number (E.164)
3. **SET_CIDNAME** — set CID display name (≤ 50 chars)
4. **SET_ROUTE** — choose route (M / R / B)

On completion a summary of all configured settings is displayed.

Entry points:
- ``menu:quick_setup`` — non-admin agent pressing ⚡ Quick Setup
- ``setup:agent_quick`` — admin choosing Agent Quick Setup from the
  admin/agent choice screen

Follows the same patterns as *self_service_flows.py* for DB access,
error handling, timeout (300 s), and ``allow_reentry=True``.

Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7, 18.1, 18.2, 18.4
"""

from __future__ import annotations

import logging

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
from bot.models import Agent
from bot.utils.validators import validate_phone_number

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# State constants
# ---------------------------------------------------------------------------
SET_PHONE = 0
SET_CID = 1
SET_CIDNAME = 2
SET_ROUTE = 3

# ---------------------------------------------------------------------------
# Shared keyboard helpers
# ---------------------------------------------------------------------------

_SKIP_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("⏭️ Skip", callback_data="qsetup:skip"),
        InlineKeyboardButton("❌ Cancel", callback_data="qsetup:cancel"),
    ],
])

_ROUTE_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("🟢 M (Main)", callback_data="qsetup:route:M"),
        InlineKeyboardButton("🔴 R (Red)", callback_data="qsetup:route:R"),
        InlineKeyboardButton("⚫ B (Black)", callback_data="qsetup:route:B"),
        InlineKeyboardButton("Gold", callback_data="qsetup:route:G"),
    ],
    [
        InlineKeyboardButton("⏭️ Skip", callback_data="qsetup:skip"),
        InlineKeyboardButton("❌ Cancel", callback_data="qsetup:cancel"),
    ],
])

_BACK_TO_MAIN_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="nav:main_menu")],
])

_ROUTE_NAME_MAP = {"M": "Main", "R": "Red", "B": "Black", "G": "Gold"}


# ===================================================================
# Helper — fetch or create the Agent row
# ===================================================================

async def _get_agent(session, telegram_id: int) -> Agent | None:
    """Return the Agent for *telegram_id*, or ``None``."""
    result = await session.execute(
        select(Agent).where(Agent.telegram_id == telegram_id)
    )
    return result.scalar_one_or_none()


# ===================================================================
# Step 1 — SET_PHONE
# ===================================================================

async def _entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — prompt the agent for their phone number."""
    query = update.callback_query
    await query.answer()

    # Initialise quick-setup scratch space in user_data
    context.user_data["qsetup"] = {}

    await query.edit_message_text(
        "⚡ *Quick Setup — Step 1/4*\n\n"
        "📱 *Set Phone Number*\n\n"
        "Please enter your phone number in E.164 format:\n"
        "Example: `+1234567890`\n\n"
        "• Must include country code\n"
        "• Only numbers and + symbol allowed",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return SET_PHONE


async def _receive_phone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and save the phone number, then advance to SET_CID."""
    phone_number = update.message.text.strip()

    if not validate_phone_number(phone_number):
        await update.message.reply_text(
            "❌ Invalid phone number format.\n\n"
            "Please use E.164 format:\n"
            "Example: `+1234567890`",
            parse_mode="Markdown",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return SET_PHONE

    try:
        async with get_session() as session:
            agent = await _get_agent(session, update.effective_user.id)
            if agent:
                agent.phone_number = phone_number
                await session.commit()
                context.user_data.setdefault("qsetup", {})["phone"] = phone_number
            else:
                await update.message.reply_text(
                    "❌ Error: Agent not found in database.\n"
                    "Please use /start first.",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
                return ConversationHandler.END
    except SQLAlchemyError as exc:
        logger.error("Database error in quick_setup (phone): %s", exc)
        await update.message.reply_text(
            "❌ Error saving phone number. Please try again later.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
        return ConversationHandler.END

    await update.message.reply_text(
        "✅ Phone number saved!\n\n"
        "⚡ *Quick Setup — Step 2/4*\n\n"
        "📞 *Set Caller ID Number*\n\n"
        "Please enter your caller ID in E.164 format:\n"
        "Example: `+1234567890`\n\n"
        "This is the phone number shown to the person you call.",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return SET_CID


# ===================================================================
# Step 2 — SET_CID
# ===================================================================

async def _receive_cid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and save the caller ID, then advance to SET_CIDNAME."""
    caller_id = update.message.text.strip()

    if not validate_phone_number(caller_id):
        await update.message.reply_text(
            "❌ Invalid caller ID format.\n\n"
            "Must be a valid phone number in E.164 format:\n"
            "Example: `+1234567890`",
            parse_mode="Markdown",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return SET_CID

    try:
        async with get_session() as session:
            agent = await _get_agent(session, update.effective_user.id)
            if agent:
                agent.caller_id = caller_id
                await session.commit()
                context.user_data.setdefault("qsetup", {})["cid"] = caller_id
            else:
                await update.message.reply_text(
                    "❌ Error: Agent not found. Use /start first.",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
                return ConversationHandler.END
    except SQLAlchemyError as exc:
        logger.error("Database error in quick_setup (cid): %s", exc)
        await update.message.reply_text(
            "❌ Error saving caller ID. Please try again later.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
        return ConversationHandler.END

    await update.message.reply_text(
        "✅ Caller ID saved!\n\n"
        "⚡ *Quick Setup — Step 3/4*\n\n"
        "📝 *Set Caller ID Display Name*\n\n"
        "Please enter the display name for your caller ID.\n\n"
        "Examples:\n"
        "• `Chase Bank ATM`\n"
        "• `Acme Corp Support`\n"
        "• `John Smith`\n\n"
        "⚠️ Max 50 characters.",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return SET_CIDNAME


# ===================================================================
# Step 3 — SET_CIDNAME
# ===================================================================

async def _receive_cidname(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate length and save the CID display name, then advance to SET_ROUTE."""
    display_name = update.message.text.strip()

    if len(display_name) > 50:
        await update.message.reply_text(
            "❌ Display name too long (max 50 characters).\n\n"
            f"Your input was {len(display_name)} characters.\n"
            "Please enter a shorter name.",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return SET_CIDNAME

    try:
        async with get_session() as session:
            agent = await _get_agent(session, update.effective_user.id)
            if agent:
                agent.caller_id_name = display_name
                await session.commit()
                context.user_data.setdefault("qsetup", {})["cidname"] = display_name
            else:
                await update.message.reply_text(
                    "❌ Error: Agent not found. Use /start first.",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
                return ConversationHandler.END
    except SQLAlchemyError as exc:
        logger.error("Database error in quick_setup (cidname): %s", exc)
        await update.message.reply_text(
            "❌ Error saving display name. Please try again later.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
        return ConversationHandler.END

    await update.message.reply_text(
        "✅ CID display name saved!\n\n"
        "⚡ *Quick Setup — Step 4/4*\n\n"
        "🌐 *Set Route*\n\n"
        "Please select your route:",
        parse_mode="Markdown",
        reply_markup=_ROUTE_KEYBOARD,
    )
    return SET_ROUTE


# ===================================================================
# Step 4 — SET_ROUTE
# ===================================================================

async def _receive_route(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle route selection callback and show summary."""
    query = update.callback_query
    await query.answer()

    # Parse route code from callback_data  e.g. "qsetup:route:M"
    parts = query.data.split(":")
    if len(parts) < 3:
        await query.edit_message_text(
            "❌ Invalid selection. Please try again.",
            reply_markup=_ROUTE_KEYBOARD,
        )
        return SET_ROUTE

    route = parts[2]
    if route not in _ROUTE_NAME_MAP:
        await query.edit_message_text(
            "❌ Invalid route. Please select one of the options below.",
            reply_markup=_ROUTE_KEYBOARD,
        )
        return SET_ROUTE

    try:
        async with get_session() as session:
            agent = await _get_agent(session, update.effective_user.id)
            if agent:
                agent.route = route
                await session.commit()
                context.user_data.setdefault("qsetup", {})["route"] = route
            else:
                await query.edit_message_text(
                    "❌ Error: Agent not found. Use /start first.",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
                return ConversationHandler.END
    except SQLAlchemyError as exc:
        logger.error("Database error in quick_setup (route): %s", exc)
        await query.edit_message_text(
            "❌ Error saving route. Please try again later.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
        return ConversationHandler.END

    # Build summary from saved values
    return await _show_summary(query, context)


# ===================================================================
# Summary
# ===================================================================

async def _show_summary(query, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Display a summary of all configured settings."""
    qs = context.user_data.get("qsetup", {})

    phone = qs.get("phone", "⏭️ Skipped")
    cid = qs.get("cid", "⏭️ Skipped")
    cidname = qs.get("cidname", "⏭️ Skipped")
    route_code = qs.get("route", None)
    route_display = (
        f"{_ROUTE_NAME_MAP.get(route_code, route_code)} ({route_code})"
        if route_code
        else "⏭️ Skipped"
    )

    await query.edit_message_text(
        "✅ *Quick Setup Complete!*\n\n"
        "Here's a summary of your settings:\n\n"
        f"📱 Phone Number: `{phone}`\n"
        f"📞 Caller ID: `{cid}`\n"
        f"📝 CID Name: *{cidname}*\n"
        f"🌐 Route: *{route_display}*\n\n"
        "You're all set! Use the Main Menu to start making calls.",
        parse_mode="Markdown",
        reply_markup=_BACK_TO_MAIN_KEYBOARD,
    )

    # Clean up flow state
    context.user_data.pop("qsetup", None)
    return ConversationHandler.END


# ===================================================================
# Skip / Cancel handlers
# ===================================================================

async def _skip_phone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Skip phone step — advance to SET_CID."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "⏭️ Phone number skipped.\n\n"
        "⚡ *Quick Setup — Step 2/4*\n\n"
        "📞 *Set Caller ID Number*\n\n"
        "Please enter your caller ID in E.164 format:\n"
        "Example: `+1234567890`\n\n"
        "This is the phone number shown to the person you call.",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return SET_CID


async def _skip_cid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Skip CID step — advance to SET_CIDNAME."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "⏭️ Caller ID skipped.\n\n"
        "⚡ *Quick Setup — Step 3/4*\n\n"
        "📝 *Set Caller ID Display Name*\n\n"
        "Please enter the display name for your caller ID.\n\n"
        "Examples:\n"
        "• `Chase Bank ATM`\n"
        "• `Acme Corp Support`\n"
        "• `John Smith`\n\n"
        "⚠️ Max 50 characters.",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return SET_CIDNAME


async def _skip_cidname(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Skip CID name step — advance to SET_ROUTE."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "⏭️ CID display name skipped.\n\n"
        "⚡ *Quick Setup — Step 4/4*\n\n"
        "🌐 *Set Route*\n\n"
        "Please select your route:",
        parse_mode="Markdown",
        reply_markup=_ROUTE_KEYBOARD,
    )
    return SET_ROUTE


async def _skip_route(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Skip route step — show summary."""
    query = update.callback_query
    await query.answer()
    return await _show_summary(query, context)


async def _cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Cancel button — return to main menu without saving."""
    query = update.callback_query
    await query.answer()

    # Clean up flow state
    context.user_data.pop("qsetup", None)

    await query.edit_message_text(
        "❌ Quick Setup cancelled. No further changes were made.",
        reply_markup=_BACK_TO_MAIN_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# Timeout handler
# ===================================================================

async def _timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for quick setup flow."""
    context.user_data.pop("qsetup", None)
    context.user_data.pop("flow_state", None)

    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Quick Setup flow timed out due to inactivity.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# ConversationHandler factory
# ===================================================================

def build_quick_setup_handler() -> ConversationHandler:
    """Build the Agent Quick Setup ConversationHandler.

    A 4-step sequential flow:
    - SET_PHONE (0) → SET_CID (1) → SET_CIDNAME (2) → SET_ROUTE (3)

    Entry points:
    - ``menu:quick_setup`` — non-admin agent
    - ``setup:agent_quick`` — admin choosing agent setup

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_entry, pattern=r"^menu:quick_setup$"),
            CallbackQueryHandler(_entry, pattern=r"^setup:agent_quick$"),
        ],
        states={
            SET_PHONE: [
                CallbackQueryHandler(_skip_phone, pattern=r"^qsetup:skip$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, _receive_phone),
            ],
            SET_CID: [
                CallbackQueryHandler(_skip_cid, pattern=r"^qsetup:skip$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, _receive_cid),
            ],
            SET_CIDNAME: [
                CallbackQueryHandler(_skip_cidname, pattern=r"^qsetup:skip$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, _receive_cidname),
            ],
            SET_ROUTE: [
                CallbackQueryHandler(_skip_route, pattern=r"^qsetup:skip$"),
                CallbackQueryHandler(
                    _receive_route, pattern=r"^qsetup:route:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _timeout),
                CallbackQueryHandler(_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cancel, pattern=r"^qsetup:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
