"""Telegram command handlers for Trial Call Center Bot.

Provides all slash-command handlers for agents and the Super_Admin,
including call management, recording access, CDR queries, trunk
failover configuration, and live-call monitoring.

All database access uses the async ``get_session()`` context manager.

Requirements: 1.4, 8.3, 14.2, 14.3, 15.4, 15.5, 15.6, 15.7, 15.8,
              16.1, 16.7
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Optional

from sqlalchemy import select, func as sa_func
from sqlalchemy.exc import SQLAlchemyError
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from ..database import get_session
from ..models import (
    Agent,
    CallDetailRecord,
    Campaign,
    IVRBridgeConfigModel,
    Lead,
    Recording,
    TrunkFailoverConfig,
)
from ..utils.validators import validate_phone_number
from ..menus.keyboards import build_keyboard_from_registry
from ..access_control import require_authorized, require_super_admin

if TYPE_CHECKING:
    from ..dialer.lead_manager import LeadManager
    from ..dialer.press1_dialer import Press1Dialer
    from ..routing.failover_manager import RouteFailoverManager
    from ..routing.trunk_health import TrunkHealthMonitor
    from ..telephony.recording_manager import RecordingManager
    from ..tracking.call_tracker import CallTracker

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_super_admin(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    try:
        return user_id == int(super_admin_id)
    except (ValueError, TypeError):
        return False


def _format_duration(seconds: int) -> str:
    """Format *seconds* as ``HH:MM:SS`` or ``MM:SS``."""
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    return f"{minutes}m {secs}s"


async def _get_agent(telegram_id: int) -> Optional[Agent]:
    """Fetch an agent by Telegram ID using an async session."""
    async with get_session() as session:
        result = await session.execute(
            select(Agent).where(Agent.telegram_id == telegram_id)
        )
        return result.scalar_one_or_none()


# ---------------------------------------------------------------------------
# /help
# ---------------------------------------------------------------------------

@require_authorized
async def help_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Show available menu buttons organized by category."""
    is_admin = _is_super_admin(update.effective_user.id, context)

    text = (
        "📖 *Trial Call Center — Feature Guide*\n"
        "─────────────────────\n\n"
        "*Agent Features:*\n"
        "📞 *Make a Call* — Place a direct call or start a campaign\n"
        "📱 *Set Phone* — Register your SIP phone number\n"
        "📞 *Set Caller ID* — Set outbound caller ID number\n"
        "📝 *Set CID Name* — Set caller ID display name\n"
        "🌐 *Set Route* — Choose your trunk route (M/R/B)\n"
        "📋 *My Calls* — View your recent call history\n"
        "📊 *Status* — View your current configuration\n"
        "⚡ *Quick Setup* — Guided first-time configuration\n"
        "📖 *Tutorial* — Interactive feature walkthroughs\n"
    )

    if is_admin:
        text += (
            "\n*Admin Panel:*\n"
            "👥 *Agent Management* — View, edit, reset, delete agents\n"
            "📞 *Live Calls* — Monitor all active calls in real time\n"
            "📋 *Call History* — Query CDRs by date range\n"
            "🎙️ *Recordings* — Browse, filter, and purge recordings\n"
            "🔀 *Route Config* — Configure trunk failover routes\n"
            "📊 *Campaign Management* — Create and control campaigns\n"
            "🔧 *IVR Config* — Create and edit IVR menus\n"
            "💊 *Trunk Health* — View trunk availability status\n"
        )

    text += (
        "\n💡 Use /start to open the Main Menu, "
        "or press the buttons below."
    )

    await update.message.reply_text(
        text,
        parse_mode="Markdown",
        reply_markup=build_keyboard_from_registry(
            "main_menu", update.effective_user.id, context,
        ),
    )


# ---------------------------------------------------------------------------
# /start
# ---------------------------------------------------------------------------

async def start_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Start command — initialise user in database."""
    try:
        user = update.effective_user

        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(Agent.telegram_id == user.id)
            )
            agent = result.scalar_one_or_none()

            if not agent:
                agent = Agent(
                    telegram_id=user.id,
                    username=user.username,
                    is_authorized=(
                        user.id == int(context.bot_data.get("SUPER_ADMIN_ID", 0))
                    ),
                )
                session.add(agent)
                await session.commit()
                await session.refresh(agent)

        await update.message.reply_text(
            "🎯 *Welcome to Trial Call Center* 🎯\n\n"
            "Your professional call management solution\n"
            "─────────────────────\n\n"
            f"*Status:* {'✅ Authorized' if agent.is_authorized else '❌ Unauthorized'}\n"
            f"*Phone:* 📱 {agent.phone_number or 'Not set'}\n"
            f"*Caller ID:* 📞 {agent.caller_id or 'Not set'}\n"
            f"*CID Name:* 📝 {agent.caller_id_name or 'Not set'}\n"
            f"*Route:* 🌐 {agent.route or 'Not set'}\n\n"
            "Use the menu below to get started:",
            parse_mode="Markdown",
            reply_markup=build_keyboard_from_registry(
                "main_menu", user.id, context,
            ),
        )
    except Exception as exc:
        logger.error("Error in start command: %s", exc)
        await update.message.reply_text(
            "An error occurred. Please try again later."
        )


# ---------------------------------------------------------------------------
# /call
# ---------------------------------------------------------------------------

@require_authorized
async def call_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Make an outbound call."""
    if not context.args:
        await update.message.reply_text(
            "📞 *Make a Call*\n\n"
            "Please provide the number to call:\n"
            "`/call +1234567890`\n\n"
            "• Must be in E.164 format\n"
            "• Include country code\n"
            "• No spaces or special characters",
            parse_mode="Markdown",
        )
        return

    target_number = context.args[0]

    if not validate_phone_number(target_number):
        await update.message.reply_text(
            "❌ Invalid phone number format.\n\n"
            "Please use E.164 format:\n"
            "Example: `/call +1234567890`",
            parse_mode="Markdown",
        )
        return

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
                    "❌ Error: Agent not found in database."
                )
                return

            if not agent.is_authorized:
                await update.message.reply_text(
                    "❌ Error: You are not authorized to make calls."
                )
                return

            if not agent.phone_number:
                await update.message.reply_text(
                    "❌ Error: Please set your phone number first using /setphone"
                )
                return

            if not agent.route:
                await update.message.reply_text(
                    "❌ Error: Please select a route first using /route"
                )
                return

            # Snapshot values before leaving the session block
            agent_phone = agent.phone_number
            agent_route = agent.route
            caller_id = agent.caller_id or agent.phone_number
            caller_id_name = agent.caller_id_name or caller_id

        # Get call manager
        call_manager = context.bot_data.get("call_manager")
        if not call_manager:
            await update.message.reply_text(
                "❌ Error: Call system is not available. Please try again later."
            )
            return

        # Determine trunk based on route
        trunk_map = {
            "M": "main-trunk",
            "R": "max-trunk",
            "B": "max-trunk",
            "G": "gold-trunk",
        }
        trunk = trunk_map.get(agent_route, "main-trunk")

        # Send initial status
        status_message = await update.message.reply_text(
            "📞 *Initiating Call*\n\n"
            f"• *Agent:* `{agent_phone}`\n"
            f"• *Target:* `{target_number}`\n"
            f"• *Route:* {agent_route} Route\n"
            f"• *Status:* Calling your number...\n\n"
            "_Please answer your phone when it rings._",
            parse_mode="Markdown",
        )

        # Initiate the call
        response = await call_manager.initiate_call(
            agent_number=agent_phone,
            target_number=target_number,
            trunk=trunk,
            caller_id=caller_id,
            caller_id_name=caller_id_name,
            agent_telegram_id=update.effective_user.id,
        )

        if not response["success"]:
            await status_message.edit_text(
                "❌ *Call Failed*\n\n"
                f"Error: {response.get('message', 'Unknown error')}\n\n"
                "Please try again later.",
                parse_mode="Markdown",
            )
            return

        context.user_data["current_call_id"] = response["call_id"]

        await status_message.edit_text(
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

    except SQLAlchemyError as exc:
        logger.error("Database error in call command: %s", exc)
        await update.message.reply_text(
            "❌ Error accessing database. Please try again later."
        )
    except Exception as exc:
        logger.error("Error in call command: %s", exc)
        await update.message.reply_text(
            "❌ An error occurred. Please try again later."
        )


# ---------------------------------------------------------------------------
# /setphone
# ---------------------------------------------------------------------------

@require_authorized
async def setphone_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Set agent's phone number."""
    if not context.args:
        await update.message.reply_text(
            "📱 *Set Phone Number*\n\n"
            "Please provide your phone number in E.164 format:\n"
            "`/setphone +1234567890`\n\n"
            "• Must include country code\n"
            "• Only numbers and + symbol allowed",
            parse_mode="Markdown",
        )
        return

    phone_number = context.args[0]

    if not validate_phone_number(phone_number):
        await update.message.reply_text(
            "❌ Invalid phone number format.\n\n"
            "Please use E.164 format:\n"
            "Example: `/setphone +1234567890`",
            parse_mode="Markdown",
        )
        return

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(
                    Agent.telegram_id == update.effective_user.id
                )
            )
            agent = result.scalar_one_or_none()

            if agent:
                agent.phone_number = phone_number
                await session.commit()
                await update.message.reply_text(
                    "✅ Phone number updated successfully!\n\n"
                    f"📱 New number: `{phone_number}`\n\n"
                    "💡 Tip: You can also access this from Main Menu > Set Phone",
                    parse_mode="Markdown",
                )
            else:
                await update.message.reply_text(
                    "❌ Error: Agent not found in database."
                )
    except SQLAlchemyError as exc:
        logger.error("Database error in setphone command: %s", exc)
        await update.message.reply_text(
            "❌ Error updating phone number. Please try again later."
        )


# ---------------------------------------------------------------------------
# /route
# ---------------------------------------------------------------------------

@require_authorized
async def route_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Set agent's route."""
    if not context.args:
        await update.message.reply_text(
            "🌐 *Set Route*\n\n"
            "Please specify your route:\n"
            "`/route M`, `/route R`, or `/route B`\n"
            "`/route Main`, `/route Red`, or `/route Black`\n\n"
            "• M/Main = Main Route\n"
            "• R/Red = Red Route\n"
            "• B/Black = Black Route",
            parse_mode="Markdown",
        )
        return

    route_arg = context.args[0].lower()

    route_map = {
        "m": "M", "main": "M",
        "r": "R", "red": "R",
        "b": "B", "black": "B",
        "g": "G", "gold": "G",
    }
    route = route_map.get(route_arg)

    if route is None:
        await update.message.reply_text(
            "❌ Invalid route.\n\n"
            "Please use:\n"
            "• `/route M` or `/route Main` for Main Route\n"
            "• `/route R` or `/route Red` for Red Route\n"
            "• `/route B` or `/route Black` for Black Route",
            parse_mode="Markdown",
        )
        return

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
                    "❌ Error: Agent not found in database."
                )
                return

            if not agent.is_authorized:
                await update.message.reply_text(
                    "❌ Error: You are not authorized to set a route."
                )
                return

            agent.route = route
            await session.commit()

        route_name = {
            "M": "Main",
            "R": "Red",
            "B": "Black",
            "G": "Gold",
        }.get(route)
        await update.message.reply_text(
            f"✅ Route updated successfully!\n\n"
            f"🌐 New Route: *{route_name}*\n\n"
            "💡 Tip: You can also access this from Main Menu > Set Route",
            parse_mode="Markdown",
        )
    except SQLAlchemyError as exc:
        logger.error("Database error in route command: %s", exc)
        await update.message.reply_text(
            "❌ Error updating route. Please try again later."
        )


# ---------------------------------------------------------------------------
# /setcallerid — set outbound caller ID number
# ---------------------------------------------------------------------------

@require_authorized
async def setcallerid_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Set agent's outbound caller ID number."""
    if not context.args:
        await update.message.reply_text(
            "📞 *Set Caller ID Number*\n\n"
            "Usage: `/setcallerid +1234567890`\n\n"
            "This is the phone number shown to the person you call.\n"
            "Must be in E.164 format (+ followed by digits).\n\n"
            "To also set a display name (e.g. 'Chase Bank ATM'),\n"
            "use `/setcidname Your Display Name`",
            parse_mode="Markdown",
        )
        return

    caller_id = context.args[0]

    if not validate_phone_number(caller_id):
        await update.message.reply_text(
            "❌ Invalid caller ID format.\n\n"
            "Must be a valid phone number in E.164 format:\n"
            "Example: `/setcallerid +1234567890`",
            parse_mode="Markdown",
        )
        return

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(
                    Agent.telegram_id == update.effective_user.id
                )
            )
            agent = result.scalar_one_or_none()

            if agent:
                agent.caller_id = caller_id
                await session.commit()
                await update.message.reply_text(
                    f"✅ Caller ID number updated!\n\n"
                    f"📞 New CID: `{caller_id}`\n"
                    f"📝 Display Name: {agent.caller_id_name or 'Not set'}\n\n"
                    "💡 Tip: You can also access this from Main Menu > Set Caller ID",
                    parse_mode="Markdown",
                )
            else:
                await update.message.reply_text(
                    "❌ Error: Agent not found. Use /start first."
                )
    except SQLAlchemyError as exc:
        logger.error("Database error in setcallerid command: %s", exc)
        await update.message.reply_text(
            "❌ Error updating caller ID. Please try again later."
        )


# ---------------------------------------------------------------------------
# /setcidname — set caller ID display name (string)
# ---------------------------------------------------------------------------

@require_authorized
async def setcidname_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Set agent's caller ID display name (the text shown on the recipient's phone)."""
    if not context.args:
        await update.message.reply_text(
            "📝 *Set Caller ID Display Name*\n\n"
            "Usage: `/setcidname Your Business Name`\n\n"
            "Examples:\n"
            "• `/setcidname Chase Bank ATM`\n"
            "• `/setcidname Acme Corp Support`\n"
            "• `/setcidname John Smith`\n\n"
            "⚠️ Note: Whether the recipient sees this name depends\n"
            "on the carrier. Many carriers do their own CNAM lookup\n"
            "based on the number, which may override your display name.",
            parse_mode="Markdown",
        )
        return

    display_name = " ".join(context.args)

    if len(display_name) > 50:
        await update.message.reply_text(
            "❌ Display name too long (max 50 characters)."
        )
        return

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Agent).where(
                    Agent.telegram_id == update.effective_user.id
                )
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
                    f'`"{display_name}" <{agent.caller_id or "number"}>`\n\n'
                    "💡 Tip: You can also access this from Main Menu > Set CID Name",
                    parse_mode="Markdown",
                )
            else:
                await update.message.reply_text(
                    "❌ Error: Agent not found. Use /start first."
                )
    except SQLAlchemyError as exc:
        logger.error("Database error in setcidname command: %s", exc)
        await update.message.reply_text(
            "❌ Error updating display name. Please try again later."
        )


# ---------------------------------------------------------------------------
# /livecalls  (Super_Admin)  — Requirement 8.3
# ---------------------------------------------------------------------------

@require_super_admin
async def livecalls_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Display all active calls with status and elapsed duration."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    call_tracker: Optional["CallTracker"] = context.bot_data.get("call_tracker")
    if call_tracker is None:
        await update.message.reply_text("❌ Call tracking is not available.")
        return

    active_calls = await call_tracker.get_active_calls()

    if not active_calls:
        await update.message.reply_text("📞 No active calls at the moment.")
        return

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

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


# ---------------------------------------------------------------------------
# /callhistory [days]  (Super_Admin)  — Requirement 14.2
# ---------------------------------------------------------------------------

@require_super_admin
async def callhistory_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Query CDRs by date range and display them."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    days = 7  # default
    if context.args:
        try:
            days = int(context.args[0])
            if days <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid number of days. Usage: `/callhistory 7`",
                parse_mode="Markdown",
            )
            return

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    try:
        async with get_session() as session:
            result = await session.execute(
                select(CallDetailRecord)
                .where(CallDetailRecord.call_start >= cutoff)
                .order_by(CallDetailRecord.call_start.desc())
                .limit(50)
            )
            cdrs = result.scalars().all()

        if not cdrs:
            await update.message.reply_text(
                f"📋 No call records found in the last {days} day(s)."
            )
            return

        lines = [f"📋 *Call History — last {days} day(s)* (max 50)\n"]
        for cdr in cdrs:
            start_str = (
                cdr.call_start.strftime("%Y-%m-%d %H:%M")
                if cdr.call_start
                else "N/A"
            )
            dur = _format_duration(cdr.duration_seconds or 0)
            lines.append(
                f"• `{cdr.call_id[:8]}…` | {start_str} | "
                f"{dur} | {cdr.disposition or 'unknown'} | "
                f"Agent {cdr.agent_telegram_id}"
            )

        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

    except SQLAlchemyError as exc:
        logger.error("Database error in callhistory command: %s", exc)
        await update.message.reply_text(
            "❌ Error querying call history. Please try again later."
        )


# ---------------------------------------------------------------------------
# /recordings [agent_id] [days]  (Super_Admin)  — Requirement 15.4
# ---------------------------------------------------------------------------

@require_super_admin
async def recordings_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """List recordings filtered by agent and/or date range."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    agent_filter: Optional[int] = None
    days = 7  # default

    args = list(context.args or [])
    if len(args) >= 1:
        try:
            agent_filter = int(args[0])
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid agent ID. Usage: `/recordings [agent_id] [days]`",
                parse_mode="Markdown",
            )
            return
    if len(args) >= 2:
        try:
            days = int(args[1])
            if days <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid number of days. Usage: `/recordings [agent_id] [days]`",
                parse_mode="Markdown",
            )
            return

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    try:
        async with get_session() as session:
            stmt = (
                select(Recording)
                .where(Recording.created_at >= cutoff)
                .order_by(Recording.created_at.desc())
                .limit(50)
            )
            if agent_filter is not None:
                stmt = stmt.where(
                    Recording.agent_telegram_id == agent_filter
                )

            result = await session.execute(stmt)
            recs = result.scalars().all()

        if not recs:
            await update.message.reply_text(
                f"🎙️ No recordings found in the last {days} day(s)."
            )
            return

        lines = [f"🎙️ *Recordings — last {days} day(s)* (max 50)\n"]
        for rec in recs:
            created = (
                rec.created_at.strftime("%Y-%m-%d %H:%M")
                if rec.created_at
                else "N/A"
            )
            dur = _format_duration(rec.duration_seconds or 0)
            size_kb = (rec.file_size_bytes or 0) // 1024
            lines.append(
                f"• `{rec.recording_id[:8]}…` | {created} | "
                f"{dur} | {size_kb} KB | Agent {rec.agent_telegram_id}"
            )

        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

    except SQLAlchemyError as exc:
        logger.error("Database error in recordings command: %s", exc)
        await update.message.reply_text(
            "❌ Error querying recordings. Please try again later."
        )


# ---------------------------------------------------------------------------
# /purgerecordings <days>  (Super_Admin)  — Requirement 15.7
# ---------------------------------------------------------------------------

@require_super_admin
async def purgerecordings_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Bulk-delete recordings older than *days* days with confirmation."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    if not context.args:
        await update.message.reply_text(
            "🗑️ *Purge Recordings*\n\n"
            "Usage: `/purgerecordings <days>`\n"
            "Example: `/purgerecordings 30` — delete recordings older than 30 days",
            parse_mode="Markdown",
        )
        return

    try:
        days = int(context.args[0])
        if days <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Please provide a positive number of days.\n"
            "Example: `/purgerecordings 30`",
            parse_mode="Markdown",
        )
        return

    # Check how many recordings would be affected
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    try:
        async with get_session() as session:
            result = await session.execute(
                select(sa_func.count())
                .select_from(Recording)
                .where(Recording.created_at < cutoff)
            )
            count = result.scalar() or 0

        if count == 0:
            await update.message.reply_text(
                f"✅ No recordings older than {days} days to purge."
            )
            return

        # Store pending purge in user_data for confirmation
        context.user_data["pending_purge_days"] = days
        context.user_data["pending_purge_count"] = count

        await update.message.reply_text(
            f"⚠️ *Confirm Purge*\n\n"
            f"This will permanently delete *{count}* recording(s) "
            f"older than *{days}* days.\n\n"
            f"Send `/confirmpurge` to proceed or ignore to cancel.",
            parse_mode="Markdown",
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in purgerecordings command: %s", exc)
        await update.message.reply_text(
            "❌ Error checking recordings. Please try again later."
        )


# ---------------------------------------------------------------------------
# /confirmpurge  (Super_Admin)  — companion to /purgerecordings
# ---------------------------------------------------------------------------

@require_super_admin
async def confirmpurge_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Execute a previously requested recording purge."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    days = context.user_data.pop("pending_purge_days", None)
    expected_count = context.user_data.pop("pending_purge_count", None)

    if days is None:
        await update.message.reply_text(
            "❌ No pending purge request. Use `/purgerecordings <days>` first.",
            parse_mode="Markdown",
        )
        return

    recording_manager: Optional["RecordingManager"] = context.bot_data.get(
        "recording_manager"
    )
    if recording_manager is None:
        await update.message.reply_text("❌ Recording manager is not available.")
        return

    await update.message.reply_text("🗑️ Purging recordings… please wait.")

    try:
        deleted = await recording_manager.purge_older_than(days)
        await update.message.reply_text(
            f"✅ Purge complete. *{deleted}* recording(s) deleted.",
            parse_mode="Markdown",
        )
    except Exception as exc:
        logger.error("Error during recording purge: %s", exc)
        await update.message.reply_text(
            "❌ An error occurred during the purge. Check logs for details."
        )


# ---------------------------------------------------------------------------
# /routeconfig <primary> <backup1,backup2,...>  (Super_Admin)  — Req 16.1
# ---------------------------------------------------------------------------

@require_super_admin
async def routeconfig_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Configure a failover chain for a primary trunk."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    if not context.args or len(context.args) < 2:
        await update.message.reply_text(
            "🔀 *Route Failover Configuration*\n\n"
            "Usage: `/routeconfig <primary> <backup1,backup2,...>`\n"
            "Example: `/routeconfig main-trunk red-trunk,black-trunk`\n\n"
            "This sets the failover order: main → red → black",
            parse_mode="Markdown",
        )
        return

    primary = context.args[0]
    backups = [b.strip() for b in context.args[1].split(",") if b.strip()]

    if not backups:
        await update.message.reply_text(
            "❌ Please provide at least one backup trunk, separated by commas."
        )
        return

    # Apply to in-memory failover manager
    failover_mgr: Optional["RouteFailoverManager"] = context.bot_data.get(
        "failover_manager"
    )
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
                config.configured_by = update.effective_user.id
            else:
                config = TrunkFailoverConfig(
                    primary_trunk=primary,
                    backup_trunks_json=json.dumps(backups),
                    configured_by=update.effective_user.id,
                )
                session.add(config)

            await session.commit()

        chain_str = " → ".join([primary, *backups])
        await update.message.reply_text(
            f"✅ Failover chain configured:\n`{chain_str}`",
            parse_mode="Markdown",
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in routeconfig command: %s", exc)
        await update.message.reply_text(
            "❌ Error saving failover configuration. Please try again later."
        )


# ---------------------------------------------------------------------------
# /status  (enhanced)  — Requirement 16.7
# ---------------------------------------------------------------------------

@require_authorized
async def status_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Show system status including trunk health."""
    lines = ["📊 *System Status*\n"]

    # Agent info
    agent = await _get_agent(update.effective_user.id)
    if agent:
        lines.append(
            f"*Agent:* {agent.username or 'N/A'}\n"
            f"*Authorized:* {'✅' if agent.is_authorized else '❌'}\n"
            f"*Route:* {agent.route or 'Not set'}\n"
        )

    # Active call count
    call_tracker: Optional["CallTracker"] = context.bot_data.get("call_tracker")
    if call_tracker is not None:
        active = await call_tracker.get_active_calls()
        lines.append(f"*Active Calls:* {len(active)}\n")

    # Trunk health (visible to Super_Admin)
    if _is_super_admin(update.effective_user.id, context):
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

    lines.append("\n💡 Tip: You can also access this from Main Menu > Status")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


# ---------------------------------------------------------------------------
# /myrecordings  (Agent self-service)  — Requirement 15.8
# ---------------------------------------------------------------------------

@require_authorized
async def myrecordings_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """List the calling agent's own recordings."""
    telegram_id = update.effective_user.id

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Recording)
                .where(Recording.agent_telegram_id == telegram_id)
                .order_by(Recording.created_at.desc())
                .limit(25)
            )
            recs = result.scalars().all()

        if not recs:
            await update.message.reply_text(
                "🎙️ You have no recordings yet.\n\n"
                "💡 Tip: You can also access this from Main Menu > Admin Panel > Recordings"
            )
            return

        lines = ["🎙️ *Your Recordings* (latest 25)\n"]
        for rec in recs:
            created = (
                rec.created_at.strftime("%Y-%m-%d %H:%M")
                if rec.created_at
                else "N/A"
            )
            dur = _format_duration(rec.duration_seconds or 0)
            lines.append(
                f"• `{rec.recording_id[:8]}…` | {created} | {dur}"
            )

        lines.append("\n💡 Tip: You can also access this from Main Menu > Admin Panel > Recordings")
        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

    except SQLAlchemyError as exc:
        logger.error("Database error in myrecordings command: %s", exc)
        await update.message.reply_text(
            "❌ Error retrieving your recordings. Please try again later."
        )


# ---------------------------------------------------------------------------
# /mycalls  (Agent self-service)  — Requirement 14.3
# ---------------------------------------------------------------------------

@require_authorized
async def mycalls_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """List the calling agent's own CDRs."""
    telegram_id = update.effective_user.id

    days = 7
    if context.args:
        try:
            days = int(context.args[0])
            if days <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "❌ Invalid number of days. Usage: `/mycalls [days]`",
                parse_mode="Markdown",
            )
            return

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    try:
        async with get_session() as session:
            result = await session.execute(
                select(CallDetailRecord)
                .where(
                    CallDetailRecord.agent_telegram_id == telegram_id,
                    CallDetailRecord.call_start >= cutoff,
                )
                .order_by(CallDetailRecord.call_start.desc())
                .limit(25)
            )
            cdrs = result.scalars().all()

        if not cdrs:
            await update.message.reply_text(
                f"📋 No call records found in the last {days} day(s).\n\n"
                "💡 Tip: You can also access this from Main Menu > My Calls"
            )
            return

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

        lines.append("\n💡 Tip: You can also access this from Main Menu > My Calls")
        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

    except SQLAlchemyError as exc:
        logger.error("Database error in mycalls command: %s", exc)
        await update.message.reply_text(
            "❌ Error retrieving your call history. Please try again later."
        )


# ---------------------------------------------------------------------------
# /newcampaign <name> <trunk> <caller_id> <ivr_prompt>  (Super_Admin)
# Requirements: 6.9, 7.3
# ---------------------------------------------------------------------------

@require_super_admin
async def newcampaign_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Create a new Press-1 dialing campaign."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    if not context.args or len(context.args) < 4:
        await update.message.reply_text(
            "📋 *New Campaign*\n\n"
            "Usage: `/newcampaign <name> <trunk> <caller_id> <ivr_prompt>`\n"
            "Example: `/newcampaign SalesCampaign main-trunk +15551234567 sound:campaign-prompt`\n\n"
            "• name — campaign display name (no spaces)\n"
            "• trunk — PJSIP trunk name\n"
            "• caller\\_id — outbound caller ID (E.164)\n"
            "• ivr\\_prompt — audio file URI for the IVR prompt",
            parse_mode="Markdown",
        )
        return

    name = context.args[0]
    trunk = context.args[1]
    caller_id = context.args[2]
    ivr_prompt = context.args[3]

    try:
        async with get_session() as session:
            campaign = Campaign(
                name=name,
                status="idle",
                trunk=trunk,
                caller_id=caller_id,
                ivr_prompt_file=ivr_prompt,
                created_by=update.effective_user.id,
            )
            session.add(campaign)
            await session.commit()
            await session.refresh(campaign)
            campaign_id = campaign.id

        await update.message.reply_text(
            f"✅ *Campaign Created*\n\n"
            f"• *ID:* {campaign_id}\n"
            f"• *Name:* {name}\n"
            f"• *Trunk:* {trunk}\n"
            f"• *Caller ID:* `{caller_id}`\n"
            f"• *IVR Prompt:* {ivr_prompt}\n"
            f"• *Status:* idle\n\n"
            f"Upload a CSV file to add leads, then use "
            f"`/startcampaign {campaign_id}` to begin dialing.",
            parse_mode="Markdown",
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in newcampaign command: %s", exc)
        await update.message.reply_text(
            "❌ Error creating campaign. Please try again later."
        )


# ---------------------------------------------------------------------------
# CSV upload handler  (Super_Admin)  — Requirements: 7.1, 7.2, 7.5
# ---------------------------------------------------------------------------

@require_super_admin
async def csv_upload_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle CSV document uploads for lead list import.

    The Super_Admin must first set the target campaign via
    ``context.user_data["active_campaign_id"]`` or pass it as the
    document caption (e.g. send the CSV with caption ``campaign_id:3``).
    """
    if not _is_super_admin(update.effective_user.id, context):
        # Silently ignore non-admin uploads
        return

    document = update.message.document
    if document is None:
        return

    # Determine campaign_id from caption or user_data
    campaign_id: Optional[int] = None

    caption = (update.message.caption or "").strip()
    if caption.lower().startswith("campaign_id:"):
        try:
            campaign_id = int(caption.split(":", 1)[1].strip())
        except (ValueError, IndexError):
            pass

    if campaign_id is None:
        campaign_id = context.user_data.get("active_campaign_id")

    if campaign_id is None:
        await update.message.reply_text(
            "❌ *Campaign ID required*\n\n"
            "Please send the CSV with a caption like:\n"
            "`campaign_id:3`\n\n"
            "Or set the active campaign first.",
            parse_mode="Markdown",
        )
        return

    # Verify campaign exists
    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

        if campaign is None:
            await update.message.reply_text(
                f"❌ Campaign with ID {campaign_id} not found."
            )
            return
    except SQLAlchemyError as exc:
        logger.error("Database error checking campaign: %s", exc)
        await update.message.reply_text(
            "❌ Error verifying campaign. Please try again later."
        )
        return

    # Download the CSV file
    try:
        file = await document.get_file()
        file_bytes = await file.download_as_bytearray()
        file_content = file_bytes.decode("utf-8")
    except Exception as exc:
        logger.error("Error downloading CSV file: %s", exc)
        await update.message.reply_text(
            "❌ Error downloading the CSV file. Please try again."
        )
        return

    # Import via LeadManager
    lead_manager: Optional["LeadManager"] = context.bot_data.get("lead_manager")
    if lead_manager is None:
        await update.message.reply_text("❌ Lead manager is not available.")
        return

    try:
        summary = await lead_manager.import_csv(campaign_id, file_content)

        await update.message.reply_text(
            f"✅ *CSV Import Complete*\n\n"
            f"• *Campaign:* {campaign.name} (ID: {campaign_id})\n"
            f"• *Imported:* {summary.imported}\n"
            f"• *Rejected (invalid):* {summary.rejected}\n"
            f"• *Duplicates skipped:* {summary.duplicates}",
            parse_mode="Markdown",
        )

    except Exception as exc:
        logger.error("Error importing CSV for campaign %d: %s", campaign_id, exc)
        await update.message.reply_text(
            "❌ Error importing CSV. Please check the file format and try again."
        )


# ---------------------------------------------------------------------------
# /campaignstatus <campaign_id>  — Requirements: 7.4
# ---------------------------------------------------------------------------

@require_super_admin
async def campaignstatus_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Show lead counts by status for a campaign."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    if not context.args:
        await update.message.reply_text(
            "📊 *Campaign Status*\n\n"
            "Usage: `/campaignstatus <campaign_id>`\n"
            "Example: `/campaignstatus 1`",
            parse_mode="Markdown",
        )
        return

    try:
        campaign_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid campaign ID. Please provide a number.\n"
            "Usage: `/campaignstatus <campaign_id>`",
            parse_mode="Markdown",
        )
        return

    try:
        # Fetch campaign info
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

        if campaign is None:
            await update.message.reply_text(
                f"❌ Campaign with ID {campaign_id} not found."
            )
            return

        # Get lead counts by status
        async with get_session() as session:
            result = await session.execute(
                select(Lead.status, sa_func.count(Lead.id))
                .where(Lead.campaign_id == campaign_id)
                .group_by(Lead.status)
            )
            status_counts = {status: count for status, count in result.all()}

        total = sum(status_counts.values())

        lines = [
            f"📊 *Campaign Status: {campaign.name}*\n",
            f"• *ID:* {campaign.id}",
            f"• *Status:* {campaign.status}",
            f"• *Trunk:* {campaign.trunk}",
            f"• *Total Leads:* {total}\n",
            "*Lead Breakdown:*",
        ]

        status_icons = {
            "pending": "⏳",
            "dialed": "📞",
            "answered": "✅",
            "no-response": "🔇",
            "failed": "❌",
            "completed": "✔️",
        }

        if status_counts:
            for status, count in sorted(status_counts.items()):
                icon = status_icons.get(status, "•")
                lines.append(f"  {icon} {status}: {count}")
        else:
            lines.append("  No leads imported yet.")

        await update.message.reply_text("\n".join(lines), parse_mode="Markdown")

    except SQLAlchemyError as exc:
        logger.error("Database error in campaignstatus command: %s", exc)
        await update.message.reply_text(
            "❌ Error querying campaign status. Please try again later."
        )


# ---------------------------------------------------------------------------
# /startcampaign <campaign_id>  (Super_Admin)  — Requirements: 6.9
# ---------------------------------------------------------------------------

@require_super_admin
async def startcampaign_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Start a dialing campaign."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    if not context.args:
        await update.message.reply_text(
            "▶️ *Start Campaign*\n\n"
            "Usage: `/startcampaign <campaign_id>`\n"
            "Example: `/startcampaign 1`",
            parse_mode="Markdown",
        )
        return

    try:
        campaign_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid campaign ID. Please provide a number.",
        )
        return

    # Fetch campaign from DB
    try:
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()

        if campaign is None:
            await update.message.reply_text(
                f"❌ Campaign with ID {campaign_id} not found."
            )
            return

        trunk = campaign.trunk
        caller_id = campaign.caller_id
        assigned_agent_id = campaign.assigned_agent_telegram_id or 0
        assigned_agent_phone = None
        callback_message = campaign.callback_message or (
            "Thank you for your interest. An agent will call you back shortly."
        )
        max_concurrent = campaign.max_concurrent or 10
        calls_per_second = campaign.calls_per_second or 5
        lead_batch_size = campaign.lead_batch_size or 500
        ivr_config = None
        if assigned_agent_id:
            async with get_session() as session:
                agent_result = await session.execute(
                    select(Agent).where(
                        Agent.telegram_id == assigned_agent_id,
                        Agent.is_authorized == True,
                    )
                )
                assigned_agent = agent_result.scalar_one_or_none()
                assigned_agent_phone = (
                    assigned_agent.phone_number if assigned_agent else None
                )
        if campaign.ivr_config_id:
            async with get_session() as session:
                cfg_result = await session.execute(
                    select(IVRBridgeConfigModel).where(
                        IVRBridgeConfigModel.config_id == campaign.ivr_config_id
                    )
                )
                ivr_config = cfg_result.scalar_one_or_none()

    except SQLAlchemyError as exc:
        logger.error("Database error in startcampaign command: %s", exc)
        await update.message.reply_text(
            "❌ Error accessing campaign data. Please try again later."
        )
        return

    # Get the Press1Dialer
    dialer: Optional["Press1Dialer"] = context.bot_data.get("press1_dialer")
    if dialer is None:
        await update.message.reply_text("❌ Press-1 dialer is not available.")
        return

    try:
        await dialer.start_campaign(
            campaign_id,
            trunk,
            caller_id,
            assigned_agent_telegram_id=assigned_agent_id,
            assigned_agent_phone=assigned_agent_phone,
            ivr_config=ivr_config,
            callback_message=callback_message,
            max_concurrent=max_concurrent,
            calls_per_second=float(calls_per_second),
            lead_batch_size=lead_batch_size,
        )

        # Update campaign status in DB
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            db_campaign = result.scalar_one_or_none()
            if db_campaign:
                db_campaign.status = "running"
                await session.commit()

        await update.message.reply_text(
            f"▶️ *Campaign Started*\n\n"
            f"• *Campaign:* {campaign.name} (ID: {campaign_id})\n"
            f"• *Trunk:* {trunk}\n"
            f"• *Status:* running\n\n"
            f"Use `/pausecampaign {campaign_id}` to pause or "
            f"`/stopcampaign {campaign_id}` to stop.",
            parse_mode="Markdown",
        )

    except Exception as exc:
        logger.error("Error starting campaign %d: %s", campaign_id, exc)
        await update.message.reply_text(
            "❌ Error starting campaign. Please try again later."
        )


# ---------------------------------------------------------------------------
# /pausecampaign <campaign_id>  (Super_Admin)  — Requirements: 6.9
# ---------------------------------------------------------------------------

@require_super_admin
async def pausecampaign_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Pause a running dialing campaign."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    if not context.args:
        await update.message.reply_text(
            "⏸️ *Pause Campaign*\n\n"
            "Usage: `/pausecampaign <campaign_id>`\n"
            "Example: `/pausecampaign 1`",
            parse_mode="Markdown",
        )
        return

    try:
        campaign_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid campaign ID. Please provide a number.",
        )
        return

    dialer: Optional["Press1Dialer"] = context.bot_data.get("press1_dialer")
    if dialer is None:
        await update.message.reply_text("❌ Press-1 dialer is not available.")
        return

    try:
        await dialer.pause_campaign(campaign_id)

        # Update campaign status in DB
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()
            if campaign:
                campaign.status = "paused"
                await session.commit()
                campaign_name = campaign.name
            else:
                campaign_name = str(campaign_id)

        await update.message.reply_text(
            f"⏸️ *Campaign Paused*\n\n"
            f"• *Campaign:* {campaign_name} (ID: {campaign_id})\n"
            f"• *Status:* paused\n\n"
            f"Active bridges will continue until they complete.\n"
            f"Use `/startcampaign {campaign_id}` to resume.",
            parse_mode="Markdown",
        )

    except Exception as exc:
        logger.error("Error pausing campaign %d: %s", campaign_id, exc)
        await update.message.reply_text(
            "❌ Error pausing campaign. Please try again later."
        )


# ---------------------------------------------------------------------------
# /stopcampaign <campaign_id>  (Super_Admin)  — Requirements: 6.9
# ---------------------------------------------------------------------------

@require_super_admin
async def stopcampaign_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Stop a dialing campaign entirely."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text("❌ This command is restricted to the Super Admin.")
        return

    if not context.args:
        await update.message.reply_text(
            "⏹️ *Stop Campaign*\n\n"
            "Usage: `/stopcampaign <campaign_id>`\n"
            "Example: `/stopcampaign 1`",
            parse_mode="Markdown",
        )
        return

    try:
        campaign_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid campaign ID. Please provide a number.",
        )
        return

    dialer: Optional["Press1Dialer"] = context.bot_data.get("press1_dialer")
    if dialer is None:
        await update.message.reply_text("❌ Press-1 dialer is not available.")
        return

    try:
        await dialer.stop_campaign(campaign_id)

        # Update campaign status in DB
        async with get_session() as session:
            result = await session.execute(
                select(Campaign).where(Campaign.id == campaign_id)
            )
            campaign = result.scalar_one_or_none()
            if campaign:
                campaign.status = "stopped"
                await session.commit()
                campaign_name = campaign.name
            else:
                campaign_name = str(campaign_id)

        await update.message.reply_text(
            f"⏹️ *Campaign Stopped*\n\n"
            f"• *Campaign:* {campaign_name} (ID: {campaign_id})\n"
            f"• *Status:* stopped\n\n"
            f"All active bridges have been torn down.",
            parse_mode="Markdown",
        )

    except Exception as exc:
        logger.error("Error stopping campaign %d: %s", campaign_id, exc)
        await update.message.reply_text(
            "❌ Error stopping campaign. Please try again later."
        )


# ---------------------------------------------------------------------------
# Handler registration
# ---------------------------------------------------------------------------

def register_command_handlers(application: Application) -> None:
    """Register all command handlers with the PTB application."""
    # Core agent commands
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("call", call_command))
    application.add_handler(CommandHandler("setphone", setphone_command))
    application.add_handler(CommandHandler("route", route_command))
    application.add_handler(CommandHandler("setcallerid", setcallerid_command))
    application.add_handler(CommandHandler("setcidname", setcidname_command))
    application.add_handler(CommandHandler("status", status_command))

    # Super_Admin monitoring & management
    application.add_handler(CommandHandler("livecalls", livecalls_command))
    application.add_handler(CommandHandler("callhistory", callhistory_command))
    application.add_handler(CommandHandler("recordings", recordings_command))
    application.add_handler(CommandHandler("purgerecordings", purgerecordings_command))
    application.add_handler(CommandHandler("confirmpurge", confirmpurge_command))
    application.add_handler(CommandHandler("routeconfig", routeconfig_command))

    # Agent self-service
    application.add_handler(CommandHandler("myrecordings", myrecordings_command))
    application.add_handler(CommandHandler("mycalls", mycalls_command))

    # Campaign / lead management (Super_Admin)
    application.add_handler(CommandHandler("newcampaign", newcampaign_command))
    application.add_handler(CommandHandler("campaignstatus", campaignstatus_command))
    application.add_handler(CommandHandler("startcampaign", startcampaign_command))
    application.add_handler(CommandHandler("pausecampaign", pausecampaign_command))
    application.add_handler(CommandHandler("stopcampaign", stopcampaign_command))

    # CSV upload handler for lead list import
    application.add_handler(
        MessageHandler(
            filters.Document.MimeType("text/csv"),
            csv_upload_handler,
        )
    )
