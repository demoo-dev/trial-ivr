"""Safe Telegram message helpers with automatic Markdown fallback.

All message-sending functions in this module try Markdown first, then
automatically retry without parse_mode if Telegram rejects the
formatting.  This prevents ``BadRequest: Can't parse entities`` errors
from crashing conversation flows.

Usage::

    from bot.utils.safe_message import safe_reply, safe_edit, safe_send

    # In a handler:
    await safe_reply(update.message, text, reply_markup=keyboard)
    await safe_edit(query, text, reply_markup=keyboard)
    await safe_send(context.bot, chat_id, text, reply_markup=keyboard)
"""

from __future__ import annotations

import logging
from typing import Optional, TYPE_CHECKING

from telegram.error import BadRequest

if TYPE_CHECKING:
    from telegram import Bot, InlineKeyboardMarkup, Message

logger = logging.getLogger(__name__)


async def safe_reply(
    message: "Message",
    text: str,
    reply_markup: Optional["InlineKeyboardMarkup"] = None,
    parse_mode: str = "Markdown",
) -> "Message":
    """Reply to a message with automatic Markdown fallback.

    Tries *parse_mode* first; if Telegram rejects the formatting,
    retries with ``parse_mode=None``.
    """
    try:
        return await message.reply_text(
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
    except BadRequest as exc:
        if "parse entities" in str(exc).lower() or "can't parse" in str(exc).lower():
            logger.debug("Markdown failed in safe_reply, retrying plain: %s", exc)
            return await message.reply_text(
                text=text,
                reply_markup=reply_markup,
                parse_mode=None,
            )
        raise


async def safe_edit(
    query,
    text: str,
    reply_markup: Optional["InlineKeyboardMarkup"] = None,
    parse_mode: str = "Markdown",
) -> "Message":
    """Edit a callback query message with automatic Markdown fallback.

    Tries ``edit_message_text`` with *parse_mode* first; falls back to
    ``reply_text`` without formatting if editing fails.
    """
    for pm in (parse_mode, None):
        try:
            return await query.edit_message_text(
                text=text,
                reply_markup=reply_markup,
                parse_mode=pm,
            )
        except BadRequest as exc:
            err = str(exc).lower()
            if ("parse entities" in err or "can't parse" in err) and pm is not None:
                logger.debug("Markdown failed in safe_edit, retrying plain: %s", exc)
                continue
            # For other BadRequest errors (message not modified, etc.),
            # fall back to sending a new message.
            logger.debug("safe_edit failed (%s), sending new message", exc)
            if hasattr(query, "message") and query.message is not None:
                for fallback_pm in (pm, None):
                    try:
                        return await query.message.reply_text(
                            text=text,
                            reply_markup=reply_markup,
                            parse_mode=fallback_pm,
                        )
                    except BadRequest:
                        if fallback_pm is not None:
                            continue
                        raise
            raise

    raise RuntimeError("safe_edit: all attempts failed")


async def safe_send(
    bot: "Bot",
    chat_id: int,
    text: str,
    reply_markup: Optional["InlineKeyboardMarkup"] = None,
    parse_mode: str = "Markdown",
) -> "Message":
    """Send a message via bot with automatic Markdown fallback."""
    try:
        return await bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
    except BadRequest as exc:
        if "parse entities" in str(exc).lower() or "can't parse" in str(exc).lower():
            logger.debug("Markdown failed in safe_send, retrying plain: %s", exc)
            return await bot.send_message(
                chat_id=chat_id,
                text=text,
                reply_markup=reply_markup,
                parse_mode=None,
            )
        raise
