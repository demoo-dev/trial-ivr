"""Route conversation flows for agents and admins.

Provides ConversationHandler factories for:
- Set Route          (``build_set_route_handler``)   — agent picks M / R / B
- Route Config       (``build_route_config_handler``) — admin configures failover chain

Each flow follows the same patterns established in *self_service_flows.py*:
1. Entry: user presses the corresponding menu button
2. Prompt: bot shows inline-keyboard options (or text input)
3. Validate / save via the same logic as the original slash commands
4. Confirm: success message with a "🔙 Back" button

Requirements: 11.1, 11.4, 15.1, 18.1, 18.2, 18.4
"""

from __future__ import annotations

import json
import logging
from typing import Optional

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
from bot.models import Agent, TrunkFailoverConfig

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# State constants
# ---------------------------------------------------------------------------
# build_set_route_handler
SELECT_ROUTE = 0

# build_route_config_handler
SELECT_PRIMARY = 0
SELECT_BACKUPS = 1

# ---------------------------------------------------------------------------
# Shared keyboard helpers
# ---------------------------------------------------------------------------

_BACK_TO_MAIN_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="nav:main_menu")],
])

_BACK_TO_ADMIN_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="menu:admin_panel")],
])

_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("❌ Cancel", callback_data="flow:cancel")],
])


# ===================================================================
# Helper: super-admin check
# ===================================================================

def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    return user_id == super_admin_id


# ===================================================================
# 1. Set Route  (Agent)
# ===================================================================

_ROUTE_OPTIONS_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("🟢 M (Main)", callback_data="route:select:M"),
        InlineKeyboardButton("🔴 R (Red)", callback_data="route:select:R"),
        InlineKeyboardButton("⚫ B (Black)", callback_data="route:select:B"),
        InlineKeyboardButton("Gold", callback_data="route:select:G"),
    ],
    [InlineKeyboardButton("❌ Cancel", callback_data="flow:cancel")],
])


async def _set_route_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — display route option buttons."""
    query = update.callback_query
    await query.answer()
    await query.edit_message_text(
        "🌐 *Set Route*\n\n"
        "Please select your route:",
        parse_mode="Markdown",
        reply_markup=_ROUTE_OPTIONS_KEYBOARD,
    )
    return SELECT_ROUTE


async def _set_route_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle route selection callback."""
    query = update.callback_query
    await query.answer()

    # Parse route code from callback_data  e.g. "route:select:M"
    parts = query.data.split(":")
    if len(parts) < 3:
        await query.edit_message_text(
            "❌ Invalid selection. Please try again.",
            reply_markup=_ROUTE_OPTIONS_KEYBOARD,
        )
        return SELECT_ROUTE

    route = parts[2]  # M, R, B, or G
    route_name_map = {"M": "Main", "R": "Red", "B": "Black", "G": "Gold"}

    if route not in route_name_map:
        await query.edit_message_text(
            "❌ Invalid route. Please select one of the options below.",
            reply_markup=_ROUTE_OPTIONS_KEYBOARD,
        )
        return SELECT_ROUTE

    # Save to DB — same logic as route_command
    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(
                    Agent.telegram_id == update.effective_user.id
                )
            )
            agent = result.scalar_one_or_none()

            if not agent:
                await query.edit_message_text(
                    "❌ Error: Agent not found in database.\n"
                    "Please use /start first.",
                    reply_markup=_BACK_TO_MAIN_KEYBOARD,
                )
                return ConversationHandler.END

            agent.route = route
            await session.commit()

        route_name = route_name_map[route]
        await query.edit_message_text(
            f"✅ Route updated successfully!\n\n"
            f"🌐 New Route: *{route_name}*",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
    except SQLAlchemyError as exc:
        logger.error("Database error in set_route flow: %s", exc)
        await query.edit_message_text(
            "❌ Error updating route. Please try again later.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )

    return ConversationHandler.END


async def _set_route_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for set route flow."""
    context.user_data.pop("flow_state", None)

    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Set Route flow timed out due to inactivity.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# 2. Route Config  (Admin — trunk failover)
# ===================================================================

# Available trunks for selection
TRUNK_OPTIONS = {
    "main-trunk": "🟢 Main",
    "red-trunk": "🔴 Red",
    "black-trunk": "⚫ Black",
    "gold-trunk": "🟡 Gold",
}


def _build_primary_trunk_keyboard() -> InlineKeyboardMarkup:
    """Build keyboard for primary trunk selection."""
    buttons = [
        InlineKeyboardButton(
            label, callback_data=f"routecfg:primary:{trunk_id}"
        )
        for trunk_id, label in TRUNK_OPTIONS.items()
    ]
    # Arrange 2 per row
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton("❌ Cancel", callback_data="flow:cancel")])
    return InlineKeyboardMarkup(rows)


def _build_backup_trunk_keyboard(
    primary: str, selected_backups: list[str]
) -> InlineKeyboardMarkup:
    """Build keyboard for backup trunk selection.

    Shows remaining trunks (excluding primary and already-selected backups)
    plus a "✅ Done" button to finalize.
    """
    remaining = {
        tid: label
        for tid, label in TRUNK_OPTIONS.items()
        if tid != primary and tid not in selected_backups
    }

    buttons = [
        InlineKeyboardButton(
            label, callback_data=f"routecfg:backup:{trunk_id}"
        )
        for trunk_id, label in remaining.items()
    ]

    rows: list[list[InlineKeyboardButton]] = []
    if buttons:
        rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]

    # Done + Cancel row
    rows.append([
        InlineKeyboardButton("✅ Done", callback_data="routecfg:backup:done"),
        InlineKeyboardButton("❌ Cancel", callback_data="flow:cancel"),
    ])
    return InlineKeyboardMarkup(rows)


async def _route_config_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — prompt admin to select primary trunk."""
    query = update.callback_query
    await query.answer()

    # Access control
    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            "🔒 This feature is restricted to administrators.",
            reply_markup=_BACK_TO_MAIN_KEYBOARD,
        )
        return ConversationHandler.END

    # Clear any previous flow state
    context.user_data.pop("routecfg_primary", None)
    context.user_data.pop("routecfg_backups", None)

    await query.edit_message_text(
        "🔀 *Route Failover Configuration*\n\n"
        "Step 1: Select the *primary trunk*:",
        parse_mode="Markdown",
        reply_markup=_build_primary_trunk_keyboard(),
    )
    return SELECT_PRIMARY


async def _route_config_select_primary(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Handle primary trunk selection."""
    query = update.callback_query
    await query.answer()

    # Parse trunk id from callback_data  e.g. "routecfg:primary:main-trunk"
    parts = query.data.split(":")
    if len(parts) < 3:
        await query.edit_message_text(
            "❌ Invalid selection. Please try again.",
            reply_markup=_build_primary_trunk_keyboard(),
        )
        return SELECT_PRIMARY

    primary = parts[2]
    if primary not in TRUNK_OPTIONS:
        await query.edit_message_text(
            "❌ Invalid trunk. Please select one of the options below.",
            reply_markup=_build_primary_trunk_keyboard(),
        )
        return SELECT_PRIMARY

    # Store primary in user_data
    context.user_data["routecfg_primary"] = primary
    context.user_data["routecfg_backups"] = []

    primary_label = TRUNK_OPTIONS[primary]
    await query.edit_message_text(
        f"🔀 *Route Failover Configuration*\n\n"
        f"Primary trunk: *{primary_label}*\n\n"
        f"Step 2: Select backup trunks in failover order.\n"
        f"Tap each trunk in the order you want them tried.\n"
        f"Press *✅ Done* when finished.",
        parse_mode="Markdown",
        reply_markup=_build_backup_trunk_keyboard(primary, []),
    )
    return SELECT_BACKUPS


async def _route_config_select_backup(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Handle backup trunk selection (one at a time) or Done."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return SELECT_BACKUPS

    action = parts[2]  # trunk-id or "done"
    primary = context.user_data.get("routecfg_primary", "")
    backups: list[str] = context.user_data.get("routecfg_backups", [])

    if action == "done":
        # Finalize — save the failover config
        if not backups:
            await query.edit_message_text(
                "❌ Please select at least one backup trunk before finishing.",
                reply_markup=_build_backup_trunk_keyboard(primary, backups),
            )
            return SELECT_BACKUPS

        return await _save_route_config(query, context, primary, backups)

    # It's a trunk selection
    trunk_id = action
    if trunk_id not in TRUNK_OPTIONS or trunk_id == primary or trunk_id in backups:
        # Ignore invalid / duplicate
        return SELECT_BACKUPS

    backups.append(trunk_id)
    context.user_data["routecfg_backups"] = backups

    # Build status text
    primary_label = TRUNK_OPTIONS[primary]
    backup_labels = [TRUNK_OPTIONS[t] for t in backups]
    chain_display = " → ".join([primary_label] + backup_labels)

    await query.edit_message_text(
        f"🔀 *Route Failover Configuration*\n\n"
        f"Current chain: `{chain_display}`\n\n"
        f"Select more backup trunks or press *✅ Done* to save.",
        parse_mode="Markdown",
        reply_markup=_build_backup_trunk_keyboard(primary, backups),
    )
    return SELECT_BACKUPS


async def _save_route_config(
    query, context: ContextTypes.DEFAULT_TYPE,
    primary: str, backups: list[str],
) -> int:
    """Persist the failover chain to DB and in-memory manager."""
    # Apply to in-memory failover manager — same as routeconfig_command
    failover_mgr = context.bot_data.get("failover_manager")
    if failover_mgr is not None:
        failover_mgr.configure_failover(primary, backups)

    # Persist to database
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

        # Build confirmation
        primary_label = TRUNK_OPTIONS.get(primary, primary)
        backup_labels = [TRUNK_OPTIONS.get(t, t) for t in backups]
        chain_display = " → ".join([primary_label] + backup_labels)

        await query.edit_message_text(
            f"✅ Failover chain configured!\n\n"
            f"🔀 Chain: `{chain_display}`",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_ADMIN_KEYBOARD,
        )
    except SQLAlchemyError as exc:
        logger.error("Database error in route_config flow: %s", exc)
        await query.edit_message_text(
            "❌ Error saving failover configuration. Please try again later.",
            reply_markup=_BACK_TO_ADMIN_KEYBOARD,
        )

    # Clean up flow state
    context.user_data.pop("routecfg_primary", None)
    context.user_data.pop("routecfg_backups", None)

    return ConversationHandler.END


async def _route_config_timeout(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    """Handle conversation timeout for route config flow."""
    context.user_data.pop("routecfg_primary", None)
    context.user_data.pop("routecfg_backups", None)
    context.user_data.pop("flow_state", None)

    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Route Config flow timed out due to inactivity.",
            reply_markup=_BACK_TO_ADMIN_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# Shared fallback handlers
# ===================================================================

async def _flow_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Cancel button — return to parent menu without saving."""
    query = update.callback_query
    await query.answer()

    # Clean up any route config state
    context.user_data.pop("routecfg_primary", None)
    context.user_data.pop("routecfg_backups", None)

    await query.edit_message_text(
        "❌ Cancelled. No changes were made.",
        reply_markup=_BACK_TO_MAIN_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# ConversationHandler factories
# ===================================================================

def build_set_route_handler() -> ConversationHandler:
    """Build the Set Route ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_set_route_entry, pattern=r"^menu:set_route$"),
        ],
        states={
            SELECT_ROUTE: [
                CallbackQueryHandler(
                    _set_route_select, pattern=r"^route:select:"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _set_route_timeout),
                CallbackQueryHandler(_set_route_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_flow_cancel, pattern=r"^flow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_route_config_handler() -> ConversationHandler:
    """Build the Route Config (trunk failover) ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _route_config_entry, pattern=r"^admin:route_config$"
            ),
        ],
        states={
            SELECT_PRIMARY: [
                CallbackQueryHandler(
                    _route_config_select_primary,
                    pattern=r"^routecfg:primary:",
                ),
            ],
            SELECT_BACKUPS: [
                CallbackQueryHandler(
                    _route_config_select_backup,
                    pattern=r"^routecfg:backup:",
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _route_config_timeout),
                CallbackQueryHandler(_route_config_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_flow_cancel, pattern=r"^flow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
