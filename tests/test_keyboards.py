"""Unit tests for bot.menus.keyboards — keyboard builder from registry.

Tests cover:
- Visibility filtering: all, admin, custom
- Grid layout with configurable column count
- Back button appended when back_callback is provided
- Empty menu handling
- _is_super_admin helper

Requirements: 1.1, 2.1, 2.6, 21.2, 21.4
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from bot.menus.keyboards import (
    _chunk,
    _is_super_admin,
    _is_visible,
    build_keyboard_from_registry,
)
from bot.menus.menu_registry import ButtonDef


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SUPER_ADMIN_ID = 999
REGULAR_USER_ID = 100


def _make_context(super_admin_id: int = SUPER_ADMIN_ID) -> MagicMock:
    """Build a mock PTB context with bot_data."""
    context = MagicMock()
    context.bot_data = {"SUPER_ADMIN_ID": str(super_admin_id)}
    return context


# ---------------------------------------------------------------------------
# _is_super_admin
# ---------------------------------------------------------------------------


class TestIsSuperAdmin:
    def test_matching_user_is_admin(self):
        ctx = _make_context(super_admin_id=SUPER_ADMIN_ID)
        assert _is_super_admin(SUPER_ADMIN_ID, ctx) is True

    def test_non_matching_user_is_not_admin(self):
        ctx = _make_context(super_admin_id=SUPER_ADMIN_ID)
        assert _is_super_admin(REGULAR_USER_ID, ctx) is False

    def test_missing_super_admin_id_returns_false(self):
        ctx = MagicMock()
        ctx.bot_data = {}
        assert _is_super_admin(REGULAR_USER_ID, ctx) is False

    def test_invalid_super_admin_id_returns_false(self):
        ctx = MagicMock()
        ctx.bot_data = {"SUPER_ADMIN_ID": "not_a_number"}
        assert _is_super_admin(REGULAR_USER_ID, ctx) is False

    def test_none_super_admin_id_returns_false(self):
        ctx = MagicMock()
        ctx.bot_data = {"SUPER_ADMIN_ID": None}
        assert _is_super_admin(REGULAR_USER_ID, ctx) is False


# ---------------------------------------------------------------------------
# _is_visible
# ---------------------------------------------------------------------------


class TestIsVisible:
    def test_all_visibility_always_visible(self):
        btn = ButtonDef(label="X", callback_data="menu:x", visibility="all")
        ctx = _make_context()
        assert _is_visible(btn, REGULAR_USER_ID, ctx) is True

    def test_admin_visibility_shown_for_admin(self):
        btn = ButtonDef(label="X", callback_data="menu:x", visibility="admin")
        ctx = _make_context()
        assert _is_visible(btn, SUPER_ADMIN_ID, ctx) is True

    def test_admin_visibility_hidden_for_regular_user(self):
        btn = ButtonDef(label="X", callback_data="menu:x", visibility="admin")
        ctx = _make_context()
        assert _is_visible(btn, REGULAR_USER_ID, ctx) is False

    def test_custom_visibility_calls_predicate(self):
        predicate = MagicMock(return_value=True)
        btn = ButtonDef(
            label="X",
            callback_data="menu:x",
            visibility="custom",
            visibility_predicate=predicate,
        )
        ctx = _make_context()
        assert _is_visible(btn, REGULAR_USER_ID, ctx) is True
        predicate.assert_called_once_with(REGULAR_USER_ID, ctx)

    def test_custom_visibility_no_predicate_returns_false(self):
        btn = ButtonDef(label="X", callback_data="menu:x", visibility="custom")
        ctx = _make_context()
        assert _is_visible(btn, REGULAR_USER_ID, ctx) is False

    def test_unknown_visibility_returns_false(self):
        btn = ButtonDef(label="X", callback_data="menu:x", visibility="unknown")
        ctx = _make_context()
        assert _is_visible(btn, REGULAR_USER_ID, ctx) is False


# ---------------------------------------------------------------------------
# _chunk
# ---------------------------------------------------------------------------


class TestChunk:
    def test_even_split(self):
        assert _chunk([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]

    def test_uneven_split(self):
        assert _chunk([1, 2, 3], 2) == [[1, 2], [3]]

    def test_single_column(self):
        assert _chunk([1, 2, 3], 1) == [[1], [2], [3]]

    def test_empty_list(self):
        assert _chunk([], 2) == []


# ---------------------------------------------------------------------------
# build_keyboard_from_registry
# ---------------------------------------------------------------------------


class TestBuildKeyboardFromRegistry:
    def test_main_menu_regular_user_excludes_admin_button(self):
        ctx = _make_context()
        markup = build_keyboard_from_registry("main_menu", REGULAR_USER_ID, ctx)
        labels = [btn.text for row in markup.inline_keyboard for btn in row]
        assert "🔧 Admin Panel" not in labels
        assert "📞 Make a Call" in labels

    def test_main_menu_admin_includes_admin_button(self):
        ctx = _make_context()
        markup = build_keyboard_from_registry("main_menu", SUPER_ADMIN_ID, ctx)
        labels = [btn.text for row in markup.inline_keyboard for btn in row]
        assert "🔧 Admin Panel" in labels

    def test_grid_layout_respects_columns(self):
        ctx = _make_context()
        markup = build_keyboard_from_registry(
            "main_menu", REGULAR_USER_ID, ctx, columns=3
        )
        for row in markup.inline_keyboard:
            assert len(row) <= 3

    def test_back_button_appended_when_callback_provided(self):
        ctx = _make_context()
        markup = build_keyboard_from_registry(
            "admin_panel",
            SUPER_ADMIN_ID,
            ctx,
            back_callback="nav:main_menu",
        )
        last_row = markup.inline_keyboard[-1]
        assert len(last_row) == 1
        assert last_row[0].text == "🔙 Back"
        assert last_row[0].callback_data == "nav:main_menu"

    def test_no_back_button_when_callback_is_none(self):
        ctx = _make_context()
        markup = build_keyboard_from_registry(
            "main_menu", REGULAR_USER_ID, ctx
        )
        last_row = markup.inline_keyboard[-1]
        # Last row should NOT be a single back button
        assert not (len(last_row) == 1 and last_row[0].text == "🔙 Back")

    def test_unknown_menu_id_returns_empty_keyboard(self):
        ctx = _make_context()
        markup = build_keyboard_from_registry(
            "nonexistent_menu", REGULAR_USER_ID, ctx
        )
        assert len(markup.inline_keyboard) == 0

    def test_unknown_menu_id_with_back_button(self):
        ctx = _make_context()
        markup = build_keyboard_from_registry(
            "nonexistent_menu",
            REGULAR_USER_ID,
            ctx,
            back_callback="nav:main_menu",
        )
        assert len(markup.inline_keyboard) == 1
        assert markup.inline_keyboard[0][0].text == "🔙 Back"

    def test_admin_panel_all_buttons_visible_for_admin(self):
        ctx = _make_context()
        markup = build_keyboard_from_registry(
            "admin_panel", SUPER_ADMIN_ID, ctx
        )
        labels = [btn.text for row in markup.inline_keyboard for btn in row]
        assert "👥 Agent Management" in labels
        assert "📞 Live Calls" in labels
        assert "💊 Trunk Health" in labels

    def test_admin_panel_empty_for_regular_user(self):
        ctx = _make_context()
        markup = build_keyboard_from_registry(
            "admin_panel", REGULAR_USER_ID, ctx
        )
        # All buttons are admin-only, so keyboard should be empty
        assert len(markup.inline_keyboard) == 0

    def test_default_columns_is_two(self):
        ctx = _make_context()
        markup = build_keyboard_from_registry(
            "main_menu", REGULAR_USER_ID, ctx
        )
        for row in markup.inline_keyboard:
            assert len(row) <= 2
