"""Global access control decorators for Trial Call Center Bot.

Provides ``@require_authorized`` and ``@require_super_admin`` decorators
that wrap any PTB handler function.  Unauthorized users receive a polite
rejection message and the handler is never invoked.

This replaces the scattered inline checks with a single, consistent
enforcement layer.
"""

from __future__ import annotations

import functools
import logging
from typing import Optional

from sqlalchemy import select
from telegram import Update
from telegram.ext import ContextTypes

from .database import get_session
from .models import Agent

logger = logging.getLogger(__name__)

_UNAUTHORIZED_MSG = (
    "🔒 *Access Denied*\n\n"
    "You are not authorized to use this bot.\n"
    "Please contact your administrator to request access."
)

_NOT_ADMIN_MSG = (
    "🔒 *Admin Only*\n\n"
    "This feature is restricted to administrators."
)


def _get_super_admin_id(context: ContextTypes.DEFAULT_TYPE) -> int:
    """Extract the Super_Admin Telegram ID from bot_data."""
    try:
        return int(context.bot_data.get("SUPER_ADMIN_ID", 0))
    except (ValueError, TypeError):
        return 0


async def _reply_denied(update: Update, text: str) -> None:
    """Send a denial message via the most appropriate channel."""
    if update.callback_query:
        await update.callback_query.answer(text="Access denied", show_alert=True)
    elif update.message:
        await update.message.reply_text(text, parse_mode="Markdown")


def require_authorized(func):
    """Decorator: allow only authorized agents and the Super Admin.

    Wraps a PTB handler so that:
    - The Super Admin always passes.
    - Agents with ``is_authorized = True`` pass.
    - Everyone else gets a rejection message.
    - ``/start`` is always allowed so new users can register.
    """

    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        user = update.effective_user
        if user is None:
            return

        user_id = user.id

        # Super Admin always passes
        if user_id == _get_super_admin_id(context):
            return await func(update, context, *args, **kwargs)

        # Check database for authorized agent
        async with get_session() as session:
            result = await session.execute(
                select(Agent.is_authorized).where(Agent.telegram_id == user_id)
            )
            row = result.scalar_one_or_none()

        if row is True:
            return await func(update, context, *args, **kwargs)

        # Not authorized
        logger.warning("Unauthorized access attempt by user %d (%s)", user_id, user.username)
        await _reply_denied(update, _UNAUTHORIZED_MSG)

    return wrapper


def require_super_admin(func):
    """Decorator: allow only the Super Admin.

    Wraps a PTB handler so that only the configured Super_Admin can
    invoke it.  All other users receive a rejection message.
    """

    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        user = update.effective_user
        if user is None:
            return

        if user.id == _get_super_admin_id(context):
            return await func(update, context, *args, **kwargs)

        logger.warning("Non-admin access attempt by user %d (%s)", user.id, user.username)
        await _reply_denied(update, _NOT_ADMIN_MSG)

    return wrapper
