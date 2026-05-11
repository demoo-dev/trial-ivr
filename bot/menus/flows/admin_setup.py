"""Admin Quick Setup conversation flow.

Provides a 7-step sequential ConversationHandler that walks the Super_Admin
through initial system configuration in a single session:

1. **CONFIGURE_TRUNKS_PRIMARY** — select primary trunk
2. **CONFIGURE_TRUNKS_BACKUPS** — select ordered backup trunks
3. **CAMPAIGN_NAME** — enter campaign name
4. **CAMPAIGN_TRUNK** — select campaign trunk
5. **CAMPAIGN_CID** — enter campaign caller ID
6. **CAMPAIGN_PROMPT** — enter audio prompt file path
7. **IMPORT_LEADS** — upload CSV lead list

Entry point:
- ``setup:admin_quick`` — Super_Admin choosing Admin Quick Setup from the
  admin/agent choice screen

Follows the same patterns as *quick_setup.py* and *route_flows.py* for DB
access, error handling, timeout (300 s), and ``allow_reentry=True``.

Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.7, 18.1, 18.2
"""

from __future__ import annotations

import json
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
from bot.models import Campaign, TrunkFailoverConfig

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# State constants
# ---------------------------------------------------------------------------
CONFIGURE_TRUNKS_PRIMARY = 0
CONFIGURE_TRUNKS_BACKUPS = 1
CAMPAIGN_NAME = 2
CAMPAIGN_TRUNK = 3
CAMPAIGN_CID = 4
CAMPAIGN_PROMPT = 5
IMPORT_LEADS = 6

# ---------------------------------------------------------------------------
# Shared keyboard helpers
# ---------------------------------------------------------------------------

_SKIP_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("⏭️ Skip", callback_data="asetup:skip"),
        InlineKeyboardButton("❌ Cancel", callback_data="asetup:cancel"),
    ],
])

_BACK_TO_MAIN_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="nav:main_menu")],
])

# Available trunks — same as route_flows.py
TRUNK_OPTIONS = {
    "main-trunk": "🟢 Main",
    "red-trunk": "🔴 Red",
    "black-trunk": "⚫ Black",
    "gold-trunk": "🟡 Gold",
}


# ===================================================================
# Helper: super-admin check
# ===================================================================

def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    return user_id == super_admin_id


# ===================================================================
# Keyboard builders
# ===================================================================

def _build_primary_trunk_keyboard() -> InlineKeyboardMarkup:
    """Build keyboard for primary trunk selection."""
    buttons = [
        InlineKeyboardButton(
            label, callback_data=f"asetup:primary:{trunk_id}"
        )
        for trunk_id, label in TRUNK_OPTIONS.items()
    ]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([
        InlineKeyboardButton("⏭️ Skip", callback_data="asetup:skip"),
        InlineKeyboardButton("❌ Cancel", callback_data="asetup:cancel"),
    ])
    return InlineKeyboardMarkup(rows)


def _build_backup_trunk_keyboard(
    primary: str, selected_backups: list[str]
) -> InlineKeyboardMarkup:
    """Build keyboard for backup trunk selection.

    Shows remaining trunks (excluding primary and already-selected backups)
    plus Done, Skip, and Cancel buttons.
    """
    remaining = {
        tid: label
        for tid, label in TRUNK_OPTIONS.items()
        if tid != primary and tid not in selected_backups
    }

    buttons = [
        InlineKeyboardButton(
            label, callback_data=f"asetup:backup:{trunk_id}"
        )
        for trunk_id, label in remaining.items()
    ]

    rows: list[list[InlineKeyboardButton]] = []
    if buttons:
        rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]

    rows.append([
        InlineKeyboardButton("✅ Done", callback_data="asetup:backup:done"),
        InlineKeyboardButton("⏭️ Skip", callback_data="asetup:skip"),
        InlineKeyboardButton("❌ Cancel", callback_data="asetup:cancel"),
    ])
    return InlineKeyboardMarkup(rows)


def _build_campaign_trunk_keyboard() -> InlineKeyboardMarkup:
    """Build keyboard for campaign trunk selection."""
    buttons = [
        InlineKeyboardButton(
            label, callback_data=f"asetup:ctrunk:{trunk_id}"
        )
        for trunk_id, label in TRUNK_OPTIONS.items()
    ]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([
        InlineKeyboardButton("⏭️ Skip", callback_data="asetup:skip"),
        InlineKeyboardButton("❌ Cancel", callback_data="asetup:cancel"),
    ])
    return InlineKeyboardMarkup(rows)


# ===================================================================
# Step 1 — CONFIGURE_TRUNKS_PRIMARY (Entry point)
# ===================================================================

async def _entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for primary trunk."""
    query = update.callback_query
    await query.answer()

    # Access control
    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            "🔒 This feature is restricted to administrators.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
        return ConversationHandler.END

    # Initialise admin-setup scratch space
    context.user_data["asetup"] = {}

    await query.edit_message_text(
        "🔧 *Admin Quick Setup — Step 1/3*\n\n"
        "🔀 *Configure Trunk Failover*\n\n"
        "Select the *primary trunk*:",
        parse_mode="Markdown",
        reply_markup=_build_primary_trunk_keyboard(),
    )
    return CONFIGURE_TRUNKS_PRIMARY


# ===================================================================
# Step 1a — Select primary trunk
# ===================================================================

async def _select_primary(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle primary trunk selection."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        await query.edit_message_text(
            "❌ Invalid selection. Please try again.",
            reply_markup=_build_primary_trunk_keyboard(),
        )
        return CONFIGURE_TRUNKS_PRIMARY

    primary = parts[2]
    if primary not in TRUNK_OPTIONS:
        await query.edit_message_text(
            "❌ Invalid trunk. Please select one of the options below.",
            reply_markup=_build_primary_trunk_keyboard(),
        )
        return CONFIGURE_TRUNKS_PRIMARY

    context.user_data.setdefault("asetup", {})["primary_trunk"] = primary
    context.user_data.setdefault("asetup", {})["backup_trunks"] = []

    primary_label = TRUNK_OPTIONS[primary]
    await query.edit_message_text(
        f"🔧 *Admin Quick Setup — Step 1/3*\n\n"
        f"🔀 *Configure Trunk Failover*\n\n"
        f"Primary trunk: *{primary_label}*\n\n"
        f"Now select backup trunks in failover order.\n"
        f"Tap each trunk in the order you want them tried.\n"
        f"Press *✅ Done* when finished.",
        parse_mode="Markdown",
        reply_markup=_build_backup_trunk_keyboard(primary, []),
    )
    return CONFIGURE_TRUNKS_BACKUPS


# ===================================================================
# Step 1b — Select backup trunks
# ===================================================================

async def _select_backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle backup trunk selection or Done."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return CONFIGURE_TRUNKS_BACKUPS

    action = parts[2]
    asetup = context.user_data.get("asetup", {})
    primary = asetup.get("primary_trunk", "")
    backups: list[str] = asetup.get("backup_trunks", [])

    if action == "done":
        if not backups:
            await query.edit_message_text(
                "❌ Please select at least one backup trunk before finishing.",
                reply_markup=_build_backup_trunk_keyboard(primary, backups),
            )
            return CONFIGURE_TRUNKS_BACKUPS

        # Save trunk failover config
        await _save_trunk_config(query, context, primary, backups)

        # Advance to campaign name step
        await query.edit_message_text(
            "✅ Trunk failover configured!\n\n"
            "🔧 *Admin Quick Setup — Step 2/3*\n\n"
            "📋 *Create Campaign*\n\n"
            "Please enter a name for the new campaign:",
            parse_mode="Markdown",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return CAMPAIGN_NAME

    # It's a trunk selection
    trunk_id = action
    if trunk_id not in TRUNK_OPTIONS or trunk_id == primary or trunk_id in backups:
        return CONFIGURE_TRUNKS_BACKUPS

    backups.append(trunk_id)
    asetup["backup_trunks"] = backups

    primary_label = TRUNK_OPTIONS[primary]
    backup_labels = [TRUNK_OPTIONS[t] for t in backups]
    chain_display = " → ".join([primary_label] + backup_labels)

    await query.edit_message_text(
        f"🔧 *Admin Quick Setup — Step 1/3*\n\n"
        f"🔀 *Configure Trunk Failover*\n\n"
        f"Current chain: `{chain_display}`\n\n"
        f"Select more backup trunks or press *✅ Done* to save.",
        parse_mode="Markdown",
        reply_markup=_build_backup_trunk_keyboard(primary, backups),
    )
    return CONFIGURE_TRUNKS_BACKUPS


async def _save_trunk_config(query, context, primary: str, backups: list[str]) -> None:
    """Persist the failover chain to DB and in-memory manager."""
    failover_mgr = context.bot_data.get("failover_manager")
    if failover_mgr is not None:
        failover_mgr.configure_failover(primary, backups)

    try:
        async with get_session() as session:
            result = await session.execute(
                select(TrunkFailoverConfig).where(
                    TrunkFailoverConfig.primary_trunk == primary
                )
            )
            config = result.scalar_one_or_none()

            if config:
                config.backup_trunks_json = json.dumps(backups)
                config.configured_by = query.from_user.id
            else:
                config = TrunkFailoverConfig(
                    primary_trunk=primary,
                    backup_trunks_json=json.dumps(backups),
                    configured_by=query.from_user.id,
                )
                session.add(config)

            await session.commit()

        primary_label = TRUNK_OPTIONS.get(primary, primary)
        backup_labels = [TRUNK_OPTIONS.get(t, t) for t in backups]
        chain_display = " → ".join([primary_label] + backup_labels)

        asetup = context.user_data.setdefault("asetup", {})
        asetup["trunk_chain"] = chain_display

    except SQLAlchemyError as exc:
        logger.error("Database error in admin_setup (trunk config): %s", exc)


# ===================================================================
# Step 2a — CAMPAIGN_NAME
# ===================================================================

async def _receive_campaign_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and store campaign name, advance to trunk selection."""
    campaign_name = update.message.text.strip()

    if not campaign_name:
        await update.message.reply_text(
            "❌ Campaign name cannot be empty. Please enter a name:",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return CAMPAIGN_NAME

    if len(campaign_name) > 100:
        await update.message.reply_text(
            f"❌ Campaign name too long ({len(campaign_name)} chars, max 100).\n"
            "Please enter a shorter name:",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return CAMPAIGN_NAME

    context.user_data.setdefault("asetup", {})["campaign_name"] = campaign_name

    await update.message.reply_text(
        f"✅ Campaign name: *{campaign_name}*\n\n"
        "🔧 *Admin Quick Setup — Step 2/3*\n\n"
        "📋 *Create Campaign — Select Trunk*\n\n"
        "Choose the trunk for this campaign:",
        parse_mode="Markdown",
        reply_markup=_build_campaign_trunk_keyboard(),
    )
    return CAMPAIGN_TRUNK


# ===================================================================
# Step 2b — CAMPAIGN_TRUNK
# ===================================================================

async def _select_campaign_trunk(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle campaign trunk selection, advance to caller ID."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        await query.edit_message_text(
            "❌ Invalid selection. Please try again.",
            reply_markup=_build_campaign_trunk_keyboard(),
        )
        return CAMPAIGN_TRUNK

    trunk_id = parts[2]
    if trunk_id not in TRUNK_OPTIONS:
        await query.edit_message_text(
            "❌ Invalid trunk. Please select one of the options below.",
            reply_markup=_build_campaign_trunk_keyboard(),
        )
        return CAMPAIGN_TRUNK

    context.user_data.setdefault("asetup", {})["campaign_trunk"] = trunk_id

    trunk_label = TRUNK_OPTIONS[trunk_id]
    await query.edit_message_text(
        f"✅ Campaign trunk: *{trunk_label}*\n\n"
        "🔧 *Admin Quick Setup — Step 2/3*\n\n"
        "📋 *Create Campaign — Caller ID*\n\n"
        "Please enter the caller ID for this campaign (E.164 format):\n"
        "Example: `+1234567890`",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return CAMPAIGN_CID


# ===================================================================
# Step 2c — CAMPAIGN_CID
# ===================================================================

async def _receive_campaign_cid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate and store campaign caller ID, advance to audio prompt."""
    from bot.utils.validators import validate_phone_number

    caller_id = update.message.text.strip()

    if not validate_phone_number(caller_id):
        await update.message.reply_text(
            "❌ Invalid caller ID format.\n\n"
            "Must be a valid phone number in E.164 format:\n"
            "Example: `+1234567890`",
            parse_mode="Markdown",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return CAMPAIGN_CID

    context.user_data.setdefault("asetup", {})["campaign_cid"] = caller_id

    await update.message.reply_text(
        f"✅ Campaign caller ID: `{caller_id}`\n\n"
        "🔧 *Admin Quick Setup — Step 2/3*\n\n"
        "📋 *Create Campaign — Audio Prompt*\n\n"
        "Please enter the audio prompt file path for this campaign:\n"
        "Example: `prompts/welcome.wav`",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return CAMPAIGN_PROMPT


# ===================================================================
# Step 2d — CAMPAIGN_PROMPT
# ===================================================================

async def _receive_campaign_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Store audio prompt path, create campaign, advance to lead import."""
    prompt_path = update.message.text.strip()

    if not prompt_path:
        await update.message.reply_text(
            "❌ Audio prompt path cannot be empty. Please enter a file path:",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return CAMPAIGN_PROMPT

    asetup = context.user_data.setdefault("asetup", {})
    asetup["campaign_prompt"] = prompt_path

    # Create the campaign in the database
    campaign_id = await _create_campaign(update, context)

    if campaign_id is None:
        # Error already reported to user
        return ConversationHandler.END

    asetup["campaign_id"] = campaign_id

    await update.message.reply_text(
        f"✅ Campaign created (ID: {campaign_id})!\n\n"
        "🔧 *Admin Quick Setup — Step 3/3*\n\n"
        "📎 *Import Leads*\n\n"
        "Please upload a CSV file with your lead list.\n\n"
        "The CSV must contain a `phone_number` column.\n"
        "An optional `name` column is also supported.\n\n"
        "Example CSV:\n"
        "```\n"
        "phone_number,name\n"
        "+15551234567,John Doe\n"
        "+15559876543,Jane Smith\n"
        "```",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return IMPORT_LEADS


async def _create_campaign(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int | None:
    """Create a Campaign record from the collected data. Returns campaign ID or None."""
    asetup = context.user_data.get("asetup", {})
    name = asetup.get("campaign_name", "Unnamed Campaign")
    trunk = asetup.get("campaign_trunk")
    caller_id = asetup.get("campaign_cid")
    prompt_file = asetup.get("campaign_prompt")

    try:
        async with get_session() as session:
            campaign = Campaign(
                name=name,
                trunk=trunk,
                caller_id=caller_id,
                ivr_prompt_file=prompt_file,
                created_by=update.effective_user.id,
                status="idle",
            )
            session.add(campaign)
            await session.commit()
            await session.refresh(campaign)
            return campaign.id
    except SQLAlchemyError as exc:
        logger.error("Database error in admin_setup (create campaign): %s", exc)
        await update.message.reply_text(
            "❌ Error creating campaign. Please try again later.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
        return None


# ===================================================================
# Step 3 — IMPORT_LEADS (CSV upload)
# ===================================================================

async def _receive_csv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle CSV document upload and import leads."""
    document = update.message.document

    if document is None:
        await update.message.reply_text(
            "❌ Please upload a CSV file.\n\n"
            "The file must contain a `phone_number` column.",
            parse_mode="Markdown",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return IMPORT_LEADS

    # Validate file type
    file_name = document.file_name or ""
    if not file_name.lower().endswith(".csv"):
        await update.message.reply_text(
            "❌ Invalid file type. Please upload a `.csv` file.",
            parse_mode="Markdown",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return IMPORT_LEADS

    asetup = context.user_data.get("asetup", {})
    campaign_id = asetup.get("campaign_id")

    if campaign_id is None:
        await update.message.reply_text(
            "❌ No campaign found. Please restart the setup.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        # Download the file
        file = await document.get_file()
        file_bytes = await file.download_as_bytearray()
        file_content = file_bytes.decode("utf-8")

        # Import via LeadManager
        lead_manager = LeadManager()
        summary = await lead_manager.import_csv(campaign_id, file_content)

        asetup["leads_imported"] = summary.imported
        asetup["leads_rejected"] = summary.rejected
        asetup["leads_duplicates"] = summary.duplicates

        # Show summary and complete
        return await _show_summary(update.message, context)

    except UnicodeDecodeError:
        await update.message.reply_text(
            "❌ Could not read the CSV file. Please ensure it is UTF-8 encoded.",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return IMPORT_LEADS
    except Exception as exc:
        logger.error("Error importing CSV in admin_setup: %s", exc)
        await update.message.reply_text(
            "❌ Error importing leads. Please try again.",
            reply_markup=_SKIP_CANCEL_KEYBOARD,
        )
        return IMPORT_LEADS


# ===================================================================
# Summary
# ===================================================================

async def _show_summary(message_or_query, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Display a summary of all configured resources."""
    asetup = context.user_data.get("asetup", {})

    # Trunk config
    trunk_chain = asetup.get("trunk_chain", "⏭️ Skipped")

    # Campaign
    campaign_name = asetup.get("campaign_name", "⏭️ Skipped")
    campaign_trunk = asetup.get("campaign_trunk")
    campaign_trunk_display = TRUNK_OPTIONS.get(campaign_trunk, "⏭️ Skipped") if campaign_trunk else "⏭️ Skipped"
    campaign_cid = asetup.get("campaign_cid", "⏭️ Skipped")
    campaign_prompt = asetup.get("campaign_prompt", "⏭️ Skipped")
    campaign_id = asetup.get("campaign_id")
    campaign_id_display = f"#{campaign_id}" if campaign_id else "⏭️ Skipped"

    # Leads
    leads_imported = asetup.get("leads_imported")
    if leads_imported is not None:
        leads_rejected = asetup.get("leads_rejected", 0)
        leads_duplicates = asetup.get("leads_duplicates", 0)
        leads_display = (
            f"✅ {leads_imported} imported, "
            f"{leads_rejected} rejected, "
            f"{leads_duplicates} duplicates"
        )
    else:
        leads_display = "⏭️ Skipped"

    summary_text = (
        "✅ *Admin Quick Setup Complete!*\n\n"
        "Here's a summary of your configuration:\n\n"
        f"🔀 *Trunk Failover:* `{trunk_chain}`\n\n"
        f"📋 *Campaign:* {campaign_id_display}\n"
        f"  • Name: *{campaign_name}*\n"
        f"  • Trunk: *{campaign_trunk_display}*\n"
        f"  • Caller ID: `{campaign_cid}`\n"
        f"  • Audio Prompt: `{campaign_prompt}`\n\n"
        f"📎 *Leads:* {leads_display}\n\n"
        "You're all set! Use the Admin Panel to manage your system."
    )

    # Handle both Message and CallbackQuery objects
    if hasattr(message_or_query, "reply_text"):
        await message_or_query.reply_text(
            summary_text,
            parse_mode="Markdown",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
    else:
        await message_or_query.edit_message_text(
            summary_text,
            parse_mode="Markdown",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )

    # Clean up flow state
    context.user_data.pop("asetup", None)
    return ConversationHandler.END


# ===================================================================
# Skip handlers
# ===================================================================

async def _skip_trunks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Skip trunk configuration — advance to campaign name."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "⏭️ Trunk configuration skipped.\n\n"
        "🔧 *Admin Quick Setup — Step 2/3*\n\n"
        "📋 *Create Campaign*\n\n"
        "Please enter a name for the new campaign:",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return CAMPAIGN_NAME


async def _skip_campaign_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Skip campaign name — advance to campaign trunk."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "⏭️ Campaign name skipped.\n\n"
        "🔧 *Admin Quick Setup — Step 2/3*\n\n"
        "📋 *Create Campaign — Select Trunk*\n\n"
        "Choose the trunk for this campaign:",
        parse_mode="Markdown",
        reply_markup=_build_campaign_trunk_keyboard(),
    )
    return CAMPAIGN_TRUNK


async def _skip_campaign_trunk(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Skip campaign trunk — advance to caller ID."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "⏭️ Campaign trunk skipped.\n\n"
        "🔧 *Admin Quick Setup — Step 2/3*\n\n"
        "📋 *Create Campaign — Caller ID*\n\n"
        "Please enter the caller ID for this campaign (E.164 format):\n"
        "Example: `+1234567890`",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return CAMPAIGN_CID


async def _skip_campaign_cid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Skip campaign caller ID — advance to audio prompt."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "⏭️ Campaign caller ID skipped.\n\n"
        "🔧 *Admin Quick Setup — Step 2/3*\n\n"
        "📋 *Create Campaign — Audio Prompt*\n\n"
        "Please enter the audio prompt file path for this campaign:\n"
        "Example: `prompts/welcome.wav`",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return CAMPAIGN_PROMPT


async def _skip_campaign_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Skip audio prompt — create campaign with collected data and advance to leads."""
    query = update.callback_query
    await query.answer()

    asetup = context.user_data.get("asetup", {})

    # Only create campaign if we have at least a name
    if asetup.get("campaign_name"):
        campaign_id = await _create_campaign_from_query(query, context)
        if campaign_id is not None:
            asetup["campaign_id"] = campaign_id

            await query.edit_message_text(
                f"✅ Campaign created (ID: {campaign_id})!\n\n"
                "🔧 *Admin Quick Setup — Step 3/3*\n\n"
                "📎 *Import Leads*\n\n"
                "Please upload a CSV file with your lead list.\n\n"
                "The CSV must contain a `phone_number` column.\n"
                "An optional `name` column is also supported.",
                parse_mode="Markdown",
                reply_markup=_SKIP_CANCEL_KEYBOARD,
            )
            return IMPORT_LEADS

    await query.edit_message_text(
        "⏭️ Campaign creation skipped.\n\n"
        "🔧 *Admin Quick Setup — Step 3/3*\n\n"
        "📎 *Import Leads*\n\n"
        "Please upload a CSV file with your lead list.\n\n"
        "The CSV must contain a `phone_number` column.\n"
        "An optional `name` column is also supported.",
        parse_mode="Markdown",
        reply_markup=_SKIP_CANCEL_KEYBOARD,
    )
    return IMPORT_LEADS


async def _create_campaign_from_query(query, context) -> int | None:
    """Create a Campaign record from collected data (callback query context)."""
    asetup = context.user_data.get("asetup", {})
    name = asetup.get("campaign_name", "Unnamed Campaign")
    trunk = asetup.get("campaign_trunk")
    caller_id = asetup.get("campaign_cid")
    prompt_file = asetup.get("campaign_prompt")

    try:
        async with get_session() as session:
            campaign = Campaign(
                name=name,
                trunk=trunk,
                caller_id=caller_id,
                ivr_prompt_file=prompt_file,
                created_by=query.from_user.id,
                status="idle",
            )
            session.add(campaign)
            await session.commit()
            await session.refresh(campaign)
            return campaign.id
    except SQLAlchemyError as exc:
        logger.error("Database error in admin_setup (create campaign): %s", exc)
        return None


async def _skip_leads(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Skip lead import — show summary."""
    query = update.callback_query
    await query.answer()
    return await _show_summary(query, context)


# ===================================================================
# Cancel handler
# ===================================================================

async def _cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Cancel button — return to main menu without saving."""
    query = update.callback_query
    await query.answer()

    context.user_data.pop("asetup", None)

    await query.edit_message_text(
        "❌ Admin Quick Setup cancelled. No further changes were made.",
        reply_markup=_BACK_TO_MAIN_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# Timeout handler
# ===================================================================

async def _timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for admin setup flow."""
    context.user_data.pop("asetup", None)
    context.user_data.pop("flow_state", None)

    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Admin Quick Setup flow timed out due to inactivity.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# ConversationHandler factory
# ===================================================================

def build_admin_setup_handler() -> ConversationHandler:
    """Build the Admin Quick Setup ConversationHandler.

    A 7-state sequential flow:
    - CONFIGURE_TRUNKS_PRIMARY (0) → CONFIGURE_TRUNKS_BACKUPS (1)
    - CAMPAIGN_NAME (2) → CAMPAIGN_TRUNK (3) → CAMPAIGN_CID (4) → CAMPAIGN_PROMPT (5)
    - IMPORT_LEADS (6)

    Entry point:
    - ``setup:admin_quick`` — Super_Admin choosing admin setup

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_entry, pattern=r"^setup:admin_quick$"),
        ],
        states={
            CONFIGURE_TRUNKS_PRIMARY: [
                CallbackQueryHandler(
                    _skip_trunks, pattern=r"^asetup:skip$"
                ),
                CallbackQueryHandler(
                    _select_primary, pattern=r"^asetup:primary:"
                ),
            ],
            CONFIGURE_TRUNKS_BACKUPS: [
                CallbackQueryHandler(
                    _skip_trunks, pattern=r"^asetup:skip$"
                ),
                CallbackQueryHandler(
                    _select_backup, pattern=r"^asetup:backup:"
                ),
            ],
            CAMPAIGN_NAME: [
                CallbackQueryHandler(
                    _skip_campaign_name, pattern=r"^asetup:skip$"
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _receive_campaign_name
                ),
            ],
            CAMPAIGN_TRUNK: [
                CallbackQueryHandler(
                    _skip_campaign_trunk, pattern=r"^asetup:skip$"
                ),
                CallbackQueryHandler(
                    _select_campaign_trunk, pattern=r"^asetup:ctrunk:"
                ),
            ],
            CAMPAIGN_CID: [
                CallbackQueryHandler(
                    _skip_campaign_cid, pattern=r"^asetup:skip$"
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _receive_campaign_cid
                ),
            ],
            CAMPAIGN_PROMPT: [
                CallbackQueryHandler(
                    _skip_campaign_prompt, pattern=r"^asetup:skip$"
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _receive_campaign_prompt
                ),
            ],
            IMPORT_LEADS: [
                CallbackQueryHandler(
                    _skip_leads, pattern=r"^asetup:skip$"
                ),
                MessageHandler(
                    filters.Document.ALL, _receive_csv
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _timeout),
                CallbackQueryHandler(_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_cancel, pattern=r"^asetup:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
