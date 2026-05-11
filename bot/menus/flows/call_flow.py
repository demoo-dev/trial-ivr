"""Direct Call conversation flow.

Provides a ``ConversationHandler`` factory for the Direct Call flow:
1. Entry: agent presses "📞 Direct Call" from the Call_Mode_Selector
2. Prompt: bot asks for the target phone number
3. Validate: input is checked with ``validate_phone_number()``
4. Initiate: call is placed via ``call_manager.initiate_call()``
5. Result: success → stores call_id, sends status; failure → error + back

The Live_Control_Panel is sent automatically by the call_manager /
callbacks system once the call connects — this flow does not send it.

Requirements: 7.1, 7.2, 7.3, 7.6, 18.1
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError, TimedOut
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


async def _safe_edit_text(message, *args, **kwargs) -> bool:
    """Best-effort Telegram UI update; call setup should not fail on edit timeouts."""
    try:
        await message.edit_text(*args, **kwargs)
        return True
    except TimedOut as exc:
        logger.warning("Timed out editing Telegram status message: %s", exc)
    except TelegramError as exc:
        logger.warning("Telegram status message edit failed: %s", exc)
    return False

# ---------------------------------------------------------------------------
# State constants
# ---------------------------------------------------------------------------
WAITING_NUMBER = 0

# ---------------------------------------------------------------------------
# Keyboard helpers
# ---------------------------------------------------------------------------

_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("❌ Cancel", callback_data="menu:make_call")],
])

_BACK_TO_CALL_MODE_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Call Mode", callback_data="menu:make_call")],
])

_BACK_TO_MAIN_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="nav:main_menu")],
])


# ===================================================================
# Entry point
# ===================================================================

async def _call_flow_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — prompt the agent for the target phone number."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "📞 *Direct Call*\n\n"
        "Please enter the phone number to call in E.164 format:\n"
        "Example: `+1234567890`\n\n"
        "• Must include country code\n"
        "• No spaces or special characters",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return WAITING_NUMBER


# ===================================================================
# Receive and process the phone number
# ===================================================================

async def _call_flow_receive_number(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Validate the phone number and initiate the call."""
    target_number = update.message.text.strip()

    # --- Validate phone number ---
    if not validate_phone_number(target_number):
        await update.message.reply_text(
            "❌ Invalid phone number format.\n\n"
            "Please use E.164 format:\n"
            "Example: `+1234567890`",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return WAITING_NUMBER

    # --- Look up agent in database ---
    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(
                    Agent.telegram_id == update.effective_user.id
                )
            )
            agent = result.scalar_one_or_none()

            if not agent:
                await update.message.reply_text(
                    "❌ Error: Agent not found in database.\n"
                    "Please use /start first.",
                    reply_markup=_BACK_TO_CALL_MODE_KEYBOARD,
                )
                return ConversationHandler.END

            if not agent.is_authorized:
                await update.message.reply_text(
                    "❌ Error: You are not authorized to make calls.",
                    reply_markup=_BACK_TO_CALL_MODE_KEYBOARD,
                )
                return ConversationHandler.END

            if not agent.phone_number:
                await update.message.reply_text(
                    "❌ Error: Please set your phone number first.\n\n"
                    "Use Main Menu > 📱 Set Phone",
                    reply_markup=_BACK_TO_CALL_MODE_KEYBOARD,
                )
                return ConversationHandler.END

            if not agent.route:
                await update.message.reply_text(
                    "❌ Error: Please select a route first.\n\n"
                    "Use Main Menu > 🌐 Set Route",
                    reply_markup=_BACK_TO_CALL_MODE_KEYBOARD,
                )
                return ConversationHandler.END

            # Snapshot values before leaving the session block
            agent_phone = agent.phone_number
            agent_route = agent.route
            caller_id = agent.caller_id or agent.phone_number
            caller_id_name = agent.caller_id_name or caller_id

    except SQLAlchemyError as exc:
        logger.error("Database error in call flow: %s", exc)
        await update.message.reply_text(
            "❌ Database error. Please try again later.",
            reply_markup=_BACK_TO_CALL_MODE_KEYBOARD,
        )
        return ConversationHandler.END

    # --- Get call manager ---
    call_manager = context.bot_data.get("call_manager")
    if not call_manager:
        await update.message.reply_text(
            "❌ Error: Call system is not available. Please try again later.",
            reply_markup=_BACK_TO_CALL_MODE_KEYBOARD,
        )
        return ConversationHandler.END

    # --- Determine trunk based on route ---
    trunk_map = {
        "M": "main-trunk",
        "R": "max-trunk",
        "B": "max-trunk",
        "G": "gold-trunk",
    }
    trunk = trunk_map.get(agent_route, "main-trunk")

    # --- Send initial status ---
    status_message = await update.message.reply_text(
        "📞 *Initiating Call*\n\n"
        f"• *Agent:* `{agent_phone}`\n"
        f"• *Target:* `{target_number}`\n"
        f"• *Route:* {agent_route} Route\n"
        f"• *Status:* Calling your number...\n\n"
        "_Please answer your phone when it rings._",
        parse_mode="Markdown",
    )

    # --- Initiate the call ---
    try:
        response = await call_manager.initiate_call(
            agent_number=agent_phone,
            target_number=target_number,
            trunk=trunk,
            caller_id=caller_id,
            caller_id_name=caller_id_name,
            agent_telegram_id=update.effective_user.id,
        )
    except Exception as exc:
        logger.error("Error initiating call in call flow: %s", exc)
        await _safe_edit_text(
            status_message,
            "❌ *Call Failed*\n\n"
            "An unexpected error occurred. Please try again later.",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_CALL_MODE_KEYBOARD,
        )
        return ConversationHandler.END

    if not response["success"]:
        await _safe_edit_text(
            status_message,
            "❌ *Call Failed*\n\n"
            f"Error: {response.get('message', 'Unknown error')}\n\n"
            "Please try again later.",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_CALL_MODE_KEYBOARD,
        )
        return ConversationHandler.END

    # --- Success: store call_id and show status ---
    context.user_data["current_call_id"] = response["call_id"]

    await _safe_edit_text(
        status_message,
        "📞 *Call Status*\n\n"
        f"• *Agent:* `{agent_phone}`\n"
        f"• *Target:* `{target_number}`\n"
        f"• *Route:* {agent_route} Route\n"
        f"• *Status:* Connecting...\n\n"
        "_Step 1: Calling your number_\n"
        "_Step 2: When you answer, we'll connect to the target_\n\n"
        "Please answer your phone when it rings.",
        parse_mode="Markdown",
    )

    return ConversationHandler.END


# ===================================================================
# Cancel handler
# ===================================================================

async def _call_flow_cancel(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Handle the Cancel button — return to call mode menu."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "❌ Call cancelled.",
        reply_markup=_BACK_TO_CALL_MODE_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# Timeout handler
# ===================================================================

async def _call_flow_timeout(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Handle conversation timeout for the call flow."""
    context.user_data.pop("flow_state", None)

    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Direct Call flow timed out due to inactivity.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# ConversationHandler factory
# ===================================================================

def build_call_flow_handler() -> ConversationHandler:
    """Build the Direct Call ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^call:direct$")``

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_call_flow_entry, pattern=r"^call:direct$"),
        ],
        states={
            WAITING_NUMBER: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    _call_flow_receive_number,
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _call_flow_timeout),
                CallbackQueryHandler(_call_flow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(
                _call_flow_cancel, pattern=r"^menu:make_call$"
            ),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
