"""Recording management conversation flows (Super_Admin only).

Provides ConversationHandler factories for:
- List Recordings      (``build_list_recordings_handler``)
- Filter by Agent      (``build_filter_by_agent_handler``)
- Filter by Date       (``build_filter_by_date_handler``)
- Purge Recordings     (``build_purge_recordings_handler``)

Each flow follows the same patterns established in *self_service_flows.py*
and *campaign_flows.py*:
1. Entry: Super_Admin presses the corresponding Recordings sub-menu button
2. Access check: verify Super_Admin status
3. Prompt: bot shows inline-keyboard options or text input
4. Validate / execute via Recording model and RecordingManager
5. Confirm: success message with "🔙 Back" button

All recording access is restricted to the Super_Admin.

Requirements: 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.7, 18.1
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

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
from bot.models import Recording

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Shared keyboard helpers
# ---------------------------------------------------------------------------

_BACK_TO_RECORDINGS_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton(
        "🔙 Back to Recordings", callback_data="admin:recordings",
    )],
])

_BACK_TO_MAIN_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="nav:main_menu")],
])

_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("❌ Cancel", callback_data="recflow:cancel")],
])


# ---------------------------------------------------------------------------
# Helper: super-admin check
# ---------------------------------------------------------------------------

def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    return user_id == super_admin_id


def _restriction_message() -> str:
    """Standard restriction message for non-admin users."""
    return "🔒 This feature is restricted to administrators."


def _format_duration(seconds: int) -> str:
    """Format *seconds* as a human-readable duration string."""
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    return f"{minutes}m {secs}s"


def _build_recording_list_text(recordings, title: str) -> str:
    """Build a formatted text listing recordings."""
    if not recordings:
        return f"{title}\n\nNo recordings found."

    lines = [f"{title}\n"]
    for rec in recordings:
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
    return "\n".join(lines)


def _build_recording_action_buttons(recordings) -> InlineKeyboardMarkup:
    """Build inline buttons for download/delete per recording, plus back."""
    buttons = []
    for rec in recordings:
        short_id = rec.recording_id[:8]
        buttons.append([
            InlineKeyboardButton(
                f"⬇️ {short_id}…",
                callback_data=f"recflow:download:{rec.recording_id}",
            ),
            InlineKeyboardButton(
                f"🗑️ {short_id}…",
                callback_data=f"recflow:delete:{rec.recording_id}",
            ),
        ])
    buttons.append([InlineKeyboardButton(
        "🔙 Back to Recordings", callback_data="admin:recordings",
    )])
    return InlineKeyboardMarkup(buttons)


# ===================================================================
# Shared fallback handlers
# ===================================================================

async def _recflow_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Cancel button — return to recordings menu."""
    query = update.callback_query
    await query.answer()
    # Clean up any flow state
    for key in list(context.user_data.keys()):
        if key.startswith("recflow_"):
            context.user_data.pop(key, None)
    await query.edit_message_text(
        "❌ Cancelled. No changes were made.",
        reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
    )
    return ConversationHandler.END


async def _recflow_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout."""
    for key in list(context.user_data.keys()):
        if key.startswith("recflow_"):
            context.user_data.pop(key, None)
    context.user_data.pop("flow_state", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Recording flow timed out due to inactivity.",
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# 1. List Recordings flow
# ===================================================================

_LR_VIEW = 0


async def _list_recordings_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and display recent recordings."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Recording)
                .order_by(Recording.created_at.desc())
                .limit(20)
            )
            recordings = result.scalars().all()

        if not recordings:
            await query.edit_message_text(
                "📋 *List Recordings*\n\n"
                "No recordings found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
            )
            return ConversationHandler.END

        text = _build_recording_list_text(
            recordings, "📋 *Recent Recordings* (last 20)"
        )
        keyboard = _build_recording_action_buttons(recordings)

        await query.edit_message_text(
            text,
            parse_mode="Markdown",
            reply_markup=keyboard,
        )
        return _LR_VIEW

    except SQLAlchemyError as exc:
        logger.error("Database error in list_recordings flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading recordings. Please try again later.",
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )
        return ConversationHandler.END


async def _list_recordings_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle download/delete actions on a recording."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _LR_VIEW

    action = parts[1]  # "download" or "delete"
    recording_id = parts[2]

    if action == "download":
        recording_manager = context.bot_data.get("recording_manager")
        if recording_manager:
            try:
                data = await recording_manager.get_recording(recording_id)
                if data:
                    from io import BytesIO
                    buf = BytesIO(data)
                    buf.name = f"{recording_id[:8]}.mp3"
                    await context.bot.send_document(
                        chat_id=update.effective_user.id,
                        document=buf,
                        caption=f"🎙️ Recording `{recording_id[:8]}…`",
                        parse_mode="Markdown",
                    )
                else:
                    await query.edit_message_text(
                        f"❌ Recording `{recording_id[:8]}…` not found or could not be decrypted.",
                        parse_mode="Markdown",
                        reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
                    )
                    return ConversationHandler.END
            except Exception as exc:
                logger.error("Error downloading recording %s: %s", recording_id, exc)
                await query.edit_message_text(
                    "❌ Error downloading recording. Please try again later.",
                    reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
                )
                return ConversationHandler.END
        else:
            await query.edit_message_text(
                "❌ Recording manager is not available.",
                reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
            )
            return ConversationHandler.END

    elif action == "delete":
        recording_manager = context.bot_data.get("recording_manager")
        if recording_manager:
            try:
                deleted = await recording_manager.delete_recording(recording_id)
                if deleted:
                    await query.edit_message_text(
                        f"✅ Recording `{recording_id[:8]}…` deleted.",
                        parse_mode="Markdown",
                        reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
                    )
                else:
                    await query.edit_message_text(
                        f"❌ Recording `{recording_id[:8]}…` not found.",
                        parse_mode="Markdown",
                        reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
                    )
            except Exception as exc:
                logger.error("Error deleting recording %s: %s", recording_id, exc)
                await query.edit_message_text(
                    "❌ Error deleting recording. Please try again later.",
                    reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
                )
        else:
            await query.edit_message_text(
                "❌ Recording manager is not available.",
                reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
            )
        return ConversationHandler.END

    return _LR_VIEW


# ===================================================================
# 2. Filter by Agent flow
# ===================================================================

_FA_WAITING_ID = 0


async def _filter_by_agent_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for agent telegram_id."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )
        return ConversationHandler.END

    await query.edit_message_text(
        "🔍 *Filter Recordings by Agent*\n\n"
        "Please enter the Agent's Telegram ID:",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _FA_WAITING_ID


async def _filter_by_agent_receive_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate telegram_id and display filtered recordings."""
    text = update.message.text.strip()

    try:
        agent_id = int(text)
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid Telegram ID. Must be a number.\n"
            "Please enter a valid Telegram ID:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _FA_WAITING_ID

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Recording)
                .where(Recording.agent_telegram_id == agent_id)
                .order_by(Recording.created_at.desc())
                .limit(20)
            )
            recordings = result.scalars().all()

        if not recordings:
            await update.message.reply_text(
                f"🔍 *Recordings for Agent `{agent_id}`*\n\n"
                "No recordings found for this agent.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
            )
            return ConversationHandler.END

        text_msg = _build_recording_list_text(
            recordings, f"🔍 *Recordings for Agent `{agent_id}`*"
        )
        keyboard = _build_recording_action_buttons(recordings)

        await update.message.reply_text(
            text_msg,
            parse_mode="Markdown",
            reply_markup=keyboard,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in filter_by_agent flow: %s", exc)
        await update.message.reply_text(
            "❌ Error loading recordings. Please try again later.",
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )

    return ConversationHandler.END


# ===================================================================
# 3. Filter by Date flow
# ===================================================================

_FD_WAITING_DAYS = 0


async def _filter_by_date_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for date range."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )
        return ConversationHandler.END

    await query.edit_message_text(
        "🔍 *Filter Recordings by Date*\n\n"
        "Please enter the number of days to look back:\n"
        "Example: `7` for the last 7 days",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _FD_WAITING_DAYS


async def _filter_by_date_receive_days(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate days and display filtered recordings."""
    text = update.message.text.strip()

    try:
        days = int(text)
        if days <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid number. Please enter a positive number of days:\n"
            "Example: `7`",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _FD_WAITING_DAYS

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    try:
        async with get_session() as session:
            result = await session.execute(
                select(Recording)
                .where(Recording.created_at >= cutoff)
                .order_by(Recording.created_at.desc())
                .limit(50)
            )
            recordings = result.scalars().all()

        if not recordings:
            await update.message.reply_text(
                f"🔍 *Recordings — last {days} day(s)*\n\n"
                "No recordings found in this date range.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
            )
            return ConversationHandler.END

        text_msg = _build_recording_list_text(
            recordings, f"🔍 *Recordings — last {days} day(s)* (max 50)"
        )
        keyboard = _build_recording_action_buttons(recordings)

        await update.message.reply_text(
            text_msg,
            parse_mode="Markdown",
            reply_markup=keyboard,
        )

    except SQLAlchemyError as exc:
        logger.error("Database error in filter_by_date flow: %s", exc)
        await update.message.reply_text(
            "❌ Error loading recordings. Please try again later.",
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )

    return ConversationHandler.END


# ===================================================================
# 4. Purge Recordings flow
# ===================================================================

_PR_WAITING_DAYS = 0
_PR_CONFIRM = 1


_PURGE_CONFIRM_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("✅ Confirm Purge", callback_data="recflow:purge_confirm"),
        InlineKeyboardButton("❌ Cancel", callback_data="recflow:cancel"),
    ],
])


async def _purge_recordings_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for days."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data.pop("recflow_purge_days", None)
    context.user_data.pop("recflow_purge_count", None)

    await query.edit_message_text(
        "🗑️ *Purge Old Recordings*\n\n"
        "Please enter the number of days.\n"
        "Recordings older than this will be permanently deleted.\n\n"
        "Example: `30` to delete recordings older than 30 days",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _PR_WAITING_DAYS


async def _purge_recordings_receive_days(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Validate days, count affected recordings, and show confirmation."""
    text = update.message.text.strip()

    try:
        days = int(text)
        if days <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid number. Please enter a positive number of days:\n"
            "Example: `30`",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _PR_WAITING_DAYS

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    try:
        from sqlalchemy import func as sa_func

        async with get_session() as session:
            result = await session.execute(
                select(sa_func.count())
                .select_from(Recording)
                .where(Recording.created_at < cutoff)
            )
            count = result.scalar() or 0

        if count == 0:
            await update.message.reply_text(
                f"✅ No recordings older than {days} days to purge.",
                reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
            )
            return ConversationHandler.END

        context.user_data["recflow_purge_days"] = days
        context.user_data["recflow_purge_count"] = count

        await update.message.reply_text(
            f"⚠️ *Confirm Purge*\n\n"
            f"This will permanently delete *{count}* recording(s) "
            f"older than *{days}* days.\n\n"
            f"Are you sure?",
            parse_mode="Markdown",
            reply_markup=_PURGE_CONFIRM_KEYBOARD,
        )
        return _PR_CONFIRM

    except SQLAlchemyError as exc:
        logger.error("Database error in purge_recordings flow: %s", exc)
        await update.message.reply_text(
            "❌ Error checking recordings. Please try again later.",
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )
        return ConversationHandler.END


async def _purge_recordings_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Execute the purge after confirmation."""
    query = update.callback_query
    await query.answer()

    days = context.user_data.pop("recflow_purge_days", None)
    expected_count = context.user_data.pop("recflow_purge_count", 0)

    if days is None:
        await query.edit_message_text(
            "❌ Session error. Please start over.",
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )
        return ConversationHandler.END

    recording_manager = context.bot_data.get("recording_manager")
    if recording_manager:
        try:
            deleted_count = await recording_manager.purge_older_than(days)
            await query.edit_message_text(
                f"✅ *Purge Complete*\n\n"
                f"Deleted *{deleted_count}* recording(s) older than *{days}* days.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
            )
        except Exception as exc:
            logger.error("Error purging recordings: %s", exc)
            await query.edit_message_text(
                "❌ Error purging recordings. Please try again later.",
                reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
            )
    else:
        # Fallback: purge directly via DB if no recording_manager
        try:
            from sqlalchemy import delete as sa_delete

            cutoff = datetime.now(timezone.utc) - timedelta(days=days)
            async with get_session() as session:
                result = await session.execute(
                    select(Recording).where(Recording.created_at < cutoff)
                )
                old_recordings = result.scalars().all()
                deleted_count = len(old_recordings)
                for rec in old_recordings:
                    await session.delete(rec)
                await session.commit()

            await query.edit_message_text(
                f"✅ *Purge Complete*\n\n"
                f"Deleted *{deleted_count}* recording(s) older than *{days}* days.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
            )
        except SQLAlchemyError as exc:
            logger.error("Database error in purge fallback: %s", exc)
            await query.edit_message_text(
                "❌ Error purging recordings. Please try again later.",
                reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
            )

    return ConversationHandler.END


async def _purge_recordings_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for purge recordings flow."""
    context.user_data.pop("recflow_purge_days", None)
    context.user_data.pop("recflow_purge_count", None)
    context.user_data.pop("flow_state", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ Purge Recordings flow timed out due to inactivity.",
            reply_markup=_BACK_TO_RECORDINGS_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# ConversationHandler factories
# ===================================================================

def build_list_recordings_handler() -> ConversationHandler:
    """Build the List Recordings ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _list_recordings_entry, pattern=r"^recording:list$"
            ),
        ],
        states={
            _LR_VIEW: [
                CallbackQueryHandler(
                    _list_recordings_action, pattern=r"^recflow:(download|delete):"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _recflow_timeout),
                CallbackQueryHandler(_recflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_recflow_cancel, pattern=r"^recflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_filter_by_agent_handler() -> ConversationHandler:
    """Build the Filter by Agent ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _filter_by_agent_entry, pattern=r"^recording:by_agent$"
            ),
        ],
        states={
            _FA_WAITING_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _filter_by_agent_receive_id
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _recflow_timeout),
                CallbackQueryHandler(_recflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_recflow_cancel, pattern=r"^recflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_filter_by_date_handler() -> ConversationHandler:
    """Build the Filter by Date ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _filter_by_date_entry, pattern=r"^recording:by_date$"
            ),
        ],
        states={
            _FD_WAITING_DAYS: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _filter_by_date_receive_days
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _recflow_timeout),
                CallbackQueryHandler(_recflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_recflow_cancel, pattern=r"^recflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_purge_recordings_handler() -> ConversationHandler:
    """Build the Purge Recordings ConversationHandler.

    Returns
    -------
    ConversationHandler
        Ready to register with the PTB Application.
    """
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(
                _purge_recordings_entry, pattern=r"^recording:purge$"
            ),
        ],
        states={
            _PR_WAITING_DAYS: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, _purge_recordings_receive_days
                ),
            ],
            _PR_CONFIRM: [
                CallbackQueryHandler(
                    _purge_recordings_confirm, pattern=r"^recflow:purge_confirm$"
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _purge_recordings_timeout),
                CallbackQueryHandler(_purge_recordings_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_recflow_cancel, pattern=r"^recflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
