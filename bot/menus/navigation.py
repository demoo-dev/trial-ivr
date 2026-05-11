"""Navigation helpers for the button-driven UI.

Provides breadcrumb building, edit-in-place message updates with
fallback, and a high-level ``navigate_to_menu`` function that combines
breadcrumb rendering, keyboard construction, and message delivery.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from telegram.error import BadRequest

from .keyboards import build_keyboard_from_registry

if TYPE_CHECKING:
    from telegram import Message

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Breadcrumb
# ---------------------------------------------------------------------------

def build_breadcrumb(path: list[str]) -> str:
    """Build a breadcrumb string from a list of menu names.

    Example::

        >>> build_breadcrumb(["Main Menu", "Admin Panel"])
        '📍 Main Menu > Admin Panel'
    """
    return "📍 " + " > ".join(path)


# ---------------------------------------------------------------------------
# Edit-in-place with fallback
# ---------------------------------------------------------------------------

async def edit_or_send(
    query_or_update,
    text: str,
    reply_markup,
    context,
) -> "Message":
    """Edit the current message in place; fall back to sending a new one.

    Tries ``query_or_update.edit_message_text`` first.  If that raises a
    :class:`telegram.error.BadRequest` (message too old, not modified,
    deleted, etc.) the function falls back to sending a brand-new message.

    If Markdown parsing fails, retries without parse_mode as a safety net.

    Returns the :class:`telegram.Message` object.
    """
    for parse_mode in ("Markdown", None):
        try:
            return await query_or_update.edit_message_text(
                text=text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
            )
        except BadRequest as exc:
            err_msg = str(exc).lower()
            if "parse entities" in err_msg or "can't parse" in err_msg:
                if parse_mode is not None:
                    logger.debug("Markdown parse failed, retrying without parse_mode")
                    continue
            logger.debug("edit_message_text failed (%s), falling back to new message", exc)

            for pm in (parse_mode, None):
                try:
                    if hasattr(query_or_update, "message") and query_or_update.message is not None:
                        return await query_or_update.message.reply_text(
                            text=text,
                            reply_markup=reply_markup,
                            parse_mode=pm,
                        )

                    chat_id = getattr(query_or_update, "chat_id", None)
                    if chat_id is None and hasattr(query_or_update, "message"):
                        chat_id = query_or_update.message.chat_id
                    return await context.bot.send_message(
                        chat_id=chat_id,
                        text=text,
                        reply_markup=reply_markup,
                        parse_mode=pm,
                    )
                except BadRequest:
                    if pm is not None:
                        continue
                    raise

    # Should not reach here, but just in case
    raise RuntimeError("edit_or_send: all attempts failed")

# ---------------------------------------------------------------------------
# High-level menu navigation
# ---------------------------------------------------------------------------

async def navigate_to_menu(
    query,
    menu_id: str,
    context,
    breadcrumb_path: list[str],
    back_callback: str | None = None,
) -> "Message":
    """Navigate to a menu by building its breadcrumb, keyboard, and message.

    Combines :func:`build_breadcrumb`, :func:`build_keyboard_from_registry`,
    and :func:`edit_or_send` into a single convenience call.

    Parameters
    ----------
    query:
        The ``CallbackQuery`` that triggered the navigation.
    menu_id:
        Key into ``MENU_REGISTRY`` (e.g. ``"admin_panel"``).
    context:
        The ``CallbackContext`` carrying ``bot_data``.
    breadcrumb_path:
        Ordered list of menu names for the breadcrumb display.
    back_callback:
        If provided, a "🔙 Back" row is appended to the keyboard with
        this value as its ``callback_data``.

    Returns
    -------
    Message
        The sent or edited Telegram message.
    """
    breadcrumb_text = build_breadcrumb(breadcrumb_path)
    keyboard = build_keyboard_from_registry(
        menu_id,
        query.from_user.id,
        context,
        back_callback=back_callback,
    )
    return await edit_or_send(query, breadcrumb_text, keyboard, context)
