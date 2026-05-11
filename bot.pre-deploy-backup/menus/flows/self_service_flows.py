"""Self-service conversation flows for agents.

Provides ConversationHandler factories for:
- Set Phone Number  (``build_set_phone_handler``)
- Set Caller ID     (``build_set_cid_handler``)
- Set CID Name      (``build_set_cidname_handler``)

Each flow follows the same pattern:
1. Entry: agent presses the corresponding Main_Menu button
2. Prompt: bot asks for the value with Skip / Cancel buttons
3. Validate: input is checked (E.164 for phone/CID, length for CID name)
4. Save: value is persisted to the Agent model via the database
5. Confirm: success message with "🔙 Back to Main Menu" button

Requirements: 15.1, 15.2, 15.3, 18.1, 18.2, 18.4, 18.5
"""

from __future__ import annotations

import logging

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
from bot.models import Agent
from bot.utils.validators import validate_phone_number

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# State constants (each handler is independent, so reusing 0 is fine)
# ---------------------------------------------------------------------------
SET_PHONE_WAITING = 0
SET_CID_WAITING = 0
SET_CIDNAME_WAITING = 0

# ---------------------------------------------------------------------------
# Shared keyboard helpers
# ---------------------------------------------------------------------------

_SKIP_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("⏭️ Skip", callback_data="flow:skip"),
        InlineKeyboardButton("❌ Cancel", callback_data="flow:cancel"),
    ],
])

_BACK_TO_MAIN_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="nav:main_menu")],
])


# ===================================================================
# 1. Set Phone Number
# ===================================================================

async def _set_phone_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — prompt the agent for their phone number."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "📱 *Set Phone Number*\n\n"
        "Please enter your phone number in E.164 format:\n"
        "Example: `+1234567890`\n\n"
        "• Must include country code\n"
        "• Only numbers and + symbol allowed",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return SET_PHONE_WAITING


async def _set_phone_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and save the phone number."""
    phone_number = update.message.text.strip()

    if not validate_phone_number(phone_number):
        await update.message.reply_text(
            "❌ Invalid phone number format.\n\n"
            "Please use E.164 format:\n"
            "Example: `+1234567890`",
            parse_mode="Markdown",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return SET_PHONE_WAITING

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == update.effective_user.id)
            )
            agent = result.scalar_one_or_none()

            if agent:
                agent.phone_number = phone_number
                await session.commit()
                await update.message.reply_text(
                    "✅ Phone number updated successfully!\n\n"
                    f"📱 New number: `{phone_number}`",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
            else:
                await update.message.reply_text(
                    "❌ Error: Agent not found in database.\n"
                    "Please use /start first.",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
    except SQLAlchemyError as exc:
        logger.error("Database error in set_phone flow: %s", exc)
        await update.message.reply_text(
            "❌ Error updating phone number. Please try again later.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )

    return ConversationHandler.END


async def _set_phone_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for set phone flow."""
    # Clear any flow state
    context.user_data.pop("flow_state", None)

    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Set Phone flow timed out due to inactivity.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# 2. Set Caller ID
# ===================================================================

async def _set_cid_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — prompt the agent for their caller ID number."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "📞 *Set Caller ID Number*\n\n"
        "Please enter your caller ID in E.164 format:\n"
        "Example: `+1234567890`\n\n"
        "This is the phone number shown to the person you call.",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return SET_CID_WAITING


async def _set_cid_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and save the caller ID."""
    caller_id = update.message.text.strip()

    if not validate_phone_number(caller_id):
        await update.message.reply_text(
            "❌ Invalid caller ID format.\n\n"
            "Must be a valid phone number in E.164 format:\n"
            "Example: `+1234567890`",
            parse_mode="Markdown",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return SET_CID_WAITING

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == update.effective_user.id)
            )
            agent = result.scalar_one_or_none()

            if agent:
                agent.caller_id = caller_id
                await session.commit()
                await update.message.reply_text(
                    f"✅ Caller ID number updated!\n\n"
                    f"📞 New CID: `{caller_id}`\n"
                    f"📝 Display Name: {agent.caller_id_name or 'Not set'}",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
            else:
                await update.message.reply_text(
                    "❌ Error: Agent not found. Use /start first.",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
    except SQLAlchemyError as exc:
        logger.error("Database error in set_cid flow: %s", exc)
        await update.message.reply_text(
            "❌ Error updating caller ID. Please try again later.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )

    return ConversationHandler.END


async def _set_cid_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for set CID flow."""
    context.user_data.pop("flow_state", None)

    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Set Caller ID flow timed out due to inactivity.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# 3. Set CID Name
# ===================================================================

async def _set_cidname_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — prompt the agent for their CID display name."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "📝 *Set Caller ID Display Name*\n\n"
        "Please enter the display name for your caller ID.\n\n"
        "Examples:\n"
        "• `Chase Bank ATM`\n"
        "• `Acme Corp Support`\n"
        "• `John Smith`\n\n"
        "⚠️ Max 50 characters.\n"
        "Note: Whether the recipient sees this name depends on the carrier.",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return SET_CIDNAME_WAITING


async def _set_cidname_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate length and save the CID display name."""
    display_name = update.message.text.strip()

    if len(display_name) > 50:
        await update.message.reply_text(
            "❌ Display name too long (max 50 characters).\n\n"
            f"Your input was {len(display_name)} characters.\n"
            "Please enter a shorter name.",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return SET_CIDNAME_WAITING

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == update.effective_user.id)
            )
            agent = result.scalar_one_or_none()

            if agent:
                agent.caller_id_name = display_name
                await session.commit()
                await update.message.reply_text(
                    f"✅ Caller ID display name updated!\n\n"
                    f"📝 Name: *{display_name}*\n"
                    f"📞 Number: `{agent.caller_id or 'Not set'}`\n\n"
                    f"Outbound calls will show:\n"
                    f'`"{display_name}" <{agent.caller_id or "number"}>`',
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
            else:
                await update.message.reply_text(
                    "❌ Error: Agent not found. Use /start first.",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
    except SQLAlchemyError as exc:
        logger.error("Database error in set_cidname flow: %s", exc)
        await update.message.reply_text(
            "❌ Error updating display name. Please try again later.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )

    return ConversationHandler.END


async def _set_cidname_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for set CID name flow."""
    context.user_data.pop("flow_state", None)

    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Set CID Name flow timed out due to inactivity.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# Shared fallback handlers
# ===================================================================

async def _flow_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Skip button — return to main menu without saving."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "⏭️ Skipped. No changes were made.",
        reply_markup=_BACK_TO_MAIN_KEYBOARD,
    )
    return ConversationHandler.END


async def _flow_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Cancel button — return to main menu without saving."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "❌ Cancelled. No changes were made.",
        reply_markup=_BACK_TO_MAIN_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# ConversationHandler factories
# ===================================================================

def build_set_phone_handler() -> ConversationHandler:
    """Build the Set Phone Number ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_set_phone_entry, pattern=r"^menu:set_phone$"),
        ],
        states={
            SET_PHONE_WAITING: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _set_phone_receive),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _set_phone_timeout),
                CallbackQueryHandler(_set_phone_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_flow_skip, pattern=r"^flow:skip$"),
            CallbackQueryHandler(_flow_cancel, pattern=r"^flow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_set_cid_handler() -> ConversationHandler:
    """Build the Set Caller ID ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_set_cid_entry, pattern=r"^menu:set_cid$"),
        ],
        states={
            SET_CID_WAITING: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _set_cid_receive),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _set_cid_timeout),
                CallbackQueryHandler(_set_cid_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_flow_skip, pattern=r"^flow:skip$"),
            CallbackQueryHandler(_flow_cancel, pattern=r"^flow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_set_cidname_handler() -> ConversationHandler:
    """Build the Set CID Name ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_set_cidname_entry, pattern=r"^menu:set_cidname$"),
        ],
        states={
            SET_CIDNAME_WAITING: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _set_cidname_receive),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _set_cidname_timeout),
                CallbackQueryHandler(_set_cidname_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_flow_skip, pattern=r"^flow:skip$"),
            CallbackQueryHandler(_flow_cancel, pattern=r"^flow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
