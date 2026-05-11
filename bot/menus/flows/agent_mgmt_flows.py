"""Agent management conversation flows (Super_Admin only).

Provides ConversationHandler factories for:
- View Agent Profile  (``build_view_agent_handler``)
- Edit Agent          (``build_edit_agent_handler``)
- Reset Agent         (``build_reset_agent_handler``)
- Delete Agent        (``build_delete_agent_handler``)
- Export Calls        (``build_export_calls_handler``)

Each flow follows the same patterns established in *self_service_flows.py*
and *campaign_flows.py*:
1. Entry: Super_Admin presses the corresponding Agent Management button
2. Access check: verify Super_Admin status
3. Prompt: bot asks for telegram_id (text input) and further parameters
4. Execute via same logic as the existing agent_admin.py commands
5. Confirm: success message with "🔙 Back" button

Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 18.1
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os

from sqlalchemy import select, delete as sa_delete, func as sa_func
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
from bot.models import Agent, CallDetailRecord, CallerIDHistory, Recording

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Shared keyboard helpers
# ---------------------------------------------------------------------------

_BACK_TO_AGENT_MGMT_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton(
        "🔙 Back to Agent Management", callback_data="admin:agent_mgmt",
    )],
])

_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("❌ Cancel", callback_data="amflow:cancel")],
])


# ---------------------------------------------------------------------------
# Helper: super-admin check
# ---------------------------------------------------------------------------

def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    return user_id == super_admin_id


def _format_duration(seconds: int) -> str:
    """Format *seconds* as a human-readable duration string."""
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    return f"{minutes}m {secs}s"


# ===================================================================
# 1. View Agent Profile flow
# ===================================================================

_VA_WAITING_ID = 0


async def _view_agent_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for telegram_id."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            "🔒 This feature is restricted to administrators.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        return ConversationHandler.END

    await query.edit_message_text(
        "👤 *View Agent Profile*\n\n"
        "Please enter the Agent's Telegram ID:",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _VA_WAITING_ID


async def _view_agent_receive_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate telegram_id and display the full agent profile."""
    text = update.message.text.strip()

    try:
        target_id = int(text)
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number.\n"
            "Please enter a valid Telegram ID:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _VA_WAITING_ID

    try:
        async with get_session() as session:
            # Fetch agent
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == target_id)
            )
            agent = result.scalar_one_or_none()

            if agent is None:
                await update.message.reply_text(
                    f"❌ No agent found with Telegram ID `{target_id}`.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
                )
                return ConversationHandler.END

            # Total calls
            result = await session.execute(
                select(sa_func.count())
                .select_from(CallDetailRecord)
                .where(CallDetailRecord.agent_telegram_id == target_id)
            )
            total_calls = result.scalar() or 0

            # Total duration
            result = await session.execute(
                select(sa_func.coalesce(
                    sa_func.sum(CallDetailRecord.duration_seconds), 0
                ))
                .select_from(CallDetailRecord)
                .where(CallDetailRecord.agent_telegram_id == target_id)
            )
            total_duration = result.scalar() or 0

            # Recording count
            result = await session.execute(
                select(sa_func.count())
                .select_from(Recording)
                .where(Recording.agent_telegram_id == target_id)
            )
            recording_count = result.scalar() or 0

        last_active = (
            agent.last_active_at.strftime("%Y-%m-%d %H:%M UTC")
            if agent.last_active_at
            else "Never"
        )

        await update.message.reply_text(
            f"👤 *Agent Profile*\n"
            f"─────────────────────\n"
            f"*Telegram ID:* `{agent.telegram_id}`\n"
            f"*Username:* {agent.username or 'N/A'}\n"
            f"*Phone:* 📱 {agent.phone_number or 'Not set'}\n"
            f"*Caller ID:* 📞 {agent.caller_id or 'Not set'}\n"
            f"*CID Name:* 📝 {agent.caller_id_name or 'Not set'}\n"
            f"*Route:* 🌐 {agent.route or 'Not set'}\n"
            f"*Authorized:* {'✅ Yes' if agent.is_authorized else '❌ No'}\n"
            f"─────────────────────\n"
            f"*Total Calls:* {total_calls}\n"
            f"*Total Duration:* {_format_duration(total_duration)}\n"
            f"*Recordings:* {recording_count}\n"
            f"*Last Active:* {last_active}",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in view_agent flow: %s", exc)
        await update.message.reply_text(
            "❌ Error retrieving agent profile. Please try again later.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    return ConversationHandler.END


async def _view_agent_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for view agent flow."""
    context.user_data.pop("flow_state", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ View Agent flow timed out due to inactivity.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# 2. Edit Agent flow
# ===================================================================

_EA_WAITING_ID = 0
_EA_SELECT_FIELD = 1
_EA_WAITING_VALUE = 2
_EA_CONFIRM_CREATE = 3

# Editable fields and their column names (mirrors agent_admin.py)
_EDITABLE_FIELDS = {
    "phone_number": "phone_number",
    "caller_id": "caller_id",
    "caller_id_name": "caller_id_name",
    "route": "route",
    "is_authorized": "is_authorized",
}

_VALID_ROUTES = {"M", "R", "B", "G"}

_FIELD_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("📱 Phone", callback_data="amflow:field:phone_number"),
        InlineKeyboardButton("📞 Caller ID", callback_data="amflow:field:caller_id"),
    ],
    [
        InlineKeyboardButton("📝 CID Name", callback_data="amflow:field:caller_id_name"),
        InlineKeyboardButton("🌐 Route", callback_data="amflow:field:route"),
    ],
    [
        InlineKeyboardButton("🔑 Authorization", callback_data="amflow:field:is_authorized"),
    ],
    [InlineKeyboardButton("❌ Cancel", callback_data="amflow:cancel")],
])

_CREATE_AGENT_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton(
            "Create & Authorize",
            callback_data="amflow:create_authorized_agent",
        ),
        InlineKeyboardButton("Cancel", callback_data="amflow:cancel"),
    ],
])


async def _edit_agent_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for telegram_id."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            "🔒 This feature is restricted to administrators.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data.pop("amflow_edit", None)

    await query.edit_message_text(
        "✏️ *Edit Agent*\n\n"
        "Please enter the Agent's Telegram ID:",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _EA_WAITING_ID


async def _edit_agent_receive_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate telegram_id and show field selection buttons."""
    text = update.message.text.strip()

    try:
        target_id = int(text)
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number.\n"
            "Please enter a valid Telegram ID:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _EA_WAITING_ID

    # Verify agent exists
    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == target_id)
            )
            agent = result.scalar_one_or_none()

            if agent is None:
                context.user_data["amflow_edit"] = {"target_id": target_id}
                await update.message.reply_text(
                    f"No agent found with Telegram ID `{target_id}`.\n\n"
                    "Create this user as a regular authorized agent?",
                    parse_mode="Markdown",
                    reply_markup=_CREATE_AGENT_KEYBOARD,
                )
                return _EA_CONFIRM_CREATE

    except SQLAlchemyError as exc:
        logger.error("Database error in edit_agent flow (lookup): %s", exc)
        await update.message.reply_text(
            "❌ Error looking up agent. Please try again later.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["amflow_edit"] = {"target_id": target_id}

    await update.message.reply_text(
        f"✏️ *Edit Agent `{target_id}`*\n\n"
        "Select the field to edit:",
        parse_mode="Markdown",
        reply_markup=_FIELD_KEYBOARD,
    )
    return _EA_SELECT_FIELD


async def _edit_agent_create_authorized(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Create a missing regular agent from the Edit Agent flow."""
    query = update.callback_query
    await query.answer()

    target_id = context.user_data.get("amflow_edit", {}).get("target_id")
    if not target_id:
        await query.edit_message_text(
            "Session error. Please start over.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        context.user_data.pop("amflow_edit", None)
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == target_id)
            )
            agent = result.scalar_one_or_none()

            created = False
            if agent is None:
                agent = Agent(
                    telegram_id=target_id,
                    is_authorized=True,
                )
                session.add(agent)
                created = True
            else:
                agent.is_authorized = True

            await session.commit()

        status = "created and authorized" if created else "authorized"
        await query.edit_message_text(
            f"Agent `{target_id}` {status}.\n\n"
            "Access: regular agent\n\n"
            "They can now use /start, then set phone, route, and caller ID.",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error creating agent from edit flow: %s", exc)
        await query.edit_message_text(
            "Error creating agent. Please try again later.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    context.user_data.pop("amflow_edit", None)
    return ConversationHandler.END


async def _edit_agent_select_field(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle field selection callback and prompt for new value."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _EA_SELECT_FIELD

    field = parts[2]
    if field not in _EDITABLE_FIELDS:
        return _EA_SELECT_FIELD

    context.user_data.setdefault("amflow_edit", {})["field"] = field

    field_labels = {
        "phone_number": "Phone Number (E.164 format, e.g. `+1234567890`)",
        "caller_id": "Caller ID (E.164 format, e.g. `+1234567890`)",
        "caller_id_name": "CID Display Name (max 50 characters)",
        "route": "Route (`M`, `R`, or `B`)",
        "is_authorized": "Authorization (`true` or `false`)",
    }

    target_id = context.user_data.get("amflow_edit", {}).get("target_id", "?")

    await query.edit_message_text(
        f"✏️ *Edit Agent `{target_id}`*\n\n"
        f"Field: *{field}*\n\n"
        f"Please enter the new value:\n"
        f"{field_labels.get(field, '')}",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _EA_WAITING_VALUE


async def _edit_agent_receive_value(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and save the new field value."""
    data = context.user_data.get("amflow_edit", {})
    target_id = data.get("target_id")
    field = data.get("field")

    if not target_id or not field:
        await update.message.reply_text(
            "❌ Session error. Please start over.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        context.user_data.pop("amflow_edit", None)
        return ConversationHandler.END

    value = update.message.text.strip()

    # Field-specific validation (mirrors agent_admin.py editagent_command)
    if field == "route" and value.upper() not in _VALID_ROUTES:
        await update.message.reply_text(
            "❌ Invalid route. Must be one of: M, R, B",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _EA_WAITING_VALUE

    if field == "is_authorized":
        if value.lower() in ("true", "1", "yes"):
            value = True
        elif value.lower() in ("false", "0", "no"):
            value = False
        else:
            await update.message.reply_text(
                "❌ Invalid value for authorization. Use `true` or `false`.",
                parse_mode="Markdown",
                reply_markup=_CANCEL_KEYBOARD,
            )
            return _EA_WAITING_VALUE

    if field == "route":
        value = value.upper()

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == target_id)
            )
            agent = result.scalar_one_or_none()

            if agent is None:
                await update.message.reply_text(
                    f"❌ No agent found with Telegram ID `{target_id}`.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
                )
                context.user_data.pop("amflow_edit", None)
                return ConversationHandler.END

            column_name = _EDITABLE_FIELDS[field]
            setattr(agent, column_name, value)
            await session.commit()

        await update.message.reply_text(
            f"✅ Agent `{target_id}` updated.\n"
            f"*{field}* → `{value}`",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in edit_agent flow: %s", exc)
        await update.message.reply_text(
            "❌ Error updating agent. Please try again later.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    context.user_data.pop("amflow_edit", None)
    return ConversationHandler.END


async def _edit_agent_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for edit agent flow."""
    context.user_data.pop("amflow_edit", None)
    context.user_data.pop("flow_state", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Edit Agent flow timed out due to inactivity.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# 3. Reset Agent flow
# ===================================================================

_RA_WAITING_ID = 0
_RA_CONFIRM = 1

_RESET_CONFIRM_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("✅ Confirm Reset", callback_data="amflow:reset_confirm"),
        InlineKeyboardButton("❌ Cancel", callback_data="amflow:cancel"),
    ],
])


async def _reset_agent_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for telegram_id."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            "🔒 This feature is restricted to administrators.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data.pop("amflow_reset_target", None)

    await query.edit_message_text(
        "🔄 *Reset Agent*\n\n"
        "Please enter the Agent's Telegram ID:\n"
        "This will clear the agent's phone number, caller ID, and route.",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _RA_WAITING_ID


async def _reset_agent_receive_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate telegram_id and show confirmation."""
    text = update.message.text.strip()

    try:
        target_id = int(text)
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number.\n"
            "Please enter a valid Telegram ID:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _RA_WAITING_ID

    # Verify agent exists
    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == target_id)
            )
            agent = result.scalar_one_or_none()

            if agent is None:
                await update.message.reply_text(
                    f"❌ No agent found with Telegram ID `{target_id}`.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
                )
                return ConversationHandler.END

    except SQLAlchemyError as exc:
        logger.error("Database error in reset_agent flow (lookup): %s", exc)
        await update.message.reply_text(
            "❌ Error looking up agent. Please try again later.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["amflow_reset_target"] = target_id

    await update.message.reply_text(
        f"⚠️ *Confirm Agent Reset*\n\n"
        f"Agent: `{target_id}` ({agent.username or 'N/A'})\n\n"
        f"This will clear:\n"
        f"• Phone number\n"
        f"• Caller ID\n"
        f"• Route\n\n"
        f"Are you sure?",
        parse_mode="Markdown",
        reply_markup=_RESET_CONFIRM_KEYBOARD,
    )
    return _RA_CONFIRM


async def _reset_agent_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Execute the agent reset after confirmation."""
    query = update.callback_query
    await query.answer()

    target_id = context.user_data.pop("amflow_reset_target", None)
    if target_id is None:
        await query.edit_message_text(
            "❌ Session error. Please start over.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == target_id)
            )
            agent = result.scalar_one_or_none()

            if agent is None:
                await query.edit_message_text(
                    f"❌ No agent found with Telegram ID `{target_id}`.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
                )
                return ConversationHandler.END

            agent.phone_number = None
            agent.caller_id = None
            agent.route = None
            await session.commit()

        await query.edit_message_text(
            f"✅ Agent `{target_id}` has been reset.\n"
            "Phone number, caller ID, and route cleared to defaults.",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in reset_agent flow: %s", exc)
        await query.edit_message_text(
            "❌ Error resetting agent. Please try again later.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    return ConversationHandler.END


async def _reset_agent_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for reset agent flow."""
    context.user_data.pop("amflow_reset_target", None)
    context.user_data.pop("flow_state", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Reset Agent flow timed out due to inactivity.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# 4. Delete Agent flow
# ===================================================================

_DA_WAITING_ID = 0
_DA_CONFIRM = 1


async def _delete_agent_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for telegram_id."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            "🔒 This feature is restricted to administrators.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data.pop("amflow_delete", None)

    await query.edit_message_text(
        "🗑️ *Delete Agent*\n\n"
        "Please enter the Agent's Telegram ID:\n"
        "⚠️ This permanently deletes the agent and all associated data.",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _DA_WAITING_ID


async def _delete_agent_receive_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate telegram_id, count associated data, and show confirmation."""
    text = update.message.text.strip()

    try:
        target_id = int(text)
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number.\n"
            "Please enter a valid Telegram ID:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _DA_WAITING_ID

    try:
        async with get_session() as session:
            # Verify agent exists
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == target_id)
            )
            agent = result.scalar_one_or_none()

            if agent is None:
                await update.message.reply_text(
                    f"❌ No agent found with Telegram ID `{target_id}`.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
                )
                return ConversationHandler.END

            # Count associated data for the confirmation message
            result = await session.execute(
                select(sa_func.count())
                .select_from(CallDetailRecord)
                .where(CallDetailRecord.agent_telegram_id == target_id)
            )
            cdr_count = result.scalar() or 0

            result = await session.execute(
                select(sa_func.count())
                .select_from(Recording)
                .where(Recording.agent_telegram_id == target_id)
            )
            rec_count = result.scalar() or 0

    except SQLAlchemyError as exc:
        logger.error("Database error in delete_agent flow (lookup): %s", exc)
        await update.message.reply_text(
            "❌ Error checking agent data. Please try again later.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["amflow_delete"] = {
        "target_id": target_id,
        "username": agent.username or "N/A",
    }

    delete_confirm_keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "✅ Confirm Delete", callback_data="amflow:delete_confirm",
            ),
            InlineKeyboardButton("❌ Cancel", callback_data="amflow:cancel"),
        ],
    ])

    await update.message.reply_text(
        f"⚠️ *Confirm Agent Deletion*\n\n"
        f"Agent: `{target_id}` ({agent.username or 'N/A'})\n\n"
        f"This will permanently delete:\n"
        f"• Agent profile\n"
        f"• *{cdr_count}* call detail record(s)\n"
        f"• *{rec_count}* recording(s) (files + DB)\n"
        f"• All caller ID history\n\n"
        f"Are you sure?",
        parse_mode="Markdown",
        reply_markup=delete_confirm_keyboard,
    )
    return _DA_CONFIRM


async def _delete_agent_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Execute the agent deletion after confirmation."""
    query = update.callback_query
    await query.answer()

    data = context.user_data.pop("amflow_delete", None)
    if not data:
        await query.edit_message_text(
            "❌ Session error. Please start over.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        return ConversationHandler.END

    target_id = data["target_id"]
    agent_name = data["username"]

    await query.edit_message_text("🗑️ Deleting agent and associated data… please wait.")

    try:
        async with get_session() as session:
            # 1. Collect recording file paths for physical deletion
            result = await session.execute(
                select(Recording.recording_id, Recording.file_path).where(
                    Recording.agent_telegram_id == target_id
                )
            )
            recording_rows = result.all()

            # 2. Delete recordings from DB
            await session.execute(
                sa_delete(Recording).where(
                    Recording.agent_telegram_id == target_id
                )
            )

            # 3. Delete CDRs
            await session.execute(
                sa_delete(CallDetailRecord).where(
                    CallDetailRecord.agent_telegram_id == target_id
                )
            )

            # 4. Get agent.id for CallerIDHistory FK
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == target_id)
            )
            agent = result.scalar_one_or_none()

            if agent is not None:
                # 5. Delete caller ID history
                await session.execute(
                    sa_delete(CallerIDHistory).where(
                        CallerIDHistory.agent_id == agent.id
                    )
                )

                # 6. Delete agent record
                await session.delete(agent)

            await session.commit()

        # 7. Delete recording files from disk (best-effort, outside DB tx)
        deleted_files = 0
        for _rec_id, file_path in recording_rows:
            if file_path and os.path.isfile(file_path):
                try:
                    await asyncio.get_running_loop().run_in_executor(
                        None, os.remove, file_path
                    )
                    deleted_files += 1
                except OSError as exc:
                    logger.error(
                        "Failed to delete recording file %s: %s",
                        file_path,
                        exc,
                    )

        await query.edit_message_text(
            f"✅ Agent `{target_id}` ({agent_name}) deleted.\n\n"
            f"Removed:\n"
            f"• Agent profile\n"
            f"• {len(recording_rows)} recording record(s) "
            f"({deleted_files} file(s) from disk)\n"
            f"• All associated CDRs and caller ID history",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in delete_agent flow: %s", exc)
        await query.edit_message_text(
            "❌ Error deleting agent. Please try again later.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
    except Exception as exc:
        logger.error("Unexpected error in delete_agent flow: %s", exc)
        await query.edit_message_text(
            "❌ An unexpected error occurred during deletion.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    return ConversationHandler.END


async def _delete_agent_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for delete agent flow."""
    context.user_data.pop("amflow_delete", None)
    context.user_data.pop("flow_state", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Delete Agent flow timed out due to inactivity.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# 5. Export Calls flow
# ===================================================================

_EC_WAITING_ID = 0


async def _export_calls_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for telegram_id."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            "🔒 This feature is restricted to administrators.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
        return ConversationHandler.END

    await query.edit_message_text(
        "📤 *Export Calls*\n\n"
        "Please enter the Agent's Telegram ID:\n"
        "The agent's call detail records will be exported as a CSV file.",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _EC_WAITING_ID


async def _export_calls_receive_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate telegram_id and export CDRs as CSV."""
    text = update.message.text.strip()

    try:
        target_id = int(text)
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number.\n"
            "Please enter a valid Telegram ID:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _EC_WAITING_ID

    try:
        async with get_session() as session:
            # Verify agent exists
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == target_id)
            )
            agent = result.scalar_one_or_none()

            if agent is None:
                await update.message.reply_text(
                    f"❌ No agent found with Telegram ID `{target_id}`.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
                )
                return ConversationHandler.END

            # Fetch all CDRs for this agent
            result = await session.execute(
                select(CallDetailRecord)
                .where(CallDetailRecord.agent_telegram_id == target_id)
                .order_by(CallDetailRecord.call_start.desc())
            )
            cdrs = result.scalars().all()

        if not cdrs:
            await update.message.reply_text(
                f"📋 No call records found for agent `{target_id}`.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
            )
            return ConversationHandler.END

        # Build CSV in memory
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "call_id",
            "agent_telegram_id",
            "target_number",
            "trunk_used",
            "caller_id_used",
            "call_start",
            "call_end",
            "duration_seconds",
            "disposition",
        ])

        for cdr in cdrs:
            writer.writerow([
                cdr.call_id,
                cdr.agent_telegram_id,
                cdr.target_number or "",
                cdr.trunk_used or "",
                cdr.caller_id_used or "",
                cdr.call_start.isoformat() if cdr.call_start else "",
                cdr.call_end.isoformat() if cdr.call_end else "",
                cdr.duration_seconds or 0,
                cdr.disposition or "",
            ])

        csv_bytes = output.getvalue().encode("utf-8")
        output.close()

        # Send as a document via Telegram
        filename = f"calls_{target_id}.csv"
        await update.message.reply_document(
            document=io.BytesIO(csv_bytes),
            filename=filename,
            caption=(
                f"📤 Call records for agent `{target_id}` "
                f"({agent.username or 'N/A'}) — {len(cdrs)} record(s)"
            ),
            parse_mode="Markdown",
        )

        await update.message.reply_text(
            "✅ Export complete!",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in export_calls flow: %s", exc)
        await update.message.reply_text(
            "❌ Error exporting call records. Please try again later.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
    except Exception as exc:
        logger.error("Unexpected error in export_calls flow: %s", exc)
        await update.message.reply_text(
            "❌ An unexpected error occurred during export.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )

    return ConversationHandler.END


async def _export_calls_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for export calls flow."""
    context.user_data.pop("flow_state", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Export Calls flow timed out due to inactivity.",
            reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# Shared fallback handlers
# ===================================================================

async def _amflow_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Cancel button — return to Agent Management without saving."""
    query = update.callback_query
    await query.answer()

    # Clean up any flow state
    context.user_data.pop("amflow_edit", None)
    context.user_data.pop("amflow_reset_target", None)
    context.user_data.pop("amflow_delete", None)

    await query.edit_message_text(
        "❌ Cancelled. No changes were made.",
        reply_markup=_BACK_TO_AGENT_MGMT_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# ConversationHandler factories
# ===================================================================

def build_view_agent_handler() -> ConversationHandler:
    """Build the View Agent Profile ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _view_agent_entry, pattern=r"^agent_mgmt:view$",
            ),
        ],
        states={
            _VA_WAITING_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _view_agent_receive_id,
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _view_agent_timeout),
                CallbackQueryHandler(_view_agent_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_amflow_cancel, pattern=r"^amflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_edit_agent_handler() -> ConversationHandler:
    """Build the Edit Agent ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _edit_agent_entry, pattern=r"^agent_mgmt:edit$",
            ),
        ],
        states={
            _EA_WAITING_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _edit_agent_receive_id,
                ),
            ],
            _EA_SELECT_FIELD: [
                CallbackQueryHandler(
                    _edit_agent_select_field, pattern=r"^amflow:field:",
                ),
            ],
            _EA_WAITING_VALUE: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _edit_agent_receive_value,
                ),
            ],
            _EA_CONFIRM_CREATE: [
                CallbackQueryHandler(
                    _edit_agent_create_authorized,
                    pattern=r"^amflow:create_authorized_agent$",
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _edit_agent_timeout),
                CallbackQueryHandler(_edit_agent_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_amflow_cancel, pattern=r"^amflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_reset_agent_handler() -> ConversationHandler:
    """Build the Reset Agent ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _reset_agent_entry, pattern=r"^agent_mgmt:reset$",
            ),
        ],
        states={
            _RA_WAITING_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _reset_agent_receive_id,
                ),
            ],
            _RA_CONFIRM: [
                CallbackQueryHandler(
                    _reset_agent_confirm, pattern=r"^amflow:reset_confirm$",
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _reset_agent_timeout),
                CallbackQueryHandler(_reset_agent_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_amflow_cancel, pattern=r"^amflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_delete_agent_handler() -> ConversationHandler:
    """Build the Delete Agent ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _delete_agent_entry, pattern=r"^agent_mgmt:delete$",
            ),
        ],
        states={
            _DA_WAITING_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _delete_agent_receive_id,
                ),
            ],
            _DA_CONFIRM: [
                CallbackQueryHandler(
                    _delete_agent_confirm, pattern=r"^amflow:delete_confirm$",
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _delete_agent_timeout),
                CallbackQueryHandler(_delete_agent_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_amflow_cancel, pattern=r"^amflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_export_calls_handler() -> ConversationHandler:
    """Build the Export Calls ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _export_calls_entry, pattern=r"^agent_mgmt:export$",
            ),
        ],
        states={
            _EC_WAITING_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _export_calls_receive_id,
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _export_calls_timeout),
                CallbackQueryHandler(_export_calls_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_amflow_cancel, pattern=r"^amflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
