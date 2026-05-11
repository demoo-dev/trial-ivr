"""Keyboard builder that constructs InlineKeyboardMarkup from the menu registry.

This module provides :func:`build_keyboard_from_registry`, the single
entry-point for turning a ``MENU_REGISTRY`` definition into a Telegram
inline keyboard.  Visibility filtering, grid layout, and optional back
buttons are handled automatically.
"""

from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from .menu_registry import MENU_REGISTRY, ButtonDef


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    try:
        return user_id == int(super_admin_id)
    except (ValueError, TypeError):
        return False


def _is_visible(button: ButtonDef, user_id: int, context) -> bool:
    """Determine whether *button* should be shown to *user_id*."""
    if button.visibility == "all":
        return True
    if button.visibility == "admin":
        return _is_super_admin(user_id, context)
    if button.visibility == "custom":
        if button.visibility_predicate is not None:
            return button.visibility_predicate(user_id, context)
        return False
    # Unknown visibility value — hide by default
    return False


def _chunk(items: list, size: int) -> list[list]:
    """Split *items* into sublists of at most *size* elements."""
    return [items[i : i + size] for i in range(0, len(items), size)]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_keyboard_from_registry(
    menu_id: str,
    user_id: int,
    context,
    columns: int = 2,
    back_callback: str | None = None,
) -> InlineKeyboardMarkup:
    """Build an :class:`InlineKeyboardMarkup` from the menu registry.

    Parameters
    ----------
    menu_id:
        Key into ``MENU_REGISTRY`` (e.g. ``"main_menu"``).
    user_id:
        Telegram user id of the requesting user — used for visibility
        filtering.
    context:
        The ``CallbackContext`` (or compatible object) carrying
        ``bot_data`` for the Super_Admin check.
    columns:
        Maximum number of buttons per row (default ``2``).
    back_callback:
        If provided, a ``"🔙 Back"`` button row is appended with this
        value as its ``callback_data``.

    Returns
    -------
    InlineKeyboardMarkup
        Ready-to-use Telegram inline keyboard.
    """
    buttons = MENU_REGISTRY.get(menu_id, [])

    # 1. Filter by visibility
    visible = [btn for btn in buttons if _is_visible(btn, user_id, context)]

    # 2. Convert to InlineKeyboardButton objects
    kb_buttons = [
        InlineKeyboardButton(text=btn.label, callback_data=btn.callback_data)
        for btn in visible
    ]

    # 3. Arrange into grid rows
    rows = _chunk(kb_buttons, columns)

    # 4. Append back-button row if requested
    if back_callback is not None:
        rows.append([
            InlineKeyboardButton(text="🔙 Back", callback_data=back_callback)
        ])

    return InlineKeyboardMarkup(rows)
