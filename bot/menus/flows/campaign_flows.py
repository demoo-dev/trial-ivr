"""Campaign management conversation flows.

Provides ConversationHandler factories for:
- New Campaign              (``build_new_campaign_handler``)
- Campaign Status           (``build_campaign_status_handler``)
- Start Campaign            (``build_start_campaign_handler``)
- Pause Campaign            (``build_pause_campaign_handler``)
- Stop Campaign             (``build_stop_campaign_handler``)
- Import Leads              (``build_import_leads_handler``)
- Agent Assignment          (``build_campaign_agent_assignment_handler``)
- Callback Configuration    (``build_campaign_callback_config_handler``)
- Concurrency Settings      (``build_campaign_concurrency_handler``)
- Callback Queue            (``build_callback_queue_handler``)
- My Campaigns              (``build_my_campaigns_handler``)
- Campaign Reassignment     (``build_campaign_reassignment_handler``)

Each flow follows the same patterns established in *self_service_flows.py*
and *admin_setup.py*:
1. Entry: Super_Admin presses the corresponding Campaign Management button
2. Access check: verify Super_Admin status
3. Prompt: bot shows inline-keyboard options or text input
4. Validate / save via Campaign model and Press1_Dialer / LeadManager
5. Confirm: success message with "🔙 Back" button

Requirements: 7.4, 7.5, 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 18.1,
              17.1, 17.5, 24.2, 24.5, 24.6, 24.7, 24.9, 24.10,
              26.1, 26.2, 26.3, 26.4, 26.5, 26.6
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
from bot.dialer.lead_manager import LeadManager
from bot.models import Agent, Campaign, Lead, IVRBridgeConfigModel, TTSAudioFile
from bot.tts.script_builder import BUILTIN_TEMPLATES, ScriptTemplate
from bot.utils.validators import validate_phone_number

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Shared keyboard helpers
# ---------------------------------------------------------------------------

_BACK_TO_CAMPAIGNS_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Campaigns", callback_data="admin:campaigns")],
])

_BACK_TO_MAIN_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="nav:main_menu")],
])

_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")],
])


# Available trunks — same as route_flows.py / admin_setup.py
TRUNK_OPTIONS = {
    "main-trunk": "🟢 Main",
    "red-trunk": "🔴 Red",
    "black-trunk": "⚫ Black",
    "gold-trunk": "🟡 Gold",
}


# ---------------------------------------------------------------------------
# Prebuilt IVR script templates for campaigns (Requirement 24.9, 24.10)
# ---------------------------------------------------------------------------

PREBUILT_CAMPAIGN_IVR_TEMPLATES: list[ScriptTemplate] = [
    ScriptTemplate(
        template_id="campaign-appointment-reminder",
        name="Appointment Reminder",
        text=(
            "Hello, this is a reminder from [company_name] about your "
            "upcoming appointment on [appointment_date]. "
            "Press 1 to confirm your appointment, or press 2 to request "
            "a callback to reschedule."
        ),
        category="campaign",
        placeholders=["company_name", "appointment_date"],
    ),
    ScriptTemplate(
        template_id="campaign-payment-notification",
        name="Payment Notification",
        text=(
            "Hello, this is [company_name] calling regarding your account. "
            "You have an outstanding balance of [amount]. "
            "Press 1 to speak with a representative, or press 2 to "
            "request a callback at a more convenient time."
        ),
        category="campaign",
        placeholders=["company_name", "amount"],
    ),
    ScriptTemplate(
        template_id="campaign-survey-invitation",
        name="Survey Invitation",
        text=(
            "Hello, this is [company_name]. We value your feedback and "
            "would like to invite you to a brief survey about your recent "
            "experience. Press 1 to participate now, or press 2 to "
            "opt out. This survey takes approximately [duration] minutes."
        ),
        category="campaign",
        placeholders=["company_name", "duration"],
    ),
    ScriptTemplate(
        template_id="campaign-service-callback",
        name="Service Callback",
        text=(
            "Hello, this is [company_name] returning your call. "
            "We are following up on your recent service request. "
            "Press 1 to connect with an agent now, or press 2 to "
            "schedule a callback for later."
        ),
        category="campaign",
        placeholders=["company_name"],
    ),
    ScriptTemplate(
        template_id="campaign-promotional-offer",
        name="Promotional Offer",
        text=(
            "Hello, this is [company_name] with an exclusive offer "
            "just for you. For a limited time, enjoy [offer_details]. "
            "Press 1 to speak with a representative and learn more, "
            "or press 2 to opt out of future calls."
        ),
        category="campaign",
        placeholders=["company_name", "offer_details"],
    ),
]


# ===================================================================
# Helper: super-admin check
# ===================================================================

def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    return user_id == super_admin_id


def _restriction_message() -> str:
    """Standard restriction message for non-admin users."""
    return "🔒 This feature is restricted to administrators."


# ===================================================================
# 1. New Campaign flow
# ===================================================================

# States
_NC_NAME = 0
_NC_TRUNK = 1
_NC_CID = 2
_NC_PROMPT = 3


def _build_trunk_keyboard() -> InlineKeyboardMarkup:
    """Build keyboard for campaign trunk selection."""
    buttons = [
        InlineKeyboardButton(
            label, callback_data=f"cflow:trunk:{trunk_id}"
        )
        for trunk_id, label in TRUNK_OPTIONS.items()
    ]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])
    return InlineKeyboardMarkup(rows)


async def _new_campaign_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for campaign name."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["cflow_new"] = {}

    await query.edit_message_text(
        "📋 *New Campaign*\n\n"
        "Please enter a name for the new campaign:",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _NC_NAME


async def _new_campaign_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and store campaign name, advance to trunk selection."""
    campaign_name = update.message.text.strip()

    if not campaign_name:
        await update.message.reply_text(
            "❌ Campaign name cannot be empty. Please enter a name:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _NC_NAME

    if len(campaign_name) > 100:
        await update.message.reply_text(
            f"❌ Campaign name too long ({len(campaign_name)} chars, max 100).\n"
            "Please enter a shorter name:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _NC_NAME

    context.user_data.setdefault("cflow_new", {})["name"] = campaign_name

    await update.message.reply_text(
        f"✅ Campaign name: *{campaign_name}*\n\n"
        "Select the trunk for this campaign:",
        parse_mode="Markdown",
        reply_markup=_build_trunk_keyboard(),
    )
    return _NC_TRUNK


async def _new_campaign_trunk(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle campaign trunk selection, advance to caller ID."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        await query.edit_message_text(
            "❌ Invalid selection. Please try again.",
            reply_markup=_build_trunk_keyboard(),
        )
        return _NC_TRUNK

    trunk_id = parts[2]
    if trunk_id not in TRUNK_OPTIONS:
        await query.edit_message_text(
            "❌ Invalid trunk. Please select one of the options below.",
            reply_markup=_build_trunk_keyboard(),
        )
        return _NC_TRUNK

    context.user_data.setdefault("cflow_new", {})["trunk"] = trunk_id

    trunk_label = TRUNK_OPTIONS[trunk_id]
    await query.edit_message_text(
        f"✅ Trunk: *{trunk_label}*\n\n"
        "Please enter the caller ID for this campaign (E.164 format):\n"
        "Example: `+1234567890`",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _NC_CID


async def _new_campaign_cid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and store campaign caller ID, advance to audio prompt."""
    caller_id = update.message.text.strip()

    if not validate_phone_number(caller_id):
        await update.message.reply_text(
            "❌ Invalid caller ID format.\n\n"
            "Must be a valid phone number in E.164 format:\n"
            "Example: `+1234567890`",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _NC_CID

    context.user_data.setdefault("cflow_new", {})["caller_id"] = caller_id

    await update.message.reply_text(
        f"✅ Caller ID: `{caller_id}`\n\n"
        "Please enter the audio prompt file path for this campaign:\n"
        "Example: `prompts/welcome.wav`",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _NC_PROMPT


async def _new_campaign_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Store audio prompt path and create the campaign."""
    prompt_path = update.message.text.strip()

    if not prompt_path:
        await update.message.reply_text(
            "❌ Audio prompt path cannot be empty. Please enter a file path:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _NC_PROMPT

    data = context.user_data.get("cflow_new", {})
    name = data.get("name", "Unnamed Campaign")
    trunk = data.get("trunk")
    caller_id = data.get("caller_id")

    try:
        async with get_session() as session:
            campaign = Campaign(
                name=name,
                trunk=trunk,
                caller_id=caller_id,
                ivr_prompt_file=prompt_path,
                created_by=update.effective_user.id,
                status="idle",
            )
            session.add(campaign)
            await session.commit()
            await session.refresh(campaign)

        trunk_label = TRUNK_OPTIONS.get(trunk, trunk or "N/A")
        await update.message.reply_text(
            f"✅ *Campaign Created!*\n\n"
            f"• *ID:* {campaign.id}\n"
            f"• *Name:* {name}\n"
            f"• *Trunk:* {trunk_label}\n"
            f"• *Caller ID:* `{caller_id}`\n"
            f"• *Audio Prompt:* `{prompt_path}`\n"
            f"• *Status:* idle",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
    except SQLAlchemyError as exc:
        logger.error("Database error in new_campaign flow: %s", exc)
        await update.message.reply_text(
            "❌ Error creating campaign. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    context.user_data.pop("cflow_new", None)
    return ConversationHandler.END


# ===================================================================
# 2. Campaign Status flow
# ===================================================================

_CS_SELECT = 0


async def _campaign_status_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and list campaigns."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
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
                "📊 *Campaign Status*\n\n"
                "No campaigns found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name} ({c.status})",
                callback_data=f"cflow:cstatus:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            "📊 *Campaign Status*\n\n"
            "Select a campaign to view its status:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _CS_SELECT

    except SQLAlchemyError as exc:
        logger.error("Database error in campaign_status flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _campaign_status_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Display detailed status for the selected campaign."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _CS_SELECT

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _CS_SELECT

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

            if not campaign:
                await query.edit_message_text(
                    "❌ Campaign not found.",
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            # Get lead counts by disposition
            from sqlalchemy import func
            lead_result = await session.execute(
                select(Lead.disposition, func.count(Lead.id))
                .where(Lead.campaign_id == campaign_id)
                .group_by(Lead.disposition)
            )
            disposition_counts = {
                disp or "pending": count
                for disp, count in lead_result.all()
            }

            # Get total lead count
            total_result = await session.execute(
                select(func.count(Lead.id))
                .where(Lead.campaign_id == campaign_id)
            )
            total_leads = total_result.scalar() or 0

        # Format disposition breakdown
        disp_lines = []
        for disp, count in sorted(disposition_counts.items()):
            disp_lines.append(f"  • {disp}: {count}")
        disp_text = "\n".join(disp_lines) if disp_lines else "  No leads"

        trunk_label = TRUNK_OPTIONS.get(campaign.trunk, campaign.trunk or "N/A")

        await query.edit_message_text(
            f"📊 *Campaign Status — #{campaign.id}*\n\n"
            f"• *Name:* {campaign.name}\n"
            f"• *Status:* {campaign.status}\n"
            f"• *Trunk:* {trunk_label}\n"
            f"• *Caller ID:* `{campaign.caller_id or 'N/A'}`\n"
            f"• *Audio Prompt:* `{campaign.ivr_prompt_file or 'N/A'}`\n\n"
            f"📎 *Leads:* {total_leads} total\n"
            f"{disp_text}",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
    except SQLAlchemyError as exc:
        logger.error("Database error in campaign_status display: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaign status. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    return ConversationHandler.END


# ===================================================================
# 3. Start Campaign flow
# ===================================================================

_SC_SELECT = 0


async def _start_campaign_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and list idle/paused campaigns."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign)
                .where(Campaign.status.in_(["idle", "paused"]))
                .order_by(Campaign.id)
            )
            campaigns = result.scalars().all()

        if not campaigns:
            await query.edit_message_text(
                "▶️ *Start Campaign*\n\n"
                "No campaigns available to start.\n"
                "Only idle or paused campaigns can be started.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name} ({c.status})",
                callback_data=f"cflow:startc:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            "▶️ *Start Campaign*\n\n"
            "Select a campaign to start:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _SC_SELECT

    except SQLAlchemyError as exc:
        logger.error("Database error in start_campaign flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _start_campaign_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Start the selected campaign via Press1_Dialer."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _SC_SELECT

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _SC_SELECT

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

            if not campaign:
                await query.edit_message_text(
                    "❌ Campaign not found.",
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            if campaign.status not in ("idle", "paused"):
                await query.edit_message_text(
                    f"❌ Campaign #{campaign.id} is currently *{campaign.status}* "
                    f"and cannot be started.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            # Snapshot values before leaving session
            c_trunk = campaign.trunk or "main-trunk"
            c_caller_id = campaign.caller_id or ""
            c_name = campaign.name
            c_assigned_agent_id = campaign.assigned_agent_telegram_id or 0
            c_assigned_agent_phone = None
            c_callback_message = campaign.callback_message or None
            c_max_concurrent = campaign.max_concurrent or 10
            c_calls_per_second = campaign.calls_per_second or 5
            c_lead_batch_size = campaign.lead_batch_size or 500
            c_ivr_config = None
            if c_assigned_agent_id:
                agent_result = await session.execute(
                    select(Agent).where(
                        Agent.telegram_id == c_assigned_agent_id,
                        Agent.is_authorized == True,
                    )
                )
                assigned_agent = agent_result.scalar_one_or_none()
                c_assigned_agent_phone = (
                    assigned_agent.phone_number if assigned_agent else None
                )
            if campaign.ivr_config_id:
                cfg_result = await session.execute(
                    select(IVRBridgeConfigModel).where(
                        IVRBridgeConfigModel.config_id == campaign.ivr_config_id
                    )
                )
                c_ivr_config = cfg_result.scalar_one_or_none()

            # Update status in DB
            campaign.status = "running"
            await session.commit()

    except SQLAlchemyError as exc:
        logger.error("Database error in start_campaign: %s", exc)
        await query.edit_message_text(
            "❌ Error starting campaign. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    # Start via Press1_Dialer
    press1_dialer = context.bot_data.get("press1_dialer")
    if press1_dialer:
        try:
            await press1_dialer.start_campaign(
                campaign_id=campaign_id,
                trunk=c_trunk,
                caller_id=c_caller_id,
                assigned_agent_telegram_id=c_assigned_agent_id,
                assigned_agent_phone=c_assigned_agent_phone,
                ivr_config=c_ivr_config,
                callback_message=c_callback_message
                or "Thank you for your interest. An agent will call you back shortly.",
                max_concurrent=c_max_concurrent,
                calls_per_second=float(c_calls_per_second),
                lead_batch_size=c_lead_batch_size,
            )
        except Exception as exc:
            logger.error("Error starting campaign via Press1_Dialer: %s", exc)
            await query.edit_message_text(
                "❌ Error starting campaign dialer. Please try again later.",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

    await query.edit_message_text(
        f"▶️ *Campaign Started!*\n\n"
        f"• *ID:* {campaign_id}\n"
        f"• *Name:* {c_name}\n"
        f"• *Status:* running",
        parse_mode="Markdown",
        reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# 4. Pause Campaign flow
# ===================================================================

_PC_SELECT = 0


async def _pause_campaign_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and list running campaigns."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign)
                .where(Campaign.status == "running")
                .order_by(Campaign.id)
            )
            campaigns = result.scalars().all()

        if not campaigns:
            await query.edit_message_text(
                "⏸️ *Pause Campaign*\n\n"
                "No running campaigns to pause.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name}",
                callback_data=f"cflow:pausec:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            "⏸️ *Pause Campaign*\n\n"
            "Select a running campaign to pause:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _PC_SELECT

    except SQLAlchemyError as exc:
        logger.error("Database error in pause_campaign flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _pause_campaign_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Pause the selected campaign via Press1_Dialer."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _PC_SELECT

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _PC_SELECT

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

            if not campaign:
                await query.edit_message_text(
                    "❌ Campaign not found.",
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            if campaign.status != "running":
                await query.edit_message_text(
                    f"❌ Campaign #{campaign.id} is currently *{campaign.status}* "
                    f"and cannot be paused.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            c_name = campaign.name

            # Update status in DB
            campaign.status = "paused"
            await session.commit()

    except SQLAlchemyError as exc:
        logger.error("Database error in pause_campaign: %s", exc)
        await query.edit_message_text(
            "❌ Error pausing campaign. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    # Pause via Press1_Dialer
    press1_dialer = context.bot_data.get("press1_dialer")
    if press1_dialer:
        try:
            await press1_dialer.pause_campaign(campaign_id)
        except Exception as exc:
            logger.error("Error pausing campaign via Press1_Dialer: %s", exc)

    await query.edit_message_text(
        f"⏸️ *Campaign Paused!*\n\n"
        f"• *ID:* {campaign_id}\n"
        f"• *Name:* {c_name}\n"
        f"• *Status:* paused",
        parse_mode="Markdown",
        reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# 5. Stop Campaign flow
# ===================================================================

_STC_SELECT = 0


async def _stop_campaign_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and list running/paused campaigns."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign)
                .where(Campaign.status.in_(["running", "paused"]))
                .order_by(Campaign.id)
            )
            campaigns = result.scalars().all()

        if not campaigns:
            await query.edit_message_text(
                "⏹️ *Stop Campaign*\n\n"
                "No running or paused campaigns to stop.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name} ({c.status})",
                callback_data=f"cflow:stopc:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            "⏹️ *Stop Campaign*\n\n"
            "Select a campaign to stop:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _STC_SELECT

    except SQLAlchemyError as exc:
        logger.error("Database error in stop_campaign flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _stop_campaign_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Stop the selected campaign via Press1_Dialer."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _STC_SELECT

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _STC_SELECT

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

            if not campaign:
                await query.edit_message_text(
                    "❌ Campaign not found.",
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            if campaign.status not in ("running", "paused"):
                await query.edit_message_text(
                    f"❌ Campaign #{campaign.id} is currently *{campaign.status}* "
                    f"and cannot be stopped.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            c_name = campaign.name

            # Update status in DB
            campaign.status = "stopped"
            await session.commit()

    except SQLAlchemyError as exc:
        logger.error("Database error in stop_campaign: %s", exc)
        await query.edit_message_text(
            "❌ Error stopping campaign. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    # Stop via Press1_Dialer
    press1_dialer = context.bot_data.get("press1_dialer")
    if press1_dialer:
        try:
            await press1_dialer.stop_campaign(campaign_id)
        except Exception as exc:
            logger.error("Error stopping campaign via Press1_Dialer: %s", exc)

    await query.edit_message_text(
        f"⏹️ *Campaign Stopped!*\n\n"
        f"• *ID:* {campaign_id}\n"
        f"• *Name:* {c_name}\n"
        f"• *Status:* stopped",
        parse_mode="Markdown",
        reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# 6. Import Leads flow
# ===================================================================

_IL_SELECT_CAMPAIGN = 0
_IL_UPLOAD_CSV = 1


async def _import_leads_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and list campaigns for lead import."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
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
                "📎 *Import Leads*\n\n"
                "No campaigns found. Please create a campaign first.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name} ({c.status})",
                callback_data=f"cflow:importc:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            "📎 *Import Leads*\n\n"
            "Select a campaign to import leads into:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _IL_SELECT_CAMPAIGN

    except SQLAlchemyError as exc:
        logger.error("Database error in import_leads flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _import_leads_select_campaign(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Handle campaign selection, prompt for CSV upload."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _IL_SELECT_CAMPAIGN

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _IL_SELECT_CAMPAIGN

    # Verify campaign exists
    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

            if not campaign:
                await query.edit_message_text(
                    "❌ Campaign not found.",
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            c_name = campaign.name

    except SQLAlchemyError as exc:
        logger.error("Database error in import_leads campaign select: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaign. Please try again later.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["cflow_import_campaign_id"] = campaign_id

    await query.edit_message_text(
        f"📎 *Import Leads — #{campaign_id} {c_name}*\n\n"
        "Please upload a CSV file with your lead list.\n\n"
        "Accepted phone columns: `phone_number`, `phone`, `number`, "
        "`mobile`, or `cell`.\n"
        "US 10/11-digit numbers are accepted and normalized. "
        "An optional `name` column is also supported.\n\n"
        "Example CSV:\n"
        "```\n"
        "phone_number,name\n"
        "+15551234567,John Doe\n"
        "5559876543,Jane Smith\n"
        "```",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _IL_UPLOAD_CSV


async def _import_leads_receive_csv(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Handle CSV document upload and import leads."""
    document = update.message.document

    if document is None:
        await update.message.reply_text(
            "❌ Please upload a CSV file.\n\n"
            "The file must contain a `phone_number` column.",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IL_UPLOAD_CSV

    # Validate file type
    file_name = document.file_name or ""
    if not file_name.lower().endswith(".csv"):
        await update.message.reply_text(
            "❌ Invalid file type. Please upload a `.csv` file.",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IL_UPLOAD_CSV

    campaign_id = context.user_data.get("cflow_import_campaign_id")
    if campaign_id is None:
        await update.message.reply_text(
            "❌ No campaign selected. Please restart the import flow.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        # Download the file
        file = await document.get_file()
        file_bytes = await file.download_as_bytearray()
        file_content = file_bytes.decode("utf-8")

        # Import via LeadManager
        lead_manager = context.bot_data.get("lead_manager")
        if lead_manager is None:
            lead_manager = LeadManager()

        summary = await lead_manager.import_csv(campaign_id, file_content)

        await update.message.reply_text(
            f"✅ *Leads Imported!*\n\n"
            f"• *Campaign:* #{campaign_id}\n"
            f"• *Imported:* {summary.imported}\n"
            f"• *Rejected:* {summary.rejected} (missing/invalid phone)\n"
            f"• *Duplicates:* {summary.duplicates}\n\n"
            "Pending leads are ready for the next campaign start.",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    except UnicodeDecodeError:
        await update.message.reply_text(
            "❌ Could not read the CSV file. Please ensure it is UTF-8 encoded.",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IL_UPLOAD_CSV
    except Exception as exc:
        logger.error("Error importing CSV in import_leads flow: %s", exc)
        await update.message.reply_text(
            "❌ Error importing leads. Please try again.",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _IL_UPLOAD_CSV

    context.user_data.pop("cflow_import_campaign_id", None)
    return ConversationHandler.END


# ===================================================================
# Shared fallback handlers
# ===================================================================

async def _cflow_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Cancel button — return to Campaign Management menu."""
    query = update.callback_query
    await query.answer()

    # Clean up any campaign flow state
    context.user_data.pop("cflow_new", None)
    context.user_data.pop("cflow_import_campaign_id", None)

    await query.edit_message_text(
        "❌ Cancelled. No changes were made.",
        reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# Shared timeout handler
# ===================================================================

async def _cflow_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for campaign flows."""
    context.user_data.pop("cflow_new", None)
    context.user_data.pop("cflow_import_campaign_id", None)
    context.user_data.pop("flow_state", None)

    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Campaign flow timed out due to inactivity.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# ConversationHandler factories
# ===================================================================

def build_new_campaign_handler() -> ConversationHandler:
    """Build the New Campaign ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:new$")``

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_new_campaign_entry, pattern=r"^campaign:new$"),
        ],
        states={
            _NC_NAME: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _new_campaign_name
                ),
            ],
            _NC_TRUNK: [
                CallbackQueryHandler(
                    _new_campaign_trunk, pattern=r"^cflow:trunk:"
                ),
            ],
            _NC_CID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _new_campaign_cid
                ),
            ],
            _NC_PROMPT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _new_campaign_prompt
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_campaign_status_handler() -> ConversationHandler:
    """Build the Campaign Status ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:status$")``

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _campaign_status_entry, pattern=r"^campaign:status$"
            ),
        ],
        states={
            _CS_SELECT: [
                CallbackQueryHandler(
                    _campaign_status_select, pattern=r"^cflow:cstatus:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_start_campaign_handler() -> ConversationHandler:
    """Build the Start Campaign ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:start$")``

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _start_campaign_entry, pattern=r"^campaign:start$"
            ),
        ],
        states={
            _SC_SELECT: [
                CallbackQueryHandler(
                    _start_campaign_select, pattern=r"^cflow:startc:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_pause_campaign_handler() -> ConversationHandler:
    """Build the Pause Campaign ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:pause$")``

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _pause_campaign_entry, pattern=r"^campaign:pause$"
            ),
        ],
        states={
            _PC_SELECT: [
                CallbackQueryHandler(
                    _pause_campaign_select, pattern=r"^cflow:pausec:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_stop_campaign_handler() -> ConversationHandler:
    """Build the Stop Campaign ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:stop$")``

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _stop_campaign_entry, pattern=r"^campaign:stop$"
            ),
        ],
        states={
            _STC_SELECT: [
                CallbackQueryHandler(
                    _stop_campaign_select, pattern=r"^cflow:stopc:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_import_leads_handler() -> ConversationHandler:
    """Build the Import Leads ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:import$")``

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _import_leads_entry, pattern=r"^campaign:import$"
            ),
        ],
        states={
            _IL_SELECT_CAMPAIGN: [
                CallbackQueryHandler(
                    _import_leads_select_campaign, pattern=r"^cflow:importc:"
                ),
            ],
            _IL_UPLOAD_CSV: [
                MessageHandler(
                    filters.Document.ALL, _import_leads_receive_csv
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


# ===================================================================
# 7. Agent Assignment flow (Requirement 24.7, 26.1, 26.2)
# ===================================================================

_AA_SELECT_CAMPAIGN = 0
_AA_SELECT_AGENT = 1


async def _agent_assignment_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - verify Super_Admin and list campaigns for agent assignment."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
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
                "👤 *Agent Assignment*\n\nNo campaigns found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name} ({c.status})",
                callback_data=f"cflow:aa_camp:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            "👤 *Agent Assignment*\n\n"
            "Select a campaign to assign an agent:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _AA_SELECT_CAMPAIGN

    except SQLAlchemyError as exc:
        logger.error("Database error in agent_assignment flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _agent_assignment_select_agent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle campaign selection and show list of authorized agents."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _AA_SELECT_CAMPAIGN

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _AA_SELECT_CAMPAIGN

    context.user_data["cflow_aa_campaign_id"] = campaign_id

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.is_authorized == True).order_by(Agent.username)
            )
            agents = result.scalars().all()

        if not agents:
            await query.edit_message_text(
                "👤 *Agent Assignment*\n\nNo authorized agents found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"👤 {a.username or a.telegram_id}",
                callback_data=f"cflow:aa_agent:{a.telegram_id}",
            )]
            for a in agents
        ]
        buttons.append([InlineKeyboardButton(
            "🚫 Unassign Agent", callback_data="cflow:aa_agent:0",
        )])
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            f"👤 *Agent Assignment — Campaign #{campaign_id}*\n\n"
            "Select an agent to assign to this campaign:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _AA_SELECT_AGENT

    except SQLAlchemyError as exc:
        logger.error("Database error in agent_assignment agent list: %s", exc)
        await query.edit_message_text(
            "❌ Error loading agents.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _agent_assignment_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Assign the selected agent to the campaign."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _AA_SELECT_AGENT

    try:
        agent_telegram_id = int(parts[2])
    except (ValueError, IndexError):
        return _AA_SELECT_AGENT

    campaign_id = context.user_data.get("cflow_aa_campaign_id")
    if campaign_id is None:
        await query.edit_message_text(
            "❌ Session error. Please start over.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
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
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            old_agent_id = campaign.assigned_agent_telegram_id
            campaign.assigned_agent_telegram_id = agent_telegram_id if agent_telegram_id != 0 else None
            await session.commit()

        if agent_telegram_id == 0:
            await query.edit_message_text(
                f"✅ *Agent Unassigned*\n\n"
                f"Campaign #{campaign_id} no longer has an assigned agent.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
        else:
            await query.edit_message_text(
                f"✅ *Agent Assigned!*\n\n"
                f"• *Campaign:* #{campaign_id}\n"
                f"• *Agent:* `{agent_telegram_id}`",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )

            # Notify the new agent
            try:
                await context.bot.send_message(
                    chat_id=agent_telegram_id,
                    text=f"📋 You have been assigned to campaign #{campaign_id}.",
                )
            except Exception:
                logger.warning("Could not notify new agent %d", agent_telegram_id)

            # Notify the old agent if different
            if old_agent_id and old_agent_id != agent_telegram_id:
                try:
                    await context.bot.send_message(
                        chat_id=old_agent_id,
                        text=f"📋 You have been unassigned from campaign #{campaign_id}.",
                    )
                except Exception:
                    logger.warning("Could not notify old agent %d", old_agent_id)

    except SQLAlchemyError as exc:
        logger.error("Database error in agent_assignment confirm: %s", exc)
        await query.edit_message_text(
            "❌ Error assigning agent.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    context.user_data.pop("cflow_aa_campaign_id", None)
    return ConversationHandler.END


# ===================================================================
# 8. Callback Message Configuration flow (Requirement 24.2, 24.5)
# ===================================================================

_CB_SELECT_CAMPAIGN = 0
_CB_MESSAGE = 1


async def _callback_config_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - verify Super_Admin and list campaigns for callback config."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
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
                "📞 *Callback Configuration*\n\nNo campaigns found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name}",
                callback_data=f"cflow:cb_camp:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            "📞 *Callback Configuration*\n\n"
            "Select a campaign to configure the callback message:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _CB_SELECT_CAMPAIGN

    except SQLAlchemyError as exc:
        logger.error("Database error in callback_config flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _callback_config_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle campaign selection and prompt for callback message text."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _CB_SELECT_CAMPAIGN

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _CB_SELECT_CAMPAIGN

    context.user_data["cflow_cb_campaign_id"] = campaign_id

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()
            current_msg = campaign.callback_message if campaign else None
    except SQLAlchemyError:
        current_msg = None

    current_display = f"\n\nCurrent message:\n_{current_msg}_" if current_msg else ""

    await query.edit_message_text(
        f"📞 *Callback Configuration — Campaign #{campaign_id}*{current_display}\n\n"
        "Enter the callback message that leads will hear when the agent is busy:\n\n"
        "Example: _Thank you for your interest. An agent will call you back shortly._",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _CB_MESSAGE


async def _callback_config_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Save the callback message to the campaign."""
    message_text = update.message.text.strip()

    if not message_text:
        await update.message.reply_text(
            "❌ Callback message cannot be empty. Please enter a message:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CB_MESSAGE

    if len(message_text) > 500:
        await update.message.reply_text(
            f"❌ Message too long ({len(message_text)} chars, max 500).\n"
            "Please enter a shorter message:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CB_MESSAGE

    campaign_id = context.user_data.get("cflow_cb_campaign_id")
    if campaign_id is None:
        await update.message.reply_text(
            "❌ Session error. Please start over.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

            if not campaign:
                await update.message.reply_text(
                    "❌ Campaign not found.",
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            campaign.callback_message = message_text
            await session.commit()

        await update.message.reply_text(
            f"✅ *Callback Message Updated!*\n\n"
            f"• *Campaign:* #{campaign_id}\n"
            f"• *Message:* _{message_text}_",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in callback_config save: %s", exc)
        await update.message.reply_text(
            "❌ Error saving callback message.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    context.user_data.pop("cflow_cb_campaign_id", None)
    return ConversationHandler.END


# ===================================================================
# 9. Concurrency Settings flow (Requirement 17.1, 17.5)
# ===================================================================

_CC_SELECT_CAMPAIGN = 0
_CC_MAX_CONCURRENT = 1
_CC_CALLS_PER_SECOND = 2


async def _concurrency_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - verify Super_Admin and list campaigns for concurrency config."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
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
                "⚙️ *Concurrency Settings*\n\nNo campaigns found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name} (max={c.max_concurrent}, cps={c.calls_per_second})",
                callback_data=f"cflow:cc_camp:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            "⚙️ *Concurrency Settings*\n\n"
            "Select a campaign to configure concurrency:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _CC_SELECT_CAMPAIGN

    except SQLAlchemyError as exc:
        logger.error("Database error in concurrency flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _concurrency_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle campaign selection and prompt for max concurrent calls."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _CC_SELECT_CAMPAIGN

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _CC_SELECT_CAMPAIGN

    context.user_data["cflow_cc_campaign_id"] = campaign_id

    await query.edit_message_text(
        f"⚙️ *Concurrency — Campaign #{campaign_id}*\n\n"
        "Enter the maximum number of concurrent calls (1-50):\n"
        "Default: `10`",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _CC_MAX_CONCURRENT


async def _concurrency_max(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate max concurrent and prompt for calls per second."""
    text = update.message.text.strip()

    try:
        max_concurrent = int(text)
        if max_concurrent < 1 or max_concurrent > 50:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid value. Please enter a number between 1 and 50:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CC_MAX_CONCURRENT

    context.user_data["cflow_cc_max"] = max_concurrent

    await update.message.reply_text(
        f"✅ Max concurrent: *{max_concurrent}*\n\n"
        "Enter the calls per second rate (1-20):\n"
        "Default: `5`",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _CC_CALLS_PER_SECOND


async def _concurrency_cps(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate calls per second and save both settings."""
    text = update.message.text.strip()

    try:
        cps = int(text)
        if cps < 1 or cps > 20:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid value. Please enter a number between 1 and 20:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _CC_CALLS_PER_SECOND

    campaign_id = context.user_data.get("cflow_cc_campaign_id")
    max_concurrent = context.user_data.get("cflow_cc_max", 10)

    if campaign_id is None:
        await update.message.reply_text(
            "❌ Session error. Please start over.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

            if not campaign:
                await update.message.reply_text(
                    "❌ Campaign not found.",
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            campaign.max_concurrent = max_concurrent
            campaign.calls_per_second = cps
            await session.commit()

        await update.message.reply_text(
            f"✅ *Concurrency Settings Updated!*\n\n"
            f"• *Campaign:* #{campaign_id}\n"
            f"• *Max Concurrent:* {max_concurrent}\n"
            f"• *Calls/Second:* {cps}",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in concurrency save: %s", exc)
        await update.message.reply_text(
            "❌ Error saving concurrency settings.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    context.user_data.pop("cflow_cc_campaign_id", None)
    context.user_data.pop("cflow_cc_max", None)
    return ConversationHandler.END


# ===================================================================
# 10. Callback Queue flow (Requirement 24.5, 24.6)
# ===================================================================

_CQ_SELECT_CAMPAIGN = 0
_CQ_VIEW = 1


async def _callback_queue_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - list campaigns assigned to the agent for callback queue."""
    query = update.callback_query
    await query.answer()

    user_id = update.effective_user.id
    is_admin = _is_super_admin(user_id, context)

    try:
        async with get_session() as session:
            if is_admin:
                result = await session.execute(
                    select(Campaign).order_by(Campaign.id)
                )
            else:
                result = await session.execute(
                    select(Campaign)
                    .where(Campaign.assigned_agent_telegram_id == user_id)
                    .order_by(Campaign.id)
                )
            campaigns = result.scalars().all()

        if not campaigns:
            await query.edit_message_text(
                "📞 *Callback Queue*\n\nNo campaigns found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name}",
                callback_data=f"cflow:cq_camp:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            "📞 *Callback Queue*\n\n"
            "Select a campaign to view callback requests:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _CQ_SELECT_CAMPAIGN

    except SQLAlchemyError as exc:
        logger.error("Database error in callback_queue flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _callback_queue_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Display callback queue for the selected campaign."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _CQ_SELECT_CAMPAIGN

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _CQ_SELECT_CAMPAIGN

    try:
        lead_manager = context.bot_data.get("lead_manager")
        if lead_manager is None:
            lead_manager = LeadManager()

        callback_leads = await lead_manager.get_callback_queue(campaign_id)

        if not callback_leads:
            await query.edit_message_text(
                f"📞 *Callback Queue — Campaign #{campaign_id}*\n\n"
                "No callback requests pending.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        lines = []
        for i, lead in enumerate(callback_leads[:20], 1):
            name_part = f" ({lead.name})" if lead.name else ""
            ts_part = ""
            if lead.callback_requested_at:
                ts_part = f" — {lead.callback_requested_at.strftime('%H:%M')}"
            lines.append(f"{i}. `{lead.phone_number}`{name_part}{ts_part}")

        total = len(callback_leads)
        showing = min(20, total)

        await query.edit_message_text(
            f"📞 *Callback Queue — Campaign #{campaign_id}*\n\n"
            f"Showing {showing} of {total} callback requests:\n\n"
            + "\n".join(lines),
            parse_mode="Markdown",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in callback_queue view: %s", exc)
        await query.edit_message_text(
            "❌ Error loading callback queue.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    return ConversationHandler.END


# ===================================================================
# 11. My Campaigns flow (Requirement 26.5, 26.6)
# ===================================================================

_MC_VIEW = 0


async def _my_campaigns_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - show campaigns assigned to the current agent."""
    query = update.callback_query
    await query.answer()

    user_id = update.effective_user.id

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign)
                .where(Campaign.assigned_agent_telegram_id == user_id)
                .order_by(Campaign.id)
            )
            campaigns = result.scalars().all()

        if not campaigns:
            await query.edit_message_text(
                "📊 *My Campaigns*\n\n"
                "You have no campaigns assigned to you.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_MAIN_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name} ({c.status})",
                callback_data=f"cflow:mc_view:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton(
            "🔙 Back to Main Menu", callback_data="nav:main_menu",
        )])

        await query.edit_message_text(
            "📊 *My Campaigns*\n\n"
            "Select a campaign to view details:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _MC_VIEW

    except SQLAlchemyError as exc:
        logger.error("Database error in my_campaigns flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading your campaigns.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
        return ConversationHandler.END


async def _my_campaigns_view(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Display detailed status for the selected campaign with quick actions."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _MC_VIEW

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _MC_VIEW

    try:
        lead_manager = context.bot_data.get("lead_manager")
        if lead_manager is None:
            lead_manager = LeadManager()

        progress = await lead_manager.get_campaign_progress(campaign_id)

        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

        if not campaign:
            await query.edit_message_text(
                "❌ Campaign not found.",
                reply_markup=_BACK_TO_MAIN_KEYBOARD,
            )
            return ConversationHandler.END

        # Format progress
        pending = progress.get("pending", 0)
        dialed = progress.get("dialed", 0)
        answered = progress.get("answered", 0)
        callback = progress.get("callback_requested", 0)
        completed = progress.get("completed", 0)
        total = sum(progress.values())

        # Quick action buttons based on campaign status
        action_buttons = []
        if campaign.status in ("idle", "paused"):
            action_buttons.append(InlineKeyboardButton(
                "▶️ Start", callback_data=f"cflow:mc_start:{campaign_id}",
            ))
        if campaign.status == "running":
            action_buttons.append(InlineKeyboardButton(
                "⏸️ Pause", callback_data=f"cflow:mc_pause:{campaign_id}",
            ))
            action_buttons.append(InlineKeyboardButton(
                "⏹️ Stop", callback_data=f"cflow:mc_stop:{campaign_id}",
            ))

        keyboard_rows = []
        if action_buttons:
            keyboard_rows.append(action_buttons)
        if callback > 0:
            keyboard_rows.append([InlineKeyboardButton(
                f"📞 Callback Queue ({callback})",
                callback_data=f"cflow:cq_camp:{campaign_id}",
            )])
        keyboard_rows.append([InlineKeyboardButton(
            "🔙 Back to My Campaigns", callback_data="campaign:my_campaigns",
        )])

        await query.edit_message_text(
            f"📊 *Campaign #{campaign_id} — {campaign.name}*\n\n"
            f"• *Status:* {campaign.status}\n"
            f"• *Total Leads:* {total}\n\n"
            f"📈 *Progress:*\n"
            f"  • Pending: {pending}\n"
            f"  • Dialed: {dialed}\n"
            f"  • Answered: {answered}\n"
            f"  • Callback: {callback}\n"
            f"  • Completed: {completed}",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(keyboard_rows),
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in my_campaigns view: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaign details.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )

    return ConversationHandler.END


# ===================================================================
# 12. Campaign Reassignment flow (Requirement 26.3, 26.4)
# ===================================================================

_CR_SELECT_CAMPAIGN = 0
_CR_SELECT_AGENT = 1


async def _reassignment_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point - verify Super_Admin and list campaigns for reassignment."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign)
                .where(Campaign.assigned_agent_telegram_id.isnot(None))
                .order_by(Campaign.id)
            )
            campaigns = result.scalars().all()

        if not campaigns:
            await query.edit_message_text(
                "🔄 *Campaign Reassignment*\n\n"
                "No campaigns with assigned agents found.\n"
                "Use Agent Assignment to assign agents first.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"#{c.id} {c.name} (agent: {c.assigned_agent_telegram_id})",
                callback_data=f"cflow:cr_camp:{c.id}",
            )]
            for c in campaigns
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        await query.edit_message_text(
            "🔄 *Campaign Reassignment*\n\n"
            "Select a campaign to reassign to a different agent:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _CR_SELECT_CAMPAIGN

    except SQLAlchemyError as exc:
        logger.error("Database error in reassignment flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading campaigns.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _reassignment_select_agent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle campaign selection and show list of agents for reassignment."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _CR_SELECT_CAMPAIGN

    try:
        campaign_id = int(parts[2])
    except (ValueError, IndexError):
        return _CR_SELECT_CAMPAIGN

    context.user_data["cflow_cr_campaign_id"] = campaign_id

    try:
        async with get_session() as session:
            # Get current campaign to show current agent
            camp_result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = camp_result.scalar_one_or_none()
            current_agent_id = campaign.assigned_agent_telegram_id if campaign else None

            result = await session.execute(
                select(Agent).where(Agent.is_authorized == True).order_by(Agent.username)
            )
            agents = result.scalars().all()

        if not agents:
            await query.edit_message_text(
                "🔄 *Campaign Reassignment*\n\nNo authorized agents found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        # Filter out the current agent
        buttons = [
            [InlineKeyboardButton(
                f"👤 {a.username or a.telegram_id}",
                callback_data=f"cflow:cr_agent:{a.telegram_id}",
            )]
            for a in agents
            if a.telegram_id != current_agent_id
        ]

        if not buttons:
            await query.edit_message_text(
                "🔄 *Campaign Reassignment*\n\n"
                "No other agents available for reassignment.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="cflow:cancel")])

        current_label = f"Current agent: `{current_agent_id}`\n\n" if current_agent_id else ""

        await query.edit_message_text(
            f"🔄 *Reassign Campaign #{campaign_id}*\n\n"
            f"{current_label}"
            "Select the new agent:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _CR_SELECT_AGENT

    except SQLAlchemyError as exc:
        logger.error("Database error in reassignment agent list: %s", exc)
        await query.edit_message_text(
            "❌ Error loading agents.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )
        return ConversationHandler.END


async def _reassignment_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Reassign the campaign and notify both agents."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _CR_SELECT_AGENT

    try:
        new_agent_id = int(parts[2])
    except (ValueError, IndexError):
        return _CR_SELECT_AGENT

    campaign_id = context.user_data.get("cflow_cr_campaign_id")
    if campaign_id is None:
        await query.edit_message_text(
            "❌ Session error. Please start over.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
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
                    reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
                )
                return ConversationHandler.END

            old_agent_id = campaign.assigned_agent_telegram_id
            campaign.assigned_agent_telegram_id = new_agent_id
            c_name = campaign.name
            await session.commit()

        await query.edit_message_text(
            f"✅ *Campaign Reassigned!*\n\n"
            f"• *Campaign:* #{campaign_id} ({c_name})\n"
            f"• *Previous Agent:* `{old_agent_id}`\n"
            f"• *New Agent:* `{new_agent_id}`",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

        # Notify both agents (Requirement 26.4)
        if old_agent_id:
            try:
                await context.bot.send_message(
                    chat_id=old_agent_id,
                    text=(
                        f"🔄 Campaign #{campaign_id} ({c_name}) has been "
                        f"reassigned to another agent."
                    ),
                )
            except Exception:
                logger.warning("Could not notify old agent %d about reassignment", old_agent_id)

        try:
            await context.bot.send_message(
                chat_id=new_agent_id,
                text=(
                    f"🔄 Campaign #{campaign_id} ({c_name}) has been "
                    f"assigned to you."
                ),
            )
        except Exception:
            logger.warning("Could not notify new agent %d about reassignment", new_agent_id)

    except SQLAlchemyError as exc:
        logger.error("Database error in reassignment confirm: %s", exc)
        await query.edit_message_text(
            "❌ Error reassigning campaign.",
            reply_markup=_BACK_TO_CAMPAIGNS_KEYBOARD,
        )

    context.user_data.pop("cflow_cr_campaign_id", None)
    return ConversationHandler.END


# ===================================================================
# New ConversationHandler factories (Task 18.3)
# ===================================================================


def build_campaign_agent_assignment_handler() -> ConversationHandler:
    """Build the Agent Assignment ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:assign_agent$")``

    Requirements: 24.7, 26.1, 26.2
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _agent_assignment_entry, pattern=r"^campaign:assign_agent$"
            ),
        ],
        states={
            _AA_SELECT_CAMPAIGN: [
                CallbackQueryHandler(
                    _agent_assignment_select_agent, pattern=r"^cflow:aa_camp:"
                ),
            ],
            _AA_SELECT_AGENT: [
                CallbackQueryHandler(
                    _agent_assignment_confirm, pattern=r"^cflow:aa_agent:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_campaign_callback_config_handler() -> ConversationHandler:
    """Build the Callback Message Configuration ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:callback_config$")``

    Requirements: 24.2, 24.5
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _callback_config_entry, pattern=r"^campaign:callback_config$"
            ),
        ],
        states={
            _CB_SELECT_CAMPAIGN: [
                CallbackQueryHandler(
                    _callback_config_select, pattern=r"^cflow:cb_camp:"
                ),
            ],
            _CB_MESSAGE: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _callback_config_message
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_campaign_concurrency_handler() -> ConversationHandler:
    """Build the Concurrency Settings ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:concurrency$")``

    Requirements: 17.1, 17.5
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _concurrency_entry, pattern=r"^campaign:concurrency$"
            ),
        ],
        states={
            _CC_SELECT_CAMPAIGN: [
                CallbackQueryHandler(
                    _concurrency_select, pattern=r"^cflow:cc_camp:"
                ),
            ],
            _CC_MAX_CONCURRENT: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _concurrency_max
                ),
            ],
            _CC_CALLS_PER_SECOND: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _concurrency_cps
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_callback_queue_handler() -> ConversationHandler:
    """Build the Callback Queue ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:callback_queue$")``

    Requirements: 24.5, 24.6
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _callback_queue_entry, pattern=r"^campaign:callback_queue$"
            ),
        ],
        states={
            _CQ_SELECT_CAMPAIGN: [
                CallbackQueryHandler(
                    _callback_queue_view, pattern=r"^cflow:cq_camp:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_my_campaigns_handler() -> ConversationHandler:
    """Build the My Campaigns ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:my_campaigns$")``

    Requirements: 26.5, 26.6
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _my_campaigns_entry, pattern=r"^campaign:my_campaigns$"
            ),
        ],
        states={
            _MC_VIEW: [
                CallbackQueryHandler(
                    _my_campaigns_view, pattern=r"^cflow:mc_view:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_campaign_reassignment_handler() -> ConversationHandler:
    """Build the Campaign Reassignment ConversationHandler.

    Entry point: ``CallbackQueryHandler(pattern="^campaign:reassign$")``

    Requirements: 26.3, 26.4
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _reassignment_entry, pattern=r"^campaign:reassign$"
            ),
        ],
        states={
            _CR_SELECT_CAMPAIGN: [
                CallbackQueryHandler(
                    _reassignment_select_agent, pattern=r"^cflow:cr_camp:"
                ),
            ],
            _CR_SELECT_AGENT: [
                CallbackQueryHandler(
                    _reassignment_confirm, pattern=r"^cflow:cr_agent:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _cflow_timeout),
                CallbackQueryHandler(_cflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cflow_cancel, pattern=r"^cflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


# ---------------------------------------------------------------------------
# Prebuilt IVR script templates for campaigns (sound-based, Requirement 24.9)
# ---------------------------------------------------------------------------

CAMPAIGN_IVR_TEMPLATES = [
    {"name": "Press-1 Standard", "prompt": "sound:press1-standard", "digit": "1"},
    {"name": "Press-1 Spanish", "prompt": "sound:press1-spanish", "digit": "1"},
    {"name": "Survey Opt-In", "prompt": "sound:survey-optin", "digit": "1"},
    {"name": "Callback Confirmation", "prompt": "sound:callback-confirm", "digit": "1"},
    {"name": "Appointment Reminder", "prompt": "sound:appointment-reminder", "digit": "1"},
]
