"""Central callback dispatcher for the button-driven menu system.

This module defines the regex patterns that separate menu-namespaced
callbacks from the existing Live_Control_Panel callbacks, and provides
the ``menu_router_callback`` function that PTB's ``CallbackQueryHandler``
invokes for every matching callback query.

Requirements: 3.1, 3.2, 3.3, 3.4, 3.5
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Optional

from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from ..database import get_session
from ..models import Agent, CallDetailRecord
from ..access_control import require_authorized
from .menu_registry import MENU_REGISTRY, ButtonDef
from .navigation import navigate_to_menu, edit_or_send
from .tutorial import (
    build_tutorial_topics_keyboard,
    tutorial_topic_handler,
    tutorial_step_handler,
)

if TYPE_CHECKING:
    from ..routing.failover_manager import RouteFailoverManager
    from ..tracking.call_tracker import CallTracker

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Regex patterns
# ---------------------------------------------------------------------------

MENU_PATTERN: re.Pattern[str] = re.compile(
    r"^(menu|admin|setup|tutorial|campaign|agent_mgmt|"
    r"recording|route|ivr|trunk|call|nav):"
)
"""Matches all namespaced menu callback prefixes (Req 3.1)."""

LIVE_PANEL_PATTERN: re.Pattern[str] = re.compile(
    r"^(mute|unmute|hold|hold_music|hold_cancel|resume|transfer|"
    r"hangup|voice_effect|translate|noop):"
)
"""Matches existing Live_Control_Panel callback prefixes (Req 3.4)."""


# ---------------------------------------------------------------------------
# Breadcrumb / back-callback lookup tables
# ---------------------------------------------------------------------------

_BREADCRUMB_PATHS: dict[str, list[str]] = {
    "main_menu": ["Main Menu"],
    "admin_panel": ["Main Menu", "Admin Panel"],
    "agent_mgmt": ["Main Menu", "Admin Panel", "Agent Management"],
    "campaigns": ["Main Menu", "Admin Panel", "Campaign Management"],
    "recordings": ["Main Menu", "Admin Panel", "Recordings"],
    "ivr_config": ["Main Menu", "Admin Panel", "IVR Config"],
    "tts_menu": ["Main Menu", "Admin Panel", "TTS Script Builder"],
    "call_mode": ["Main Menu", "Make a Call"],
}

_BACK_CALLBACKS: dict[str, Optional[str]] = {
    "main_menu": None,
    "admin_panel": "nav:main_menu",
    "agent_mgmt": "nav:admin_panel",
    "campaigns": "nav:admin_panel",
    "recordings": "nav:admin_panel",
    "ivr_config": "nav:admin_panel",
    "tts_menu": "nav:admin_panel",
    "call_mode": "nav:main_menu",
}


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def _find_button_def(callback_data: str) -> Optional[ButtonDef]:
    """Search ``MENU_REGISTRY`` for a :class:`ButtonDef` matching *callback_data*.

    Iterates over every menu in the registry and returns the first
    ``ButtonDef`` whose ``callback_data`` field equals the given string,
    or ``None`` if no match is found.
    """
    for buttons in MENU_REGISTRY.values():
        for btn in buttons:
            if btn.callback_data == callback_data:
                return btn
    return None


def _get_breadcrumb_path(menu_id: str) -> list[str]:
    """Return the breadcrumb path for *menu_id*.

    Falls back to ``["Main Menu", <menu_id>]`` for unknown menus.
    """
    return _BREADCRUMB_PATHS.get(menu_id, ["Main Menu", menu_id])


def _get_back_callback(menu_id: str) -> Optional[str]:
    """Return the back-button callback_data for *menu_id*, or ``None``."""
    return _BACK_CALLBACKS.get(menu_id)


# ---------------------------------------------------------------------------
# Shared helpers for action handlers
# ---------------------------------------------------------------------------

def _is_super_admin(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    try:
        return user_id == int(super_admin_id)
    except (ValueError, TypeError):
        return False


def _format_duration(seconds: int) -> str:
    """Format *seconds* as a human-readable duration string."""
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    return f"{minutes}m {secs}s"


# ---------------------------------------------------------------------------
# One-shot action handlers (Task 10.1)
# ---------------------------------------------------------------------------

async def _handle_action(
    action_name: str,
    query,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Dispatch a one-shot ``action:<name>`` to the appropriate handler.

    Parameters
    ----------
    action_name:
        The action identifier after the ``action:`` prefix
        (e.g. ``"status"``, ``"my_calls"``).
    query:
        The ``CallbackQuery`` that triggered the action.
    context:
        The ``CallbackContext`` carrying ``bot_data``.
    """
    if action_name == "status":
        await _action_status(query, context)
    elif action_name == "my_calls":
        await _action_my_calls(query, context)
    elif action_name in ("live_calls", "live_calls_refresh"):
        await _action_live_calls(query, context)
    elif action_name == "trunk_health":
        await _action_trunk_health(query, context)
    else:
        logger.warning("Unrecognized action: %s", action_name)
        await query.answer("❌ Unknown action", show_alert=True)


async def _action_status(
    query,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Display agent status with optional trunk health for admins.

    Requirements: 15.4
    """
    user_id = query.from_user.id
    lines = ["📊 *System Status*\n"]

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == user_id)
            )
            agent = result.scalar_one_or_none()
    except Exception:
        logger.exception("Database error in action:status")
        agent = None

    if agent:
        lines.append(
            f"*Agent:* {agent.username or 'N/A'}\n"
            f"*Authorized:* {'✅' if agent.is_authorized else '❌'}\n"
            f"*Phone:* 📱 {agent.phone_number or 'Not set'}\n"
            f"*Caller ID:* 📞 {agent.caller_id or 'Not set'}\n"
            f"*CID Name:* 📝 {agent.caller_id_name or 'Not set'}\n"
            f"*Route:* 🌐 {agent.route or 'Not set'}\n"
        )
    else:
        lines.append("_Agent not found in database._\n")

    # Active call count
    call_tracker: Optional["CallTracker"] = context.bot_data.get("call_tracker")
    if call_tracker is not None:
        active = await call_tracker.get_active_calls()
        lines.append(f"*Active Calls:* {len(active)}\n")

    # Trunk health (visible to Super_Admin)
    if _is_super_admin(user_id, context):
        failover_mgr: Optional["RouteFailoverManager"] = context.bot_data.get(
            "failover_manager"
        )
        if failover_mgr is not None:
            all_status = failover_mgr.get_all_status()
            if all_status:
                lines.append("*Trunk Health:*")
                for name, ts in all_status.items():
                    icon = "🟢" if ts.is_available else "🔴"
                    last_check_str = (
                        ts.last_check.strftime("%H:%M:%S")
                        if ts.last_check
                        else "never"
                    )
                    lines.append(
                        f"  {icon} `{name}` — last check {last_check_str}"
                    )
            else:
                lines.append("*Trunk Health:* No trunks configured")

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Back", callback_data="nav:main_menu")],
    ])
    await edit_or_send(query, "\n".join(lines), keyboard, context)


async def _action_my_calls(
    query,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Display the agent's own CDRs from the last 7 days.

    Requirements: 15.5
    """
    user_id = query.from_user.id
    days = 7
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    try:
        async with get_session() as session:
            result = await session.execute(
                select(CallDetailRecord)
                .where(
                    CallDetailRecord.agent_telegram_id == user_id,
                    CallDetailRecord.call_start >= cutoff,
                )
                .order_by(CallDetailRecord.call_start.desc())
                .limit(25)
            )
            cdrs = result.scalars().all()
    except Exception:
        logger.exception("Database error in action:my_calls")
        cdrs = []

    if not cdrs:
        text = f"📋 No call records found in the last {days} day(s)."
    else:
        lines = [f"📋 *Your Call History — last {days} day(s)* (max 25)\n"]
        for cdr in cdrs:
            start_str = (
                cdr.call_start.strftime("%Y-%m-%d %H:%M")
                if cdr.call_start
                else "N/A"
            )
            dur = _format_duration(cdr.duration_seconds or 0)
            lines.append(
                f"• `{cdr.call_id[:8]}…` | {start_str} | "
                f"{dur} | {cdr.disposition or 'unknown'}"
            )
        text = "\n".join(lines)

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Back", callback_data="nav:main_menu")],
    ])
    await edit_or_send(query, text, keyboard, context)


async def _action_live_calls(
    query,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Display all active calls from the Call_Tracker.

    Requirements: 13.1, 13.2, 13.3, 13.4
    """
    call_tracker: Optional["CallTracker"] = context.bot_data.get("call_tracker")

    if call_tracker is None:
        text = "❌ Call tracking is not available."
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Back", callback_data="nav:admin_panel")],
        ])
        await edit_or_send(query, text, keyboard, context)
        return

    active_calls = await call_tracker.get_active_calls()

    if not active_calls:
        text = "📞 No active calls at the moment."
    else:
        now = datetime.now(timezone.utc)
        lines = ["📞 *Active Calls*\n"]
        for idx, call in enumerate(active_calls, 1):
            elapsed = int((now - call.start_time).total_seconds())
            lines.append(
                f"{idx}. `{call.call_id[:8]}…`\n"
                f"   Agent: {call.agent_telegram_id}\n"
                f"   Target: {call.target_phone}\n"
                f"   Trunk: {call.trunk}\n"
                f"   Status: *{call.status}*\n"
                f"   Duration: {_format_duration(elapsed)}\n"
            )
        text = "\n".join(lines)

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Refresh", callback_data="admin:live_calls_refresh")],
        [InlineKeyboardButton("🔙 Back", callback_data="nav:admin_panel")],
    ])
    await edit_or_send(query, text, keyboard, context)


async def _action_trunk_health(
    query,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Display trunk health status from the failover manager.

    Requirements: 11.2
    """
    failover_mgr: Optional["RouteFailoverManager"] = context.bot_data.get(
        "failover_manager"
    )

    if failover_mgr is None:
        text = "❌ Trunk health monitoring is not available."
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Back", callback_data="nav:admin_panel")],
        ])
        await edit_or_send(query, text, keyboard, context)
        return

    all_status = failover_mgr.get_all_status()

    if not all_status:
        text = "💊 *Trunk Health*\n\nNo trunks configured."
    else:
        lines = ["💊 *Trunk Health*\n"]
        for name, ts in all_status.items():
            icon = "🟢" if ts.is_available else "🔴"
            status_label = "Available" if ts.is_available else "Unavailable"
            last_check_str = (
                ts.last_check.strftime("%Y-%m-%d %H:%M:%S UTC")
                if ts.last_check
                else "never"
            )
            lines.append(
                f"{icon} *{name}*\n"
                f"   Status: {status_label}\n"
                f"   Last check: {last_check_str}\n"
            )
        text = "\n".join(lines)

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Back", callback_data="nav:admin_panel")],
    ])
    await edit_or_send(query, text, keyboard, context)


# ---------------------------------------------------------------------------
# Main dispatcher
# ---------------------------------------------------------------------------

@require_authorized
async def menu_router_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Central dispatcher for all menu-namespaced callback queries.

    1. Answers the callback query immediately (Req 3.5).
    2. Parses the callback_data to determine the action.
    3. Dispatches to the appropriate handler based on the ``handler_id``
       prefix found in the registry, or handles ``nav:`` back-navigation
       directly.
    4. Logs and alerts on unrecognized callback data (Req 3.3).
    """
    query = update.callback_query
    if query is None:
        return

    # Always answer immediately to prevent Telegram timeout (Req 3.5)
    await query.answer()

    data = query.data or ""

    # ------------------------------------------------------------------
    # Handle nav: prefix — back navigation
    # ------------------------------------------------------------------
    if data.startswith("nav:"):
        target_menu = data[len("nav:"):]
        breadcrumb = _get_breadcrumb_path(target_menu)
        back_cb = _get_back_callback(target_menu)
        await navigate_to_menu(query, target_menu, context, breadcrumb, back_cb)
        return

    # ------------------------------------------------------------------
    # Handle tutorial: prefix — tutorial navigation
    # ------------------------------------------------------------------
    if data.startswith("tutorial:"):
        if data == "tutorial:topics":
            # Show the tutorial topics keyboard
            keyboard = build_tutorial_topics_keyboard(
                query.from_user.id, context,
            )
            await edit_or_send(
                query,
                "📖 *Tutorial*\n\nSelect a topic to learn about:",
                keyboard,
                context,
            )
            return

        if data.startswith("tutorial:topic:"):
            await tutorial_topic_handler(update, context)
            return

        if data.startswith("tutorial:step:"):
            await tutorial_step_handler(update, context)
            return

        # Unknown tutorial sub-command
        logger.warning("Unrecognized tutorial callback: %s", data)
        await query.answer("❌ Unknown tutorial action", show_alert=True)
        return

    # ------------------------------------------------------------------
    # Handle action: callbacks that bypass the registry (e.g. Refresh)
    # ------------------------------------------------------------------
    if data == "admin:live_calls_refresh":
        await _handle_action("live_calls_refresh", query, context)
        return

    # ------------------------------------------------------------------
    # Look up the ButtonDef in the registry
    # ------------------------------------------------------------------
    button_def = _find_button_def(data)

    if button_def is None:
        logger.warning("Unrecognized callback data: %s", data)
        await query.answer("❌ Unknown action", show_alert=True)
        return

    # ------------------------------------------------------------------
    # Access control: block non-admin users from admin-only buttons
    # ------------------------------------------------------------------
    if button_def.visibility == "admin":
        if not _is_super_admin(query.from_user.id, context):
            await query.answer(
                "🔒 This feature is restricted to administrators",
                show_alert=True,
            )
            return

    handler_id = button_def.handler_id or ""

    # ------------------------------------------------------------------
    # Dispatch based on handler_id prefix
    # ------------------------------------------------------------------

    if handler_id.startswith("submenu:"):
        # Navigate to a sub-menu
        submenu_id = handler_id[len("submenu:"):]
        breadcrumb = _get_breadcrumb_path(submenu_id)
        back_cb = _get_back_callback(submenu_id)
        await navigate_to_menu(query, submenu_id, context, breadcrumb, back_cb)
        return

    if handler_id.startswith("action:"):
        # One-shot action — dispatch to the appropriate handler
        action_name = handler_id[len("action:"):]
        await _handle_action(action_name, query, context)
        return

    if handler_id.startswith("flow:"):
        # Conversation flows are triggered by ConversationHandler entry
        # points registered in group 2.  The router just acknowledges.
        return

    if handler_id.startswith("tutorial:"):
        # Tutorial button from registry — show topics keyboard
        keyboard = build_tutorial_topics_keyboard(
            query.from_user.id, context,
        )
        await edit_or_send(
            query,
            "📖 *Tutorial*\n\nSelect a topic to learn about:",
            keyboard,
            context,
        )
        return

    if handler_id == "call_mode":
        # Navigate to the call mode selector sub-menu
        breadcrumb = _get_breadcrumb_path("call_mode")
        back_cb = _get_back_callback("call_mode")
        await navigate_to_menu(query, "call_mode", context, breadcrumb, back_cb)
        return

    # ------------------------------------------------------------------
    # Fallback — unrecognized handler_id
    # ------------------------------------------------------------------
    logger.warning(
        "Unrecognized handler_id %r for callback_data %r",
        handler_id,
        data,
    )
    await query.answer("❌ Unknown action", show_alert=True)
