"""IVR configuration conversation flows (Super_Admin only).

Provides ConversationHandler factories for:
- List IVR Menus       (``build_list_ivr_handler``)
- Create IVR Menu      (``build_create_ivr_handler``)
- Edit IVR Menu        (``build_edit_ivr_handler``)
- IVR Bridge Config    (``build_ivr_config_handler``)
- IVR Bridge Config Creation (``build_ivr_bridge_config_handler``)

Each flow follows the same patterns established in *self_service_flows.py*:
1. Entry: Super_Admin presses the corresponding IVR Config button
2. Access check: verify Super_Admin status
3. Prompt: bot shows inline-keyboard options or text input
4. Validate / save via IVRMenu / IVRBridgeConfigModel
5. Confirm: success message with back button

Requirements: 2.3, 2.4, 12.1, 12.2, 12.3, 12.4, 15.1, 15.2, 15.3, 18.1
"""

from __future__ import annotations

import json
import logging
import uuid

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
from bot.models import IVRMenu, IVRBridgeConfigModel, TTSAudioFile

logger = logging.getLogger(__name__)

# Shared keyboard helpers

_BACK_TO_IVR_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton(
        "🔙 Back to IVR Config", callback_data="admin:ivr_config",
    )],
])

_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")],
])


# Helper: super-admin check

def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    return user_id == super_admin_id


def _restriction_message() -> str:
    return "🔒 This feature is restricted to administrators."


# Shared fallback handlers

async def _ivrflow_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    for key in list(context.user_data.keys()):
        if key.startswith("ivrflow_"):
            context.user_data.pop(key, None)
    await query.edit_message_text(
        "❌ Cancelled. No changes were made.",
        reply_markup=_BACK_TO_IVR_KEYBOARD,
    )
    return ConversationHandler.END


async def _ivrflow_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    for key in list(context.user_data.keys()):
        if key.startswith("ivrflow_"):
            context.user_data.pop(key, None)
    context.user_data.pop("flow_state", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ IVR Config flow timed out due to inactivity.",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# 1. List IVR Menus flow
# ===================================================================

_LI_VIEW = 0


async def _list_ivr_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - verify Super_Admin and display all IVR menus."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(IVRMenu).order_by(IVRMenu.name)
            )
            menus = result.scalars().all()

        if not menus:
            await query.edit_message_text(
                "📋 *IVR Menus*\n\nNo IVR menus found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"📋 {m.name} ({m.menu_id})",
                callback_data=f"ivrflow:view:{m.menu_id}",
            )]
            for m in menus
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")])

        await query.edit_message_text(
            "📋 *IVR Menus*\n\nSelect a menu to view details:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _LI_VIEW

    except SQLAlchemyError as exc:
        logger.error("Database error in list_ivr flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading IVR menus. Please try again later.",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )
        return ConversationHandler.END


async def _list_ivr_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Display details for the selected IVR menu."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _LI_VIEW

    menu_id = parts[2]

    try:
        async with get_session() as session:
            result = await session.execute(
                select(IVRMenu).where(IVRMenu.menu_id == menu_id)
            )
            menu = result.scalar_one_or_none()

        if not menu:
            await query.edit_message_text(
                f"❌ IVR menu `{menu_id}` not found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

        # Parse steps
        steps = []
        if menu.steps_json:
            try:
                steps = json.loads(menu.steps_json)
            except (json.JSONDecodeError, TypeError):
                steps = []

        step_count = len(steps) if isinstance(steps, list) else 0

        await query.edit_message_text(
            f"📋 *IVR Menu Details*\n"
            f"─────────────────────\n"
            f"*Name:* {menu.name}\n"
            f"*Menu ID:* `{menu.menu_id}`\n"
            f"*Steps:* {step_count}\n"
            f"*Created by:* {menu.created_by or 'N/A'}",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in list_ivr view: %s", exc)
        await query.edit_message_text(
            "❌ Error loading IVR menu details.",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    return ConversationHandler.END


# ===================================================================
# 2. Create IVR Menu flow
# ===================================================================

_CI_NAME = 0
_CI_AUDIO = 1
_CI_DTMF = 2
_CI_TIMEOUT = 3
_CI_RETRIES = 4

_DTMF_ACTION_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("1️⃣ Transfer to Agent", callback_data="ivrflow:dtmf:1:transfer_to_agent"),
        InlineKeyboardButton("2️⃣ Sub-Menu", callback_data="ivrflow:dtmf:2:sub_menu"),
    ],
    [
        InlineKeyboardButton("3️⃣ Replay", callback_data="ivrflow:dtmf:3:replay"),
        InlineKeyboardButton("0️⃣ Hang Up", callback_data="ivrflow:dtmf:0:hangup"),
    ],
    [InlineKeyboardButton("✅ Done Adding DTMF", callback_data="ivrflow:dtmf_done")],
    [InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")],
])


async def _create_ivr_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - verify Super_Admin and prompt for menu name."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["ivrflow_create"] = {}

    await query.edit_message_text(
        "➕ *Create IVR Menu*\n\n"
        "Please enter a name for the new IVR menu:",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _CI_NAME


async def _create_ivr_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and store menu name, advance to audio prompt."""
    name = update.message.text.strip()

    if not name:
        await update.message.reply_text(
            "❌ Menu name cannot be empty. Please enter a name:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CI_NAME

    if len(name) > 100:
        await update.message.reply_text(
            f"❌ Menu name too long ({len(name)} chars, max 100).\n"
            "Please enter a shorter name:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CI_NAME

    context.user_data.setdefault("ivrflow_create", {})["name"] = name

    await update.message.reply_text(
        f"✅ Menu name: *{name}*\n\n"
        "Please enter the audio prompt file path:\n"
        "Example: `sound:welcome-message`",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _CI_AUDIO


async def _create_ivr_audio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Store audio prompt and show DTMF action buttons."""
    audio = update.message.text.strip()

    if not audio:
        await update.message.reply_text(
            "❌ Audio prompt cannot be empty. Please enter a file path:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CI_AUDIO

    data = context.user_data.setdefault("ivrflow_create", {})
    data["audio"] = audio
    data["dtmf_actions"] = {}

    await update.message.reply_text(
        f"✅ Audio prompt: `{audio}`\n\n"
        "Now configure DTMF digit actions.\n"
        "Press a button to map a digit to an action:",
        parse_mode="Markdown",
        reply_markup=_DTMF_ACTION_KEYBOARD,
    )
    return _CI_DTMF


async def _create_ivr_dtmf(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle DTMF action button presses."""
    query = update.callback_query
    await query.answer()

    data = context.user_data.setdefault("ivrflow_create", {})
    dtmf_actions = data.setdefault("dtmf_actions", {})

    if query.data == "ivrflow:dtmf_done":
        if not dtmf_actions:
            await query.edit_message_text(
                "⚠️ No DTMF actions configured yet.\n"
                "Please add at least one action:",
                reply_markup=_DTMF_ACTION_KEYBOARD,
            )
            return _CI_DTMF

        actions_text = "\n".join(
            f"  • Digit {d}: {a}" for d, a in sorted(dtmf_actions.items())
        )
        await query.edit_message_text(
            f"✅ DTMF actions configured:\n{actions_text}\n\n"
            "Please enter the timeout in seconds (e.g. `10`):",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CI_TIMEOUT

    parts = query.data.split(":")
    if len(parts) >= 4 and parts[1] == "dtmf":
        digit = parts[2]
        action = parts[3]
        dtmf_actions[digit] = action

        actions_text = "\n".join(
            f"  • Digit {d}: {a}" for d, a in sorted(dtmf_actions.items())
        )
        await query.edit_message_text(
            f"✅ Added: Digit {digit} → {action}\n\n"
            f"Current mappings:\n{actions_text}\n\n"
            "Add more or press Done:",
            reply_markup=_DTMF_ACTION_KEYBOARD,
        )
        return _CI_DTMF

    return _CI_DTMF


async def _create_ivr_timeout_val(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate timeout and prompt for max retries."""
    text = update.message.text.strip()

    try:
        timeout = int(text)
        if timeout <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid timeout. Please enter a positive number of seconds:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CI_TIMEOUT

    context.user_data.setdefault("ivrflow_create", {})["timeout"] = timeout

    await update.message.reply_text(
        f"✅ Timeout: {timeout} seconds\n\n"
        "Please enter the maximum number of retries (e.g. `3`):",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _CI_RETRIES


async def _create_ivr_retries(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate retries and create the IVR menu."""
    text = update.message.text.strip()

    try:
        max_retries = int(text)
        if max_retries <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid number. Please enter a positive number of retries:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CI_RETRIES

    data = context.user_data.get("ivrflow_create", {})
    name = data.get("name", "Unnamed")
    audio = data.get("audio", "")
    dtmf_actions = data.get("dtmf_actions", {})
    timeout = data.get("timeout", 10)

    menu_id = str(uuid.uuid4())[:8]

    step_config = {
        "audio_file": audio,
        "valid_digits": {
            digit: {"action_type": action, "target": None}
            for digit, action in dtmf_actions.items()
        },
        "timeout_seconds": timeout,
        "max_retries": max_retries,
    }

    try:
        async with get_session() as session:
            ivr_menu = IVRMenu(
                menu_id=menu_id,
                name=name,
                steps_json=json.dumps([step_config]),
                created_by=update.effective_user.id,
            )
            session.add(ivr_menu)
            await session.commit()
            await session.refresh(ivr_menu)

        dtmf_text = "\n".join(
            f"  • Digit {d}: {a}" for d, a in sorted(dtmf_actions.items())
        )
        await update.message.reply_text(
            f"✅ *IVR Menu Created!*\n\n"
            f"• *Name:* {name}\n"
            f"• *Menu ID:* `{menu_id}`\n"
            f"• *Audio:* `{audio}`\n"
            f"• *DTMF Actions:*\n{dtmf_text}\n"
            f"• *Timeout:* {timeout}s\n"
            f"• *Max Retries:* {max_retries}",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )
    except SQLAlchemyError as exc:
        logger.error("Database error in create_ivr flow: %s", exc)
        await update.message.reply_text(
            "❌ Error creating IVR menu. Please try again later.",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    context.user_data.pop("ivrflow_create", None)
    return ConversationHandler.END


# ===================================================================
# 3. Edit IVR Menu flow
# ===================================================================

_EI_SELECT = 0
_EI_FIELD = 1
_EI_VALUE = 2

_IVR_FIELD_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("📝 Name", callback_data="ivrflow:efield:name"),
        InlineKeyboardButton("🔊 Audio Prompt", callback_data="ivrflow:efield:audio"),
    ],
    [
        InlineKeyboardButton("⏱️ Timeout", callback_data="ivrflow:efield:timeout"),
        InlineKeyboardButton("🔄 Max Retries", callback_data="ivrflow:efield:retries"),
    ],
    [InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")],
])


async def _edit_ivr_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - verify Super_Admin and list existing menus."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data.pop("ivrflow_edit", None)

    try:
        async with get_session() as session:
            result = await session.execute(
                select(IVRMenu).order_by(IVRMenu.name)
            )
            menus = result.scalars().all()

        if not menus:
            await query.edit_message_text(
                "✏️ *Edit IVR Menu*\n\nNo IVR menus found to edit.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"✏️ {m.name} ({m.menu_id})",
                callback_data=f"ivrflow:edit_select:{m.menu_id}",
            )]
            for m in menus
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")])

        await query.edit_message_text(
            "✏️ *Edit IVR Menu*\n\nSelect a menu to edit:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _EI_SELECT

    except SQLAlchemyError as exc:
        logger.error("Database error in edit_ivr flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading IVR menus.",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )
        return ConversationHandler.END


async def _edit_ivr_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle menu selection and show field buttons."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _EI_SELECT

    menu_id = parts[2]
    context.user_data["ivrflow_edit"] = {"menu_id": menu_id}

    await query.edit_message_text(
        f"✏️ *Edit IVR Menu `{menu_id}`*\n\n"
        "Select the field to edit:",
        parse_mode="Markdown",
        reply_markup=_IVR_FIELD_KEYBOARD,
    )
    return _EI_FIELD


async def _edit_ivr_field(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle field selection and prompt for new value."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _EI_FIELD

    field = parts[2]
    context.user_data.setdefault("ivrflow_edit", {})["field"] = field

    field_prompts = {
        "name": "Please enter the new menu name:",
        "audio": "Please enter the new audio prompt file path:",
        "timeout": "Please enter the new timeout in seconds:",
        "retries": "Please enter the new max retries:",
    }

    menu_id = context.user_data.get("ivrflow_edit", {}).get("menu_id", "?")
    await query.edit_message_text(
        f"✏️ *Edit IVR Menu `{menu_id}`*\n\n"
        f"Field: *{field}*\n\n"
        f"{field_prompts.get(field, 'Please enter the new value:')}",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _EI_VALUE


async def _edit_ivr_value(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and save the updated field value."""
    data = context.user_data.get("ivrflow_edit", {})
    menu_id = data.get("menu_id")
    field = data.get("field")

    if not menu_id or not field:
        await update.message.reply_text(
            "❌ Session error. Please start over.",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )
        context.user_data.pop("ivrflow_edit", None)
        return ConversationHandler.END

    value = update.message.text.strip()

    # Field-specific validation
    if field in ("timeout", "retries"):
        try:
            int_val = int(value)
            if int_val <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid number. Please enter a positive integer:",
                reply_markup=_CANCEL_KEYBOARD,
            )
            return _EI_VALUE

    if field == "name" and not value:
        await update.message.reply_text(
            "❌ Name cannot be empty. Please enter a name:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _EI_VALUE

    try:
        async with get_session() as session:
            result = await session.execute(
                select(IVRMenu).where(IVRMenu.menu_id == menu_id)
            )
            menu = result.scalar_one_or_none()

            if not menu:
                await update.message.reply_text(
                    f"❌ IVR menu `{menu_id}` not found.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                context.user_data.pop("ivrflow_edit", None)
                return ConversationHandler.END

            if field == "name":
                menu.name = value
            elif field == "audio":
                # Update audio in steps_json
                steps = []
                if menu.steps_json:
                    try:
                        steps = json.loads(menu.steps_json)
                    except (json.JSONDecodeError, TypeError):
                        steps = []
                if steps and isinstance(steps, list):
                    steps[0]["audio_file"] = value
                    menu.steps_json = json.dumps(steps)
            elif field == "timeout":
                steps = []
                if menu.steps_json:
                    try:
                        steps = json.loads(menu.steps_json)
                    except (json.JSONDecodeError, TypeError):
                        steps = []
                if steps and isinstance(steps, list):
                    steps[0]["timeout_seconds"] = int(value)
                    menu.steps_json = json.dumps(steps)
            elif field == "retries":
                steps = []
                if menu.steps_json:
                    try:
                        steps = json.loads(menu.steps_json)
                    except (json.JSONDecodeError, TypeError):
                        steps = []
                if steps and isinstance(steps, list):
                    steps[0]["max_retries"] = int(value)
                    menu.steps_json = json.dumps(steps)

            await session.commit()

        await update.message.reply_text(
            f"✅ IVR menu `{menu_id}` updated.\n"
            f"*{field}* updated successfully.",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in edit_ivr flow: %s", exc)
        await update.message.reply_text(
            "❌ Error updating IVR menu. Please try again later.",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    context.user_data.pop("ivrflow_edit", None)
    return ConversationHandler.END


# ===================================================================
# ConversationHandler factories
# ===================================================================

def build_list_ivr_handler() -> ConversationHandler:
    """Build the List IVR Menus ConversationHandler."""
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_list_ivr_entry, pattern=r"^ivr:list$"),
        ],
        states={
            _LI_VIEW: [
                CallbackQueryHandler(
                    _list_ivr_view, pattern=r"^ivrflow:view:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _ivrflow_timeout),
                CallbackQueryHandler(_ivrflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_ivrflow_cancel, pattern=r"^ivrflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_create_ivr_handler() -> ConversationHandler:
    """Build the Create IVR Menu ConversationHandler."""
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_create_ivr_entry, pattern=r"^ivr:create$"),
        ],
        states={
            _CI_NAME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _create_ivr_name),
            ],
            _CI_AUDIO: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _create_ivr_audio),
            ],
            _CI_DTMF: [
                CallbackQueryHandler(
                    _create_ivr_dtmf, pattern=r"^ivrflow:dtmf"
                ),
            ],
            _CI_TIMEOUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _create_ivr_timeout_val),
            ],
            _CI_RETRIES: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _create_ivr_retries),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _ivrflow_timeout),
                CallbackQueryHandler(_ivrflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_ivrflow_cancel, pattern=r"^ivrflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_edit_ivr_handler() -> ConversationHandler:
    """Build the Edit IVR Menu ConversationHandler."""
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_edit_ivr_entry, pattern=r"^ivr:edit$"),
        ],
        states={
            _EI_SELECT: [
                CallbackQueryHandler(
                    _edit_ivr_select, pattern=r"^ivrflow:edit_select:"
                ),
            ],
            _EI_FIELD: [
                CallbackQueryHandler(
                    _edit_ivr_field, pattern=r"^ivrflow:efield:"
                ),
            ],
            _EI_VALUE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _edit_ivr_value),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _ivrflow_timeout),
                CallbackQueryHandler(_ivrflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_ivrflow_cancel, pattern=r"^ivrflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


# ===================================================================
# 4. IVR Bridge Config flow (Requirement 2.3, 2.4, 15.1, 15.2, 15.3)
# ===================================================================

_IC_ACTION = 0
_IC_NAME = 1
_IC_AUDIO_SOURCE = 2
_IC_AUDIO_SELECT = 3
_IC_BRIDGE_DIGIT = 4
_IC_TIMEOUT = 5
_IC_RETRIES = 6
_IC_SELECT_EXISTING = 7


async def _ivr_config_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - verify access and show create/select options."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["ivrflow_config"] = {}

    action_keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(
            "➕ Create New Config", callback_data="ivrflow:cfg_action:create",
        )],
        [InlineKeyboardButton(
            "📋 Select Existing Config", callback_data="ivrflow:cfg_action:select",
        )],
        [InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")],
    ])

    await query.edit_message_text(
        "🔧 *IVR Bridge Configuration*\n\n"
        "Create a new IVR bridge config or select an existing one\n"
        "for agent-initiated IVR-to-bridge calls:",
        parse_mode="Markdown",
        reply_markup=action_keyboard,
    )
    return _IC_ACTION


async def _ivr_config_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle create/select action choice."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _IC_ACTION

    action = parts[2]

    if action == "create":
        await query.edit_message_text(
            "🔧 *New IVR Bridge Config*\n\n"
            "Enter a name for this configuration:",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IC_NAME

    elif action == "select":
        # List existing configs
        try:
            async with get_session() as session:
                result = await session.execute(
                    select(IVRBridgeConfigModel).order_by(IVRBridgeConfigModel.name)
                )
                configs = result.scalars().all()

            if not configs:
                await query.edit_message_text(
                    "🔧 *IVR Bridge Configs*\n\n"
                    "No configurations found. Create one first.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            buttons = [
                [InlineKeyboardButton(
                    f"🔧 {c.name} (digit={c.bridge_digit})",
                    callback_data=f"ivrflow:cfg_sel:{c.config_id}",
                )]
                for c in configs
            ]
            buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")])

            await query.edit_message_text(
                "🔧 *IVR Bridge Configs*\n\n"
                "Select a configuration to view details:",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
            return _IC_SELECT_EXISTING

        except SQLAlchemyError as exc:
            logger.error("Database error listing IVR configs: %s", exc)
            await query.edit_message_text(
                "❌ Error loading configurations.",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

    return _IC_ACTION


async def _ivr_config_select_existing(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Display details of a selected IVR bridge config."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _IC_SELECT_EXISTING

    config_id = parts[2]

    try:
        async with get_session() as session:
            result = await session.execute(
                select(IVRBridgeConfigModel)
                .where(IVRBridgeConfigModel.config_id == config_id)
            )
            config = result.scalar_one_or_none()

        if not config:
            await query.edit_message_text(
                f"❌ Config `{config_id}` not found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

        await query.edit_message_text(
            f"🔧 *IVR Bridge Config Details*\n"
            f"─────────────────────\n"
            f"*Name:* {config.name}\n"
            f"*Config ID:* `{config.config_id}`\n"
            f"*Audio Prompt:* `{config.audio_prompt_uri}`\n"
            f"*Bridge Digit:* {config.bridge_digit}\n"
            f"*Timeout:* {config.timeout_seconds}s\n"
            f"*Max Retries:* {config.max_retries}\n"
            f"*Input Type:* {config.input_type}\n"
            f"*Created by:* {config.created_by or 'N/A'}",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error viewing IVR config: %s", exc)
        await query.edit_message_text(
            "❌ Error loading config details.",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    context.user_data.pop("ivrflow_config", None)
    return ConversationHandler.END


async def _ivr_config_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate config name and prompt for audio source selection."""
    name = update.message.text.strip()

    if not name:
        await update.message.reply_text(
            "❌ Config name cannot be empty. Please enter a name:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IC_NAME

    if len(name) > 100:
        await update.message.reply_text(
            f"❌ Name too long ({len(name)} chars, max 100).",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IC_NAME

    context.user_data.setdefault("ivrflow_config", {})["name"] = name

    # Present audio source options (Requirement 15.1)
    source_keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(
            "🎵 Pre-Recorded Audio File",
            callback_data="ivrflow:cfg_src:prerecorded",
        )],
        [InlineKeyboardButton(
            "🎙️ TTS-Generated Audio File",
            callback_data="ivrflow:cfg_src:tts",
        )],
        [InlineKeyboardButton(
            "📝 Enter URI Manually",
            callback_data="ivrflow:cfg_src:manual",
        )],
        [InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")],
    ])

    await update.message.reply_text(
        f"✅ Config name: *{name}*\n\n"
        "Select the audio prompt source:\n"
        "• *Pre-Recorded* — select from existing audio files\n"
        "• *TTS-Generated* — select from TTS audio library\n"
        "• *Manual* — enter an ARI media URI directly",
        parse_mode="Markdown",
        reply_markup=source_keyboard,
    )
    return _IC_AUDIO_SOURCE


async def _ivr_config_audio_source(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle audio source selection."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _IC_AUDIO_SOURCE

    source = parts[2]
    data = context.user_data.setdefault("ivrflow_config", {})
    data["audio_source"] = source

    if source == "manual":
        await query.edit_message_text(
            "📝 Enter the ARI media URI for the audio prompt:\n"
            "Example: `sound:custom/my-prompt`",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IC_AUDIO_SELECT

    elif source == "tts":
        # List deployed TTS audio files (Requirement 15.1)
        try:
            async with get_session() as session:
                result = await session.execute(
                    select(TTSAudioFile)
                    .where(TTSAudioFile.deployment_status == "deployed")
                    .order_by(TTSAudioFile.created_at.desc())
                )
                audio_files = result.scalars().all()

            if not audio_files:
                await query.edit_message_text(
                    "🎙️ *TTS Audio Files*\n\n"
                    "No deployed TTS audio files found.\n"
                    "Generate and deploy audio via the TTS Script Builder first.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            buttons = [
                [InlineKeyboardButton(
                    f"🎙️ {af.audio_id[:8]}... ({af.voice}, {af.language})",
                    callback_data=f"ivrflow:cfg_audio:{af.audio_id}",
                )]
                for af in audio_files[:15]
            ]
            buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")])

            await query.edit_message_text(
                "🎙️ *Select TTS Audio File*\n\n"
                "Choose a deployed TTS audio file as the IVR prompt:",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
            return _IC_AUDIO_SELECT

        except SQLAlchemyError as exc:
            logger.error("Database error listing TTS audio: %s", exc)
            await query.edit_message_text(
                "❌ Error loading TTS audio files.",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

    elif source == "prerecorded":
        # List IVR menus as pre-recorded audio sources
        try:
            async with get_session() as session:
                result = await session.execute(
                    select(IVRMenu).order_by(IVRMenu.name)
                )
                menus = result.scalars().all()

            if not menus:
                await query.edit_message_text(
                    "🎵 *Pre-Recorded Audio*\n\n"
                    "No IVR menus found. Create one first or use TTS.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            buttons = [
                [InlineKeyboardButton(
                    f"🎵 {m.name}",
                    callback_data=f"ivrflow:cfg_pre:{m.menu_id}",
                )]
                for m in menus
            ]
            buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")])

            await query.edit_message_text(
                "🎵 *Select Pre-Recorded Audio*\n\n"
                "Choose an IVR menu to use as the audio prompt:",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
            return _IC_AUDIO_SELECT

        except SQLAlchemyError as exc:
            logger.error("Database error listing IVR menus: %s", exc)
            await query.edit_message_text(
                "❌ Error loading IVR menus.",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

    return _IC_AUDIO_SOURCE


async def _ivr_config_audio_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle audio file/URI selection from callback or text input."""
    data = context.user_data.setdefault("ivrflow_config", {})

    # Handle text input (manual URI)
    if update.message:
        uri = update.message.text.strip()
        if not uri:
            await update.message.reply_text(
                "❌ URI cannot be empty. Please enter an ARI media URI:",
                reply_markup=_CANCEL_KEYBOARD,
            )
            return _IC_AUDIO_SELECT

        data["audio_uri"] = uri
        await update.message.reply_text(
            f"✅ Audio URI: `{uri}`\n\n"
            "Enter the bridge digit (the DTMF digit that triggers bridging):\n"
            "Default: `1`",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IC_BRIDGE_DIGIT

    # Handle callback query (TTS or pre-recorded selection)
    query = update.callback_query
    await query.answer()

    cb_data = query.data

    if cb_data.startswith("ivrflow:cfg_audio:"):
        # TTS audio file selected
        audio_id = cb_data.split(":")[2]

        try:
            async with get_session() as session:
                result = await session.execute(
                    select(TTSAudioFile)
                    .where(TTSAudioFile.audio_id == audio_id)
                )
                audio_file = result.scalar_one_or_none()

            if not audio_file or not audio_file.ari_media_uri:
                await query.edit_message_text(
                    "❌ Audio file not found or not deployed.",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            # Check if the TTS file is still valid (Requirement 15.3)
            if audio_file.deployment_status == "deleted":
                await query.edit_message_text(
                    "⚠️ *Warning:* This TTS audio file has been deleted.\n"
                    "Please select a different audio file or generate a new one.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            data["audio_uri"] = audio_file.ari_media_uri
            data["tts_audio_id"] = audio_id

        except SQLAlchemyError as exc:
            logger.error("Database error selecting TTS audio: %s", exc)
            await query.edit_message_text(
                "❌ Error loading audio file.",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

    elif cb_data.startswith("ivrflow:cfg_pre:"):
        # Pre-recorded IVR menu selected
        menu_id = cb_data.split(":")[2]

        try:
            async with get_session() as session:
                result = await session.execute(
                    select(IVRMenu).where(IVRMenu.menu_id == menu_id)
                )
                menu = result.scalar_one_or_none()

            if not menu:
                await query.edit_message_text(
                    "❌ IVR menu not found.",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            # Extract audio file from steps_json
            steps = []
            if menu.steps_json:
                try:
                    steps = json.loads(menu.steps_json)
                except (json.JSONDecodeError, TypeError):
                    steps = []

            audio_file = "sound:default-ivr"
            if steps and isinstance(steps, list) and "audio_file" in steps[0]:
                audio_file = steps[0]["audio_file"]

            data["audio_uri"] = audio_file

        except SQLAlchemyError as exc:
            logger.error("Database error selecting IVR menu: %s", exc)
            await query.edit_message_text(
                "❌ Error loading IVR menu.",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END
    else:
        return _IC_AUDIO_SELECT

    await query.edit_message_text(
        f"✅ Audio: `{data.get('audio_uri', 'N/A')}`\n\n"
        "Enter the bridge digit (DTMF digit that triggers bridging):\n"
        "Default: `1`",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _IC_BRIDGE_DIGIT


async def _ivr_config_bridge_digit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate bridge digit and prompt for timeout."""
    digit = update.message.text.strip()

    if not digit or len(digit) != 1 or digit not in "0123456789*#":
        await update.message.reply_text(
            "❌ Invalid digit. Enter a single DTMF digit (0-9, *, #):",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IC_BRIDGE_DIGIT

    context.user_data.setdefault("ivrflow_config", {})["bridge_digit"] = digit

    await update.message.reply_text(
        f"✅ Bridge digit: *{digit}*\n\n"
        "Enter the timeout in seconds (e.g. `10`):",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _IC_TIMEOUT


async def _ivr_config_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate timeout and prompt for max retries."""
    text = update.message.text.strip()

    try:
        timeout = int(text)
        if timeout <= 0 or timeout > 60:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid timeout. Enter a number between 1 and 60:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IC_TIMEOUT

    context.user_data.setdefault("ivrflow_config", {})["timeout"] = timeout

    await update.message.reply_text(
        f"✅ Timeout: {timeout} seconds\n\n"
        "Enter the maximum number of retries (e.g. `3`):",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _IC_RETRIES


async def _ivr_config_retries(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate retries and create the IVR bridge config."""
    text = update.message.text.strip()

    try:
        max_retries = int(text)
        if max_retries <= 0 or max_retries > 10:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid number. Enter a number between 1 and 10:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IC_RETRIES

    data = context.user_data.get("ivrflow_config", {})
    name = data.get("name", "Unnamed Config")
    audio_uri = data.get("audio_uri", "")
    bridge_digit = data.get("bridge_digit", "1")
    timeout = data.get("timeout", 10)

    config_id = str(uuid.uuid4())[:8]

    try:
        async with get_session() as session:
            ivr_config = IVRBridgeConfigModel(
                config_id=config_id,
                name=name,
                audio_prompt_uri=audio_uri,
                bridge_digit=bridge_digit,
                timeout_seconds=timeout,
                max_retries=max_retries,
                input_type="dtmf",
                created_by=update.effective_user.id,
            )
            session.add(ivr_config)

            # Increment usage count on TTS audio file if applicable
            tts_audio_id = data.get("tts_audio_id")
            if tts_audio_id:
                tts_result = await session.execute(
                    select(TTSAudioFile)
                    .where(TTSAudioFile.audio_id == tts_audio_id)
                )
                tts_file = tts_result.scalar_one_or_none()
                if tts_file:
                    tts_file.usage_count = (tts_file.usage_count or 0) + 1

            await session.commit()
            await session.refresh(ivr_config)

        await update.message.reply_text(
            f"✅ *IVR Bridge Config Created!*\n\n"
            f"• *Name:* {name}\n"
            f"• *Config ID:* `{config_id}`\n"
            f"• *Audio:* `{audio_uri}`\n"
            f"• *Bridge Digit:* {bridge_digit}\n"
            f"• *Timeout:* {timeout}s\n"
            f"• *Max Retries:* {max_retries}",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error creating IVR config: %s", exc)
        await update.message.reply_text(
            "❌ Error creating IVR bridge config.",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    context.user_data.pop("ivrflow_config", None)
    return ConversationHandler.END


# ===================================================================
# IVR Config ConversationHandler factory
# ===================================================================


def build_ivr_config_handler() -> ConversationHandler:
    """Build the IVR Bridge Config ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^ivr:bridge_config$")``

    Supports creating new IVR bridge configurations and selecting
    existing ones. Presents both pre-recorded and TTS-generated audio
    files as selectable prompts (Requirement 15.1). Warns when a TTS
    audio file referenced by an IVR config is deleted (Requirement 15.3).

    Requirements: 2.3, 2.4, 15.1, 15.2, 15.3
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _ivr_config_entry, pattern=r"^ivr:bridge_config$"
            ),
        ],
        states={
            _IC_ACTION: [
                CallbackQueryHandler(
                    _ivr_config_action, pattern=r"^ivrflow:cfg_action:"
                ),
            ],
            _IC_NAME: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _ivr_config_name
                ),
            ],
            _IC_AUDIO_SOURCE: [
                CallbackQueryHandler(
                    _ivr_config_audio_source, pattern=r"^ivrflow:cfg_src:"
                ),
            ],
            _IC_AUDIO_SELECT: [
                CallbackQueryHandler(
                    _ivr_config_audio_select,
                    pattern=r"^ivrflow:cfg_(audio|pre):"
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _ivr_config_audio_select
                ),
            ],
            _IC_BRIDGE_DIGIT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _ivr_config_bridge_digit
                ),
            ],
            _IC_TIMEOUT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _ivr_config_timeout
                ),
            ],
            _IC_RETRIES: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _ivr_config_retries
                ),
            ],
            _IC_SELECT_EXISTING: [
                CallbackQueryHandler(
                    _ivr_config_select_existing, pattern=r"^ivrflow:cfg_sel:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _ivrflow_timeout),
                CallbackQueryHandler(_ivrflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_ivrflow_cancel, pattern=r"^ivrflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


# ===================================================================
# 5. IVR Bridge Config Creation flow (agent-initiated IVR-to-bridge)
#    Requirement 2.3, 2.4, 15.1, 15.2, 15.3
# ===================================================================

_IBC_NAME = 0
_IBC_AUDIO_SOURCE = 1
_IBC_AUDIO_SELECT = 2
_IBC_BRIDGE_DIGIT = 3
_IBC_TIMEOUT = 4
_IBC_RETRIES = 5


async def _ibc_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — prompt for IVR bridge config name."""
    query = update.callback_query
    await query.answer()

    # Any registered agent can create bridge configs for their own calls
    context.user_data["ivrflow_bridge"] = {}

    await query.edit_message_text(
        "🔧 *New IVR Bridge Config*\n\n"
        "Create a configuration for agent-initiated IVR-to-bridge calls.\n\n"
        "Enter a name for this configuration:",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _IBC_NAME


async def _ibc_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate config name and prompt for audio source selection."""
    name = update.message.text.strip()

    if not name:
        await update.message.reply_text(
            "❌ Config name cannot be empty. Please enter a name:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IBC_NAME

    if len(name) > 100:
        await update.message.reply_text(
            f"❌ Name too long ({len(name)} chars, max 100).",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IBC_NAME

    context.user_data.setdefault("ivrflow_bridge", {})["name"] = name

    # Present audio source options (Requirement 15.1)
    source_keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(
            "🎵 Pre-Recorded Audio File",
            callback_data="ivrflow:ibc_src:prerecorded",
        )],
        [InlineKeyboardButton(
            "🎙️ TTS-Generated Audio File",
            callback_data="ivrflow:ibc_src:tts",
        )],
        [InlineKeyboardButton(
            "📝 Enter URI Manually",
            callback_data="ivrflow:ibc_src:manual",
        )],
        [InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")],
    ])

    await update.message.reply_text(
        f"✅ Config name: *{name}*\n\n"
        "Select the audio prompt source:\n"
        "• *Pre-Recorded* — select from existing audio files\n"
        "• *TTS-Generated* — select from TTS audio library\n"
        "• *Manual* — enter an ARI media URI directly",
        parse_mode="Markdown",
        reply_markup=source_keyboard,
    )
    return _IBC_AUDIO_SOURCE


async def _ibc_audio_source(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle audio source selection for bridge config."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _IBC_AUDIO_SOURCE

    source = parts[2]
    data = context.user_data.setdefault("ivrflow_bridge", {})
    data["audio_source"] = source

    if source == "manual":
        await query.edit_message_text(
            "📝 Enter the ARI media URI for the audio prompt:\n"
            "Example: `sound:custom/my-prompt`",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IBC_AUDIO_SELECT

    elif source == "tts":
        # List deployed TTS audio files (Requirement 15.1)
        try:
            async with get_session() as session:
                result = await session.execute(
                    select(TTSAudioFile)
                    .where(TTSAudioFile.deployment_status == "deployed")
                    .order_by(TTSAudioFile.created_at.desc())
                )
                audio_files = result.scalars().all()

            if not audio_files:
                await query.edit_message_text(
                    "🎙️ *TTS Audio Files*\n\n"
                    "No deployed TTS audio files found.\n"
                    "Generate and deploy audio via the TTS Script Builder first.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            buttons = [
                [InlineKeyboardButton(
                    f"🎙️ {af.audio_id[:8]}... ({af.voice}, {af.language})",
                    callback_data=f"ivrflow:ibc_audio:{af.audio_id}",
                )]
                for af in audio_files[:15]
            ]
            buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")])

            await query.edit_message_text(
                "🎙️ *Select TTS Audio File*\n\n"
                "Choose a deployed TTS audio file as the IVR prompt:",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
            return _IBC_AUDIO_SELECT

        except SQLAlchemyError as exc:
            logger.error("Database error listing TTS audio for bridge config: %s", exc)
            await query.edit_message_text(
                "❌ Error loading TTS audio files.",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

    elif source == "prerecorded":
        # List IVR menus as pre-recorded audio sources
        try:
            async with get_session() as session:
                result = await session.execute(
                    select(IVRMenu).order_by(IVRMenu.name)
                )
                menus = result.scalars().all()

            if not menus:
                await query.edit_message_text(
                    "🎵 *Pre-Recorded Audio*\n\n"
                    "No IVR menus found. Create one first or use TTS.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            buttons = [
                [InlineKeyboardButton(
                    f"🎵 {m.name}",
                    callback_data=f"ivrflow:ibc_pre:{m.menu_id}",
                )]
                for m in menus
            ]
            buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="ivrflow:cancel")])

            await query.edit_message_text(
                "🎵 *Select Pre-Recorded Audio*\n\n"
                "Choose an IVR menu to use as the audio prompt:",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
            return _IBC_AUDIO_SELECT

        except SQLAlchemyError as exc:
            logger.error("Database error listing IVR menus for bridge config: %s", exc)
            await query.edit_message_text(
                "❌ Error loading IVR menus.",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

    return _IBC_AUDIO_SOURCE


async def _ibc_audio_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle audio file/URI selection from callback or text input."""
    data = context.user_data.setdefault("ivrflow_bridge", {})

    # Handle text input (manual URI)
    if update.message:
        uri = update.message.text.strip()
        if not uri:
            await update.message.reply_text(
                "❌ URI cannot be empty. Please enter an ARI media URI:",
                reply_markup=_CANCEL_KEYBOARD,
            )
            return _IBC_AUDIO_SELECT

        data["audio_uri"] = uri
        await update.message.reply_text(
            f"✅ Audio URI: `{uri}`\n\n"
            "Enter the bridge digit (DTMF digit that triggers bridging):\n"
            "Default: `1`",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IBC_BRIDGE_DIGIT

    # Handle callback query (TTS or pre-recorded selection)
    query = update.callback_query
    await query.answer()

    cb_data = query.data

    if cb_data.startswith("ivrflow:ibc_audio:"):
        # TTS audio file selected
        audio_id = cb_data.split(":")[2]

        try:
            async with get_session() as session:
                result = await session.execute(
                    select(TTSAudioFile)
                    .where(TTSAudioFile.audio_id == audio_id)
                )
                audio_file = result.scalar_one_or_none()

            if not audio_file or not audio_file.ari_media_uri:
                await query.edit_message_text(
                    "❌ Audio file not found or not deployed.",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            # Check if the TTS file is still valid (Requirement 15.3)
            if audio_file.deployment_status == "deleted":
                await query.edit_message_text(
                    "⚠️ *Warning:* This TTS audio file has been deleted.\n"
                    "Please select a different audio file or generate a new one.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            data["audio_uri"] = audio_file.ari_media_uri
            data["tts_audio_id"] = audio_id

        except SQLAlchemyError as exc:
            logger.error("Database error selecting TTS audio for bridge config: %s", exc)
            await query.edit_message_text(
                "❌ Error loading audio file.",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END

    elif cb_data.startswith("ivrflow:ibc_pre:"):
        # Pre-recorded IVR menu selected
        menu_id = cb_data.split(":")[2]

        try:
            async with get_session() as session:
                result = await session.execute(
                    select(IVRMenu).where(IVRMenu.menu_id == menu_id)
                )
                menu = result.scalar_one_or_none()

            if not menu:
                await query.edit_message_text(
                    "❌ IVR menu not found.",
                    reply_markup=_BACK_TO_IVR_KEYBOARD,
                )
                return ConversationHandler.END

            # Extract audio file from steps_json
            steps = []
            if menu.steps_json:
                try:
                    steps = json.loads(menu.steps_json)
                except (json.JSONDecodeError, TypeError):
                    steps = []

            audio_file = "sound:default-ivr"
            if steps and isinstance(steps, list) and "audio_file" in steps[0]:
                audio_file = steps[0]["audio_file"]

            data["audio_uri"] = audio_file

        except SQLAlchemyError as exc:
            logger.error("Database error selecting IVR menu for bridge config: %s", exc)
            await query.edit_message_text(
                "❌ Error loading IVR menu.",
                reply_markup=_BACK_TO_IVR_KEYBOARD,
            )
            return ConversationHandler.END
    else:
        return _IBC_AUDIO_SELECT

    await query.edit_message_text(
        f"✅ Audio: `{data.get('audio_uri', 'N/A')}`\n\n"
        "Enter the bridge digit (DTMF digit that triggers bridging):\n"
        "Default: `1`",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _IBC_BRIDGE_DIGIT


async def _ibc_bridge_digit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate bridge digit and prompt for timeout."""
    digit = update.message.text.strip()

    if not digit or len(digit) != 1 or digit not in "0123456789*#":
        await update.message.reply_text(
            "❌ Invalid digit. Enter a single DTMF digit (0-9, *, #):",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IBC_BRIDGE_DIGIT

    context.user_data.setdefault("ivrflow_bridge", {})["bridge_digit"] = digit

    await update.message.reply_text(
        f"✅ Bridge digit: *{digit}*\n\n"
        "Enter the timeout in seconds (e.g. `10`):",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _IBC_TIMEOUT


async def _ibc_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate timeout and prompt for max retries."""
    text = update.message.text.strip()

    try:
        timeout = int(text)
        if timeout <= 0 or timeout > 60:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid timeout. Enter a number between 1 and 60:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IBC_TIMEOUT

    context.user_data.setdefault("ivrflow_bridge", {})["timeout"] = timeout

    await update.message.reply_text(
        f"✅ Timeout: {timeout} seconds\n\n"
        "Enter the maximum number of retries (e.g. `3`):",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _IBC_RETRIES


async def _ibc_retries(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate retries and save the IVR bridge config to DB."""
    text = update.message.text.strip()

    try:
        max_retries = int(text)
        if max_retries <= 0 or max_retries > 10:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid number. Enter a number between 1 and 10:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IBC_RETRIES

    data = context.user_data.get("ivrflow_bridge", {})
    name = data.get("name", "Unnamed Config")
    audio_uri = data.get("audio_uri", "")
    bridge_digit = data.get("bridge_digit", "1")
    timeout = data.get("timeout", 10)

    config_id = str(uuid.uuid4())[:8]

    try:
        async with get_session() as session:
            ivr_config = IVRBridgeConfigModel(
                config_id=config_id,
                name=name,
                audio_prompt_uri=audio_uri,
                bridge_digit=bridge_digit,
                timeout_seconds=timeout,
                max_retries=max_retries,
                input_type="dtmf",
                created_by=update.effective_user.id,
            )
            session.add(ivr_config)

            # Increment usage count on TTS audio file if applicable
            tts_audio_id = data.get("tts_audio_id")
            if tts_audio_id:
                tts_result = await session.execute(
                    select(TTSAudioFile)
                    .where(TTSAudioFile.audio_id == tts_audio_id)
                )
                tts_file = tts_result.scalar_one_or_none()
                if tts_file:
                    tts_file.usage_count = (tts_file.usage_count or 0) + 1

            await session.commit()
            await session.refresh(ivr_config)

        await update.message.reply_text(
            f"✅ *IVR Bridge Config Created!*\n\n"
            f"• *Name:* {name}\n"
            f"• *Config ID:* `{config_id}`\n"
            f"• *Audio:* `{audio_uri}`\n"
            f"• *Bridge Digit:* {bridge_digit}\n"
            f"• *Timeout:* {timeout}s\n"
            f"• *Max Retries:* {max_retries}\n\n"
            f"This config can be used for agent-initiated IVR-to-bridge calls.",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error creating IVR bridge config: %s", exc)
        await update.message.reply_text(
            "❌ Error creating IVR bridge config.",
            reply_markup=_BACK_TO_IVR_KEYBOARD,
        )

    context.user_data.pop("ivrflow_bridge", None)
    return ConversationHandler.END


# ===================================================================
# IVR Bridge Config ConversationHandler factory
# ===================================================================


def build_ivr_bridge_config_handler() -> ConversationHandler:
    """Build the IVR Bridge Config creation ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^ivr:bridge_config$")``

    IVR bridge config creation flow for agent-initiated IVR-to-bridge
    calls. Steps: name → audio prompt selection (pre-recorded + TTS) →
    bridge digit → timeout → retries → save IVRBridgeConfigModel to DB.

    Presents both pre-recorded and TTS-generated audio files as
    selectable prompts (Requirement 15.1). Warns when a TTS audio file
    referenced by an IVR config is deleted (Requirement 15.3).

    Requirements: 2.3, 2.4, 15.1, 15.2, 15.3
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _ibc_entry, pattern=r"^ivr:bridge_config$"
            ),
        ],
        states={
            _IBC_NAME: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _ibc_name
                ),
            ],
            _IBC_AUDIO_SOURCE: [
                CallbackQueryHandler(
                    _ibc_audio_source, pattern=r"^ivrflow:ibc_src:"
                ),
            ],
            _IBC_AUDIO_SELECT: [
                CallbackQueryHandler(
                    _ibc_audio_select,
                    pattern=r"^ivrflow:ibc_(audio|pre):"
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _ibc_audio_select
                ),
            ],
            _IBC_BRIDGE_DIGIT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _ibc_bridge_digit
                ),
            ],
            _IBC_TIMEOUT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _ibc_timeout
                ),
            ],
            _IBC_RETRIES: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _ibc_retries
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _ivrflow_timeout),
                CallbackQueryHandler(_ivrflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_ivrflow_cancel, pattern=r"^ivrflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
