"""Property-based tests for core button-driven UI infrastructure.

Uses Hypothesis to verify correctness properties across generated inputs.
Tests cover: keyboard visibility filtering, back button presence,
ButtonDef structural validity, breadcrumb builder, and grid layout.

Properties tested: 1, 3, 4, 10, 11
"""

from __future__ import annotations

from unittest.mock import MagicMock

from hypothesis import given, settings
from hypothesis import strategies as st

from bot.menus.keyboards import build_keyboard_from_registry
from bot.menus.menu_registry import MENU_REGISTRY, ButtonDef
from bot.menus.navigation import build_breadcrumb


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SUPER_ADMIN_ID = 99999
REGULAR_USER_ID = 11111

# All menu IDs from the registry
ALL_MENU_IDS = list(MENU_REGISTRY.keys())

# Sub-menus (everything except main_menu)
SUB_MENU_IDS = [mid for mid in ALL_MENU_IDS if mid != "main_menu"]

# Valid namespace prefixes for callback_data
VALID_PREFIXES = (
    "menu:", "admin:", "setup:", "tutorial:", "campaign:",
    "agent_mgmt:", "recording:", "route:", "ivr:", "trunk:",
    "call:", "nav:",
)

# All ButtonDefs across the entire registry
ALL_BUTTON_DEFS: list[tuple[str, ButtonDef]] = [
    (menu_id, btn)
    for menu_id, buttons in MENU_REGISTRY.items()
    for btn in buttons
]


def _make_context(super_admin_id: int = SUPER_ADMIN_ID) -> MagicMock:
    """Build a mock PTB context with configurable SUPER_ADMIN_ID."""
    context = MagicMock()
    context.bot_data = {"SUPER_ADMIN_ID": str(super_admin_id)}
    return context


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Strategy for is_admin boolean
is_admin_st = st.booleans()

# Strategy for menu IDs drawn from the actual registry
menu_id_st = st.sampled_from(ALL_MENU_IDS)

# Strategy for sub-menu IDs (excluding main_menu)
sub_menu_id_st = st.sampled_from(SUB_MENU_IDS)

# Strategy for column counts 1-4
columns_st = st.integers(min_value=1, max_value=4)

# Strategy for non-empty breadcrumb path strings
breadcrumb_item_st = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "P", "S")),
    min_size=1,
    max_size=30,
)
breadcrumb_path_st = st.lists(breadcrumb_item_st, min_size=1, max_size=5)


# ---------------------------------------------------------------------------
# Property 1: Keyboard visibility filtering by role
# Feature: button-driven-ui, Property 1: Keyboard visibility filtering by role
# **Validates: Requirements 1.1, 2.1**
# ---------------------------------------------------------------------------


class TestProperty1KeyboardVisibility:
    """Verify that keyboard visibility filtering works correctly by role."""

    @given(is_admin=is_admin_st, menu_id=menu_id_st)
    @settings(max_examples=100)
    def test_visibility_filtering_by_role(self, is_admin: bool, menu_id: str):
        # Feature: button-driven-ui, Property 1: Keyboard visibility filtering by role
        user_id = SUPER_ADMIN_ID if is_admin else REGULAR_USER_ID
        context = _make_context(super_admin_id=SUPER_ADMIN_ID)

        markup = build_keyboard_from_registry(menu_id, user_id, context)

        # Collect all button labels from the built keyboard
        built_labels = {
            btn.text for row in markup.inline_keyboard for btn in row
        }

        # Get the button definitions for this menu
        button_defs = MENU_REGISTRY.get(menu_id, [])

        for btn_def in button_defs:
            if btn_def.visibility == "all":
                # All-visibility buttons must always be present
                assert btn_def.label in built_labels, (
                    f"Button '{btn_def.label}' with visibility='all' should be "
                    f"present in menu '{menu_id}' for "
                    f"{'admin' if is_admin else 'regular user'}"
                )
            elif btn_def.visibility == "admin":
                if is_admin:
                    # Admin buttons must be present for admin users
                    assert btn_def.label in built_labels, (
                        f"Button '{btn_def.label}' with visibility='admin' "
                        f"should be present for admin in menu '{menu_id}'"
                    )
                else:
                    # Admin buttons must be absent for non-admin users
                    assert btn_def.label not in built_labels, (
                        f"Button '{btn_def.label}' with visibility='admin' "
                        f"should NOT be present for regular user in menu "
                        f"'{menu_id}'"
                    )


# ---------------------------------------------------------------------------
# Property 3: Sub-menus include back button
# Feature: button-driven-ui, Property 3: Sub-menus include back button
# **Validates: Requirements 1.3, 2.6, 7.6, 16.2**
# ---------------------------------------------------------------------------


class TestProperty3BackButton:
    """Verify that sub-menus include a back button when built with back_callback."""

    @given(menu_id=sub_menu_id_st)
    @settings(max_examples=100)
    def test_sub_menus_have_back_button(self, menu_id: str):
        # Feature: button-driven-ui, Property 3: Sub-menus include back button
        context = _make_context(super_admin_id=SUPER_ADMIN_ID)

        markup = build_keyboard_from_registry(
            menu_id,
            SUPER_ADMIN_ID,
            context,
            back_callback="nav:parent_menu",
        )

        keyboard = markup.inline_keyboard
        assert len(keyboard) > 0, (
            f"Keyboard for sub-menu '{menu_id}' with back_callback should "
            f"not be empty"
        )

        # The last row should have exactly 1 button with "🔙 Back" in its label
        last_row = keyboard[-1]
        assert len(last_row) == 1, (
            f"Last row of sub-menu '{menu_id}' should have exactly 1 button "
            f"(the back button), got {len(last_row)}"
        )
        assert "🔙 Back" in last_row[0].text, (
            f"Last row button of sub-menu '{menu_id}' should contain "
            f"'🔙 Back', got '{last_row[0].text}'"
        )


# ---------------------------------------------------------------------------
# Property 4: ButtonDef structural validity
# Feature: button-driven-ui, Property 4: ButtonDef structural validity
# **Validates: Requirements 3.1, 21.1, 21.2**
# ---------------------------------------------------------------------------


class TestProperty4ButtonDefValidity:
    """Verify structural validity of all ButtonDefs in the registry."""

    @given(data=st.data())
    @settings(max_examples=100)
    def test_button_def_structural_validity(self, data):
        # Feature: button-driven-ui, Property 4: ButtonDef structural validity
        menu_id, btn_def = data.draw(
            st.sampled_from(ALL_BUTTON_DEFS),
            label="button_def",
        )

        # label must be non-empty
        assert btn_def.label, (
            f"ButtonDef in menu '{menu_id}' has empty label"
        )

        # callback_data must start with a valid namespace prefix
        assert any(
            btn_def.callback_data.startswith(prefix)
            for prefix in VALID_PREFIXES
        ), (
            f"ButtonDef '{btn_def.label}' in menu '{menu_id}' has "
            f"callback_data '{btn_def.callback_data}' that does not start "
            f"with a valid namespace prefix"
        )

        # visibility must be one of the allowed values
        assert btn_def.visibility in ("all", "admin", "custom"), (
            f"ButtonDef '{btn_def.label}' in menu '{menu_id}' has "
            f"invalid visibility '{btn_def.visibility}'"
        )

        # handler_id must be non-empty
        assert btn_def.handler_id, (
            f"ButtonDef '{btn_def.label}' in menu '{menu_id}' has "
            f"empty handler_id"
        )


# ---------------------------------------------------------------------------
# Property 10: Breadcrumb builder
# Feature: button-driven-ui, Property 10: Breadcrumb builder
# **Validates: Requirements 16.1**
# ---------------------------------------------------------------------------


class TestProperty10Breadcrumb:
    """Verify breadcrumb builder output format."""

    @given(path=breadcrumb_path_st)
    @settings(max_examples=100)
    def test_breadcrumb_format(self, path: list[str]):
        # Feature: button-driven-ui, Property 10: Breadcrumb builder
        result = build_breadcrumb(path)

        # Output must start with "📍 "
        assert result.startswith("📍 "), (
            f"Breadcrumb output should start with '📍 ', got: '{result}'"
        )

        # Output must contain all items joined by " > "
        expected = "📍 " + " > ".join(path)
        assert result == expected, (
            f"Breadcrumb output mismatch.\n"
            f"Expected: '{expected}'\n"
            f"Got:      '{result}'"
        )


# ---------------------------------------------------------------------------
# Property 11: Grid layout row width
# Feature: button-driven-ui, Property 11: Grid layout row width
# **Validates: Requirements 21.4**
# ---------------------------------------------------------------------------


class TestProperty11GridLayout:
    """Verify that grid layout respects column width constraints."""

    @given(menu_id=menu_id_st, columns=columns_st)
    @settings(max_examples=100)
    def test_grid_row_width(self, menu_id: str, columns: int):
        # Feature: button-driven-ui, Property 11: Grid layout row width
        context = _make_context(super_admin_id=SUPER_ADMIN_ID)

        # Build keyboard as admin to see all buttons
        markup = build_keyboard_from_registry(
            menu_id,
            SUPER_ADMIN_ID,
            context,
            columns=columns,
            back_callback="nav:back",
        )

        keyboard = markup.inline_keyboard
        if not keyboard:
            return  # Empty keyboard is trivially valid

        # Check every row except the last (back-button row)
        content_rows = keyboard[:-1]  # Exclude back-button row
        for i, row in enumerate(content_rows):
            assert len(row) <= columns, (
                f"Row {i} in menu '{menu_id}' with columns={columns} has "
                f"{len(row)} buttons, expected at most {columns}"
            )
