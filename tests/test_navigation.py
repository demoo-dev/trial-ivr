"""Unit tests for bot.menus.navigation — breadcrumb, edit-in-place, navigate_to_menu.

Tests cover:
- build_breadcrumb: format, single/multiple items, emoji prefix
- edit_or_send: edit success, BadRequest fallback via message.reply_text,
  BadRequest fallback via context.bot.send_message
- navigate_to_menu: combines breadcrumb + keyboard + edit_or_send

Requirements: 16.1, 16.2, 16.4, 16.5
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.error import BadRequest

from bot.menus.navigation import build_breadcrumb, edit_or_send, navigate_to_menu


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SUPER_ADMIN_ID = 999
REGULAR_USER_ID = 100


def _make_context(super_admin_id: int = SUPER_ADMIN_ID) -> MagicMock:
    """Build a mock PTB context with bot_data."""
    context = MagicMock()
    context.bot_data = {"SUPER_ADMIN_ID": str(super_admin_id)}
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock(return_value=MagicMock(name="sent_msg"))
    return context


def _make_query(user_id: int = REGULAR_USER_ID, edit_succeeds: bool = True) -> MagicMock:
    """Build a mock CallbackQuery."""
    query = MagicMock()
    query.from_user = MagicMock()
    query.from_user.id = user_id

    sent_msg = MagicMock(name="edited_msg")
    if edit_succeeds:
        query.edit_message_text = AsyncMock(return_value=sent_msg)
    else:
        query.edit_message_text = AsyncMock(side_effect=BadRequest("Message is not modified"))

    query.message = MagicMock()
    query.message.chat_id = 12345
    query.message.reply_text = AsyncMock(return_value=MagicMock(name="reply_msg"))

    return query


# ---------------------------------------------------------------------------
# build_breadcrumb
# ---------------------------------------------------------------------------


class TestBuildBreadcrumb:
    def test_single_item(self):
        assert build_breadcrumb(["Main Menu"]) == "📍 Main Menu"

    def test_two_items(self):
        result = build_breadcrumb(["Main Menu", "Admin Panel"])
        assert result == "📍 Main Menu > Admin Panel"

    def test_three_items(self):
        result = build_breadcrumb(["Main Menu", "Admin Panel", "Agent Management"])
        assert result == "📍 Main Menu > Admin Panel > Agent Management"

    def test_starts_with_pin_emoji(self):
        result = build_breadcrumb(["X"])
        assert result.startswith("📍 ")

    def test_separator_is_angle_bracket(self):
        result = build_breadcrumb(["A", "B", "C"])
        assert " > " in result
        assert result == "📍 A > B > C"


# ---------------------------------------------------------------------------
# edit_or_send
# ---------------------------------------------------------------------------


class TestEditOrSend:
    @pytest.mark.asyncio
    async def test_edit_succeeds(self):
        query = _make_query(edit_succeeds=True)
        ctx = _make_context()
        markup = MagicMock()

        result = await edit_or_send(query, "Hello", markup, ctx)

        query.edit_message_text.assert_awaited_once_with(
            text="Hello",
            reply_markup=markup,
            parse_mode="Markdown",
        )
        # Should NOT fall back
        query.message.reply_text.assert_not_awaited()
        ctx.bot.send_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_edit_fails_falls_back_to_reply_text(self):
        query = _make_query(edit_succeeds=False)
        ctx = _make_context()
        markup = MagicMock()

        result = await edit_or_send(query, "Hello", markup, ctx)

        query.edit_message_text.assert_awaited_once()
        query.message.reply_text.assert_awaited_once_with(
            text="Hello",
            reply_markup=markup,
            parse_mode="Markdown",
        )

    @pytest.mark.asyncio
    async def test_edit_fails_no_message_falls_back_to_bot_send(self):
        query = MagicMock()
        query.edit_message_text = AsyncMock(side_effect=BadRequest("Message too old"))
        query.message = None  # No message attribute usable
        query.chat_id = 54321

        ctx = _make_context()
        markup = MagicMock()

        result = await edit_or_send(query, "Hello", markup, ctx)

        query.edit_message_text.assert_awaited_once()
        ctx.bot.send_message.assert_awaited_once_with(
            chat_id=54321,
            text="Hello",
            reply_markup=markup,
            parse_mode="Markdown",
        )


# ---------------------------------------------------------------------------
# navigate_to_menu
# ---------------------------------------------------------------------------


class TestNavigateToMenu:
    @pytest.mark.asyncio
    async def test_combines_breadcrumb_keyboard_and_edit(self):
        query = _make_query(user_id=REGULAR_USER_ID, edit_succeeds=True)
        ctx = _make_context()

        result = await navigate_to_menu(
            query,
            "main_menu",
            ctx,
            breadcrumb_path=["Main Menu"],
        )

        # edit_message_text should have been called
        query.edit_message_text.assert_awaited_once()
        call_kwargs = query.edit_message_text.call_args
        # The text should be the breadcrumb
        assert call_kwargs.kwargs["text"] == "📍 Main Menu"
        # reply_markup should be an InlineKeyboardMarkup
        assert call_kwargs.kwargs["reply_markup"] is not None
        assert call_kwargs.kwargs["parse_mode"] == "Markdown"

    @pytest.mark.asyncio
    async def test_passes_back_callback_to_keyboard_builder(self):
        query = _make_query(user_id=SUPER_ADMIN_ID, edit_succeeds=True)
        ctx = _make_context()

        result = await navigate_to_menu(
            query,
            "admin_panel",
            ctx,
            breadcrumb_path=["Main Menu", "Admin Panel"],
            back_callback="nav:main_menu",
        )

        call_kwargs = query.edit_message_text.call_args
        markup = call_kwargs.kwargs["reply_markup"]
        # The last row should be the back button
        last_row = markup.inline_keyboard[-1]
        assert len(last_row) == 1
        assert last_row[0].text == "🔙 Back"
        assert last_row[0].callback_data == "nav:main_menu"

    @pytest.mark.asyncio
    async def test_breadcrumb_text_in_message(self):
        query = _make_query(user_id=REGULAR_USER_ID, edit_succeeds=True)
        ctx = _make_context()

        await navigate_to_menu(
            query,
            "call_mode",
            ctx,
            breadcrumb_path=["Main Menu", "Make a Call"],
            back_callback="nav:main_menu",
        )

        call_kwargs = query.edit_message_text.call_args
        assert call_kwargs.kwargs["text"] == "📍 Main Menu > Make a Call"
