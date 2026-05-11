"""
Simple IVR Configuration Flow

Provides an easy-to-use interface for configuring IVR DTMF mappings per campaign.
"""

from __future__ import annotations

import json
import logging
from typing import Dict

from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from bot.database import get_session
from bot.models import Campaign, IVRBridgeConfigModel

logger = logging.getLogger(__name__)

# States
_SELECT_CAMPAIGN = 0
_SELECT_DIGIT = 1
_SELECT_ACTION = 2
_CONFIRM = 3

# Keyboards
_BACK_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="nav:main_menu")],
])

_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("❌ Cancel", callback_data="sivr:cancel")],
])


def _is_super_admin(user_id: int, context) -> bool:
    """Check if user is super admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    return user_id == super_admin_id


# ===================================================================
# Entry: Select Campaign
# ===================================================================

async def _entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - show campaigns."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            "🔒 This feature is restricted to administrators.",
            reply_markup=_BACK_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).order_by(Campaign.id)
            )
            campaigns = result.scalars().all()

        if not campaigns:
            await query.edit_message_text(
                "📋 *Configure Campaign IVR*\n\n"
                "No campaigns found. Create a campaign first.",
                parse_mode="Markdown",
                reply_markup=_BACK_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name}",
                callback_data=f"sivr:campaign:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="sivr:cancel")])

        await query.edit_message_text(
            "📋 *Configure Campaign IVR*\n\n"
            "Select a campaign to configure DTMF mappings:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _SELECT_CAMPAIGN

    except Exception as exc:
        logger.error("Error in simple IVR config entry: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns.",
            reply_markup=_BACK_KEYBOARD,
        )
        return ConversationHandler.END


# ===================================================================
# Select Digit
# ===================================================================

async def _select_campaign(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle campaign selection, show current config and digit options."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _SELECT_CAMPAIGN

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _SELECT_CAMPAIGN

    context.user_data["sivr_campaign_id"] = campaign_id

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

            if not campaign:
                await query.edit_message_text(
                    "❌ Campaign not found.",
                    reply_markup=_BACK_KEYBOARD,
                )
                return ConversationHandler.END

            # Get IVR config if exists
            config = None
            if campaign.ivr_config_id:
                result = await session.execute(
                    select(IVRBridgeConfigModel).where(
                        IVRBridgeConfigModel.config_id == campaign.ivr_config_id
                    )
                )
                config = result.scalar_one_or_none()

        # Show current configuration
        config_text = f"📋 *Campaign: {campaign.name}*\n\n"
        
        if config:
            config_text += f"*Current IVR Configuration:*\n"
            config_text += f"• Bridge Digit: {config.bridge_digit}\n"
            config_text += f"• Timeout: {config.timeout_seconds}s\n"
            config_text += f"• Max Retries: {config.max_retries}\n\n"
            
            if config.additional_mappings_json:
                try:
                    mappings = json.loads(config.additional_mappings_json)
                    config_text += "*Additional DTMF Mappings:*\n"
                    for digit, action in mappings.items():
                        config_text += f"• Press {digit}: {action.get('action_type', 'unknown')}\n"
                    config_text += "\n"
                except:
                    pass
        else:
            config_text += "*No IVR configuration yet*\n\n"

        config_text += "Select a digit to configure:"

        # Digit selection keyboard
        digit_buttons = [
            [
                InlineKeyboardButton("1️⃣", callback_data="sivr:digit:1"),
                InlineKeyboardButton("2️⃣", callback_data="sivr:digit:2"),
                InlineKeyboardButton("3️⃣", callback_data="sivr:digit:3"),
            ],
            [
                InlineKeyboardButton("4️⃣", callback_data="sivr:digit:4"),
                InlineKeyboardButton("5️⃣", callback_data="sivr:digit:5"),
                InlineKeyboardButton("6️⃣", callback_data="sivr:digit:6"),
            ],
            [
                InlineKeyboardButton("7️⃣", callback_data="sivr:digit:7"),
                InlineKeyboardButton("8️⃣", callback_data="sivr:digit:8"),
                InlineKeyboardButton("9️⃣", callback_data="sivr:digit:9"),
            ],
            [
                InlineKeyboardButton("0️⃣", callback_data="sivr:digit:0"),
                InlineKeyboardButton("*️⃣", callback_data="sivr:digit:*"),
                InlineKeyboardButton("#️⃣", callback_data="sivr:digit:#"),
            ],
            [InlineKeyboardButton("✅ Save & Exit", callback_data="sivr:save")],
            [InlineKeyboardButton("❌ Cancel", callback_data="sivr:cancel")],
        ]

        await query.edit_message_text(
            config_text,
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(digit_buttons),
        )
        return _SELECT_DIGIT

    except Exception as exc:
        logger.error("Error selecting campaign: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaign.",
            reply_markup=_BACK_KEYBOARD,
        )
        return ConversationHandler.END


# ===================================================================
# Select Action
# ===================================================================

async def _select_digit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle digit selection, show action options."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _SELECT_DIGIT

    digit = parts[2]
    context.user_data["sivr_digit"] = digit

    # Action selection keyboard
    action_buttons = [
        [InlineKeyboardButton(
            "📞 Transfer to Agent",
            callback_data="sivr:action:transfer_to_agent",
        )],
        [InlineKeyboardButton(
            "📋 Request Callback",
            callback_data="sivr:action:callback",
        )],
        [InlineKeyboardButton(
            "🔁 Replay Prompt",
            callback_data="sivr:action:replay",
        )],
        [InlineKeyboardButton(
            "📵 Hang Up",
            callback_data="sivr:action:hangup",
        )],
        [InlineKeyboardButton(
            "🚫 Opt Out / Do Not Call",
            callback_data="sivr:action:opt_out",
        )],
        [InlineKeyboardButton("🔙 Back", callback_data="sivr:back_to_digits")],
        [InlineKeyboardButton("❌ Cancel", callback_data="sivr:cancel")],
    ]

    await query.edit_message_text(
        f"*Configure Digit: {digit}*\n\n"
        f"What should happen when the caller presses {digit}?",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(action_buttons),
    )
    return _SELECT_ACTION


# ===================================================================
# Confirm and Save
# ===================================================================

async def _select_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle action selection and save configuration."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _SELECT_ACTION

    action = parts[2]
    digit = context.user_data.get("sivr_digit")
    campaign_id = context.user_data.get("sivr_campaign_id")

    if not digit or not campaign_id:
        await query.edit_message_text(
            "❌ Session error. Please start over.",
            reply_markup=_BACK_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

            if not campaign:
                await query.edit_message_text(
                    "❌ Campaign not found.",
                    reply_markup=_BACK_KEYBOARD,
                )
                return ConversationHandler.END

            # Get or create IVR config
            config = None
            if campaign.ivr_config_id:
                result = await session.execute(
                    select(IVRBridgeConfigModel).where(
                        IVRBridgeConfigModel.config_id == campaign.ivr_config_id
                    )
                )
                config = result.scalar_one_or_none()

            if not config:
                # Create new config
                config_id = f"campaign_{campaign_id}_ivr"
                config = IVRBridgeConfigModel(
                    config_id=config_id,
                    name=f"{campaign.name} IVR",
                    audio_prompt_uri=campaign.ivr_prompt_file or "sound:default",
                    bridge_digit="1",
                    timeout_seconds=15,
                    max_retries=3,
                    input_type="dtmf",
                    created_by=update.effective_user.id,
                )
                session.add(config)
                campaign.ivr_config_id = config_id

            # Update mappings
            if digit == config.bridge_digit or digit == "1":
                # This is the main bridge digit
                config.bridge_digit = digit
                action_text = "Transfer to Agent"
            else:
                # Additional mapping
                mappings = {}
                if config.additional_mappings_json:
                    try:
                        mappings = json.loads(config.additional_mappings_json)
                    except:
                        pass

                mappings[digit] = {"action_type": action}
                config.additional_mappings_json = json.dumps(mappings)
                
                action_text = action.replace("_", " ").title()

            await session.commit()

        await query.edit_message_text(
            f"✅ *Configuration Saved!*\n\n"
            f"• Campaign: {campaign.name}\n"
            f"• Digit: {digit}\n"
            f"• Action: {action_text}\n\n"
            f"Configure more digits or save and exit.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("➕ Add Another Digit", callback_data=f"sivr:campaign:{campaign_id}")],
                [InlineKeyboardButton("✅ Done", callback_data="sivr:done")],
            ]),
        )
        return _CONFIRM

    except Exception as exc:
        logger.error("Error saving IVR config: %s", exc)
        await query.edit_message_text(
            "❌ Error saving configuration.",
            reply_markup=_BACK_KEYBOARD,
        )
        return ConversationHandler.END


# ===================================================================
# Handlers
# ===================================================================

async def _cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Cancel handler."""
    query = update.callback_query
    await query.answer()
    
    await query.edit_message_text(
        "❌ IVR configuration cancelled.",
        reply_markup=_BACK_KEYBOARD,
    )
    
    context.user_data.pop("sivr_campaign_id", None)
    context.user_data.pop("sivr_digit", None)
    return ConversationHandler.END


async def _done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Done handler."""
    query = update.callback_query
    await query.answer()
    
    await query.edit_message_text(
        "✅ IVR configuration complete!",
        reply_markup=_BACK_KEYBOARD,
    )
    
    context.user_data.pop("sivr_campaign_id", None)
    context.user_data.pop("sivr_digit", None)
    return ConversationHandler.END


async def _back_to_digits(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Go back to digit selection."""
    query = update.callback_query
    await query.answer()
    
    campaign_id = context.user_data.get("sivr_campaign_id")
    if campaign_id:
        # Simulate campaign selection to go back
        context.user_data["sivr_digit"] = None
        # Create a fake callback query with the right data
        query.data = f"sivr:campaign:{campaign_id}"
        return await _select_campaign(update, context)
    
    # If no campaign, go back to entry
    return await _entry(update, context)


# ===================================================================
# Build Handler
# ===================================================================

def build_simple_ivr_config_handler() -> ConversationHandler:
    """Build the Simple IVR Config ConversationHandler."""
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_entry, pattern=r"^campaign:ivr_config$"),
        ],
        states={
            _SELECT_CAMPAIGN: [
                CallbackQueryHandler(_select_campaign, pattern=r"^sivr:campaign:"),
                CallbackQueryHandler(_cancel, pattern=r"^sivr:cancel$"),
            ],
            _SELECT_DIGIT: [
                CallbackQueryHandler(_select_digit, pattern=r"^sivr:digit:"),
                CallbackQueryHandler(_done, pattern=r"^sivr:save$"),
                CallbackQueryHandler(_cancel, pattern=r"^sivr:cancel$"),
            ],
            _SELECT_ACTION: [
                CallbackQueryHandler(_select_action, pattern=r"^sivr:action:"),
                CallbackQueryHandler(_back_to_digits, pattern=r"^sivr:back_to_digits$"),
                CallbackQueryHandler(_cancel, pattern=r"^sivr:cancel$"),
            ],
            _CONFIRM: [
                CallbackQueryHandler(_select_campaign, pattern=r"^sivr:campaign:"),
                CallbackQueryHandler(_done, pattern=r"^sivr:done$"),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cancel, pattern=r"^sivr:cancel$"),
        ],
        name="simple_ivr_config",
        persistent=False,
    )
