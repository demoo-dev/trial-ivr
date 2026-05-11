"""Per-user admin management commands for Trial Call Center Bot.

Provides Super_Admin commands for adding, viewing, editing, resetting, and
deleting agent profiles, as well as exporting agent CDRs as CSV.

All database access uses the async ``get_session()`` context manager.

Requirements: 19.1, 19.2, 19.3, 19.4, 19.5, 19.6
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
from typing import TYPE_CHECKING, Optional

from sqlalchemy import select, delete as sa_delete, func as sa_func
from sqlalchemy.exc import SQLAlchemyError
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from ..database import get_session
from ..models import Agent, CallDetailRecord, CallerIDHistory, Recording

if TYPE_CHECKING:
    from ..telephony.recording_manager import RecordingManager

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
    """Format *seconds* as a human-readable duration string."""
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    return f"{minutes}m {secs}s"


# ---------------------------------------------------------------------------
# /addagent <telegram_id> [username]  (Super_Admin)
# ---------------------------------------------------------------------------

async def addagent_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Create or authorize a regular agent profile."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text(
            "This command is restricted to the Super Admin."
        )
        return

    args = list(context.args or [])
    if not args:
        await update.message.reply_text(
            "*Add Agent*\n\n"
            "Usage: `/addagent <telegram_id> [username]`\n"
            "Example: `/addagent 123456789 johnsmith`\n\n"
            "This grants regular agent access, not admin access.",
            parse_mode="Markdown",
        )
        return

    try:
        target_id = int(args[0])
    except ValueError:
        await update.message.reply_text(
            "Invalid Telegram ID. Must be a number."
        )
        return

    username = args[1].lstrip("@") if len(args) > 1 else None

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
                    username=username,
                    is_authorized=True,
                )
                session.add(agent)
                created = True
            else:
                if username:
                    agent.username = username
                agent.is_authorized = True

            await session.commit()

        action = "created and authorized" if created else "authorized"
        await update.message.reply_text(
            f"Agent `{target_id}` {action}.\n\n"
            f"Username: {username or agent.username or 'N/A'}\n"
            "Access: regular agent",
            parse_mode="Markdown",
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in addagent command: %s", exc)
        await update.message.reply_text(
            "Error adding agent. Please try again later."
        )


# ---------------------------------------------------------------------------
# /agentprofile <telegram_id>  (Super_Admin)  — Requirement 19.1
# ---------------------------------------------------------------------------

async def agentprofile_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Show a detailed agent profile with aggregated stats."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text(
            "❌ This command is restricted to the Super Admin."
        )
        return

    if not context.args:
        await update.message.reply_text(
            "👤 *Agent Profile*\n\n"
            "Usage: `/agentprofile <telegram_id>`\n"
            "Example: `/agentprofile 123456789`",
            parse_mode="Markdown",
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number."
        )
        return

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
                )
                return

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
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in agentprofile command: %s", exc)
        await update.message.reply_text(
            "❌ Error retrieving agent profile. Please try again later."
        )


# ---------------------------------------------------------------------------
# /editagent <telegram_id> <field> <value>  (Super_Admin)  — Req 19.2
# ---------------------------------------------------------------------------

# Fields that the Super_Admin is allowed to edit and their column names
_EDITABLE_FIELDS = {
    "phone_number": "phone_number",
    "caller_id": "caller_id",
    "caller_id_name": "caller_id_name",
    "route": "route",
    "is_authorized": "is_authorized",
}

_VALID_ROUTES = {"M", "R", "B", "G"}


async def editagent_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Edit a specific field on an agent's profile."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text(
            "❌ This command is restricted to the Super Admin."
        )
        return

    args = list(context.args or [])
    if len(args) < 3:
        fields_list = ", ".join(_EDITABLE_FIELDS.keys())
        await update.message.reply_text(
            "✏️ *Edit Agent*\n\n"
            f"Usage: `/editagent <telegram_id> <field> <value>`\n\n"
            f"Editable fields: `{fields_list}`\n\n"
            "Examples:\n"
            "• `/editagent 123456789 phone_number +1234567890`\n"
            "• `/editagent 123456789 route M`\n"
            "• `/editagent 123456789 is_authorized true`",
            parse_mode="Markdown",
        )
        return

    try:
        target_id = int(args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number."
        )
        return

    field = args[1].lower()
    value = " ".join(args[2:])  # allow spaces in value

    if field not in _EDITABLE_FIELDS:
        fields_list = ", ".join(_EDITABLE_FIELDS.keys())
        await update.message.reply_text(
            f"❌ Unknown field `{field}`.\n"
            f"Editable fields: `{fields_list}`",
            parse_mode="Markdown",
        )
        return

    # Validate field-specific constraints
    if field == "route" and value.upper() not in _VALID_ROUTES:
        await update.message.reply_text(
            "❌ Invalid route. Must be one of: M, R, B"
        )
        return

    if field == "is_authorized":
        if value.lower() in ("true", "1", "yes"):
            value = True
        elif value.lower() in ("false", "0", "no"):
            value = False
        else:
            await update.message.reply_text(
                "❌ Invalid value for is_authorized. Use `true` or `false`.",
                parse_mode="Markdown",
            )
            return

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
                )
                return

            column_name = _EDITABLE_FIELDS[field]
            setattr(agent, column_name, value)
            await session.commit()

        await update.message.reply_text(
            f"✅ Agent `{target_id}` updated.\n"
            f"*{field}* → `{value}`",
            parse_mode="Markdown",
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in editagent command: %s", exc)
        await update.message.reply_text(
            "❌ Error updating agent. Please try again later."
        )


# ---------------------------------------------------------------------------
# /resetagent <telegram_id>  (Super_Admin)  — Requirement 19.3
# ---------------------------------------------------------------------------

async def resetagent_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Reset an agent's phone_number, caller_id, and route to defaults."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text(
            "❌ This command is restricted to the Super Admin."
        )
        return

    if not context.args:
        await update.message.reply_text(
            "🔄 *Reset Agent*\n\n"
            "Usage: `/resetagent <telegram_id>`\n"
            "This clears the agent's phone number, caller ID, and route.",
            parse_mode="Markdown",
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number."
        )
        return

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
                )
                return

            agent.phone_number = None
            agent.caller_id = None
            agent.route = None
            await session.commit()

        await update.message.reply_text(
            f"✅ Agent `{target_id}` has been reset.\n"
            "Phone number, caller ID, and route cleared to defaults.",
            parse_mode="Markdown",
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in resetagent command: %s", exc)
        await update.message.reply_text(
            "❌ Error resetting agent. Please try again later."
        )


# ---------------------------------------------------------------------------
# /deleteagent <telegram_id>  (Super_Admin)  — Requirements 19.4, 19.5
# ---------------------------------------------------------------------------

async def deleteagent_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Delete an agent with confirmation prompt."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text(
            "❌ This command is restricted to the Super Admin."
        )
        return

    if not context.args:
        await update.message.reply_text(
            "🗑️ *Delete Agent*\n\n"
            "Usage: `/deleteagent <telegram_id>`\n"
            "This permanently deletes the agent and all associated data\n"
            "(call records, recordings, caller ID history).",
            parse_mode="Markdown",
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number."
        )
        return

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
                )
                return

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

        # Store pending deletion in user_data for confirmation
        context.user_data["pending_delete_agent_id"] = target_id
        context.user_data["pending_delete_agent_name"] = agent.username or "N/A"

        await update.message.reply_text(
            f"⚠️ *Confirm Agent Deletion*\n\n"
            f"Agent: `{target_id}` ({agent.username or 'N/A'})\n\n"
            f"This will permanently delete:\n"
            f"• Agent profile\n"
            f"• *{cdr_count}* call detail record(s)\n"
            f"• *{rec_count}* recording(s) (files + DB)\n"
            f"• All caller ID history\n\n"
            f"Send `/confirmdelete` to proceed or ignore to cancel.",
            parse_mode="Markdown",
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in deleteagent command: %s", exc)
        await update.message.reply_text(
            "❌ Error checking agent data. Please try again later."
        )


# ---------------------------------------------------------------------------
# /confirmdelete  (Super_Admin)  — companion to /deleteagent
# ---------------------------------------------------------------------------

async def confirmdelete_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Execute a previously requested agent deletion."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text(
            "❌ This command is restricted to the Super Admin."
        )
        return

    target_id = context.user_data.pop("pending_delete_agent_id", None)
    agent_name = context.user_data.pop("pending_delete_agent_name", None)

    if target_id is None:
        await update.message.reply_text(
            "❌ No pending deletion. Use `/deleteagent <telegram_id>` first.",
            parse_mode="Markdown",
        )
        return

    await update.message.reply_text("🗑️ Deleting agent and associated data… please wait.")

    recording_manager: Optional["RecordingManager"] = context.bot_data.get(
        "recording_manager"
    )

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

        await update.message.reply_text(
            f"✅ Agent `{target_id}` ({agent_name}) deleted.\n\n"
            f"Removed:\n"
            f"• Agent profile\n"
            f"• {len(recording_rows)} recording record(s) "
            f"({deleted_files} file(s) from disk)\n"
            f"• All associated CDRs and caller ID history",
            parse_mode="Markdown",
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in confirmdelete command: %s", exc)
        await update.message.reply_text(
            "❌ Error deleting agent. Please try again later."
        )
    except Exception as exc:
        logger.error("Unexpected error in confirmdelete command: %s", exc)
        await update.message.reply_text(
            "❌ An unexpected error occurred during deletion."
        )


# ---------------------------------------------------------------------------
# /exportcalls <telegram_id>  (Super_Admin)  — Requirement 19.6
# ---------------------------------------------------------------------------

async def exportcalls_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Export an agent's CDRs as a CSV file sent via Telegram."""
    if not _is_super_admin(update.effective_user.id, context):
        await update.message.reply_text(
            "❌ This command is restricted to the Super Admin."
        )
        return

    if not context.args:
        await update.message.reply_text(
            "📤 *Export Calls*\n\n"
            "Usage: `/exportcalls <telegram_id>`\n"
            "Exports the agent's call detail records as a CSV file.",
            parse_mode="Markdown",
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number."
        )
        return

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
                )
                return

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
            )
            return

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

    except SQLAlchemyError as exc:
        logger.error("Database error in exportcalls command: %s", exc)
        await update.message.reply_text(
            "❌ Error exporting call records. Please try again later."
        )
    except Exception as exc:
        logger.error("Unexpected error in exportcalls command: %s", exc)
        await update.message.reply_text(
            "❌ An unexpected error occurred during export."
        )


# ---------------------------------------------------------------------------
# Handler registration
# ---------------------------------------------------------------------------

def register_admin_handlers(application: Application) -> None:
    """Register all admin command handlers with the PTB application."""
    application.add_handler(CommandHandler("addagent", addagent_command))
    application.add_handler(CommandHandler("agentprofile", agentprofile_command))
    application.add_handler(CommandHandler("editagent", editagent_command))
    application.add_handler(CommandHandler("resetagent", resetagent_command))
    application.add_handler(CommandHandler("deleteagent", deleteagent_command))
    application.add_handler(CommandHandler("confirmdelete", confirmdelete_command))
    application.add_handler(CommandHandler("exportcalls", exportcalls_command))
