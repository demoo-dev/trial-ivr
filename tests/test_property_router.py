"""Property-based tests for the menu router dispatch system.

Uses Hypothesis to verify correctness properties across generated inputs.
Tests cover: router dispatch to correct handler, unrecognized callback
prefix handling, and pattern non-overlap between Live_Control_Panel
and menu callbacks.

Properties tested: 2, 5, 6
"""

from __future__ import annotations

import re

from hypothesis import given, settings, assume
from hypothesis import strategies as st

from bot.menus.router import MENU_PATTERN, LIVE_PANEL_PATTERN, _find_button_def
from bot.menus.menu_registry import MENU_REGISTRY, ButtonDef


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# All ButtonDefs across the entire registry (flattened)
ALL_BUTTON_DEFS: list[ButtonDef] = [
    btn
    for buttons in MENU_REGISTRY.values()
    for btn in buttons
]

# Known menu namespace prefixes (must match MENU_PATTERN groups)
MENU_PREFIXES = [
    "menu", "admin", "setup", "tutorial", "campaign",
    "agent_mgmt", "recording", "route", "ivr", "trunk",
    "call", "nav",
]

# Known Live_Control_Panel prefixes (must match LIVE_PANEL_PATTERN groups)
LIVE_PANEL_PREFIXES = [
    "mute", "unmute", "hold", "hold_music", "hold_cancel",
    "resume", "transfer", "hangup", "voice_effect", "translate",
    "noop",
]

# Combined set of all known prefixes for filtering in Property 5
ALL_KNOWN_PREFIXES = MENU_PREFIXES + LIVE_PANEL_PREFIXES


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Strategy that draws from all ButtonDefs in the registry
button_def_st = st.sampled_from(ALL_BUTTON_DEFS)

# Strategy for random strings (used in Property 5)
random_string_st = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N", "P", "S")),
    min_size=1,
    max_size=60,
)


# ---------------------------------------------------------------------------
# Property 2: Router dispatches callback_data to correct handler
# Feature: button-driven-ui, Property 2: Router dispatches callback_data to correct handler
# **Validates: Requirements 1.2, 3.2**
# ---------------------------------------------------------------------------


class TestProperty2RouterDispatch:
    """Verify that the router dispatches callback_data to the correct handler."""

    @given(btn_def=button_def_st)
    @settings(max_examples=100)
    def test_callback_data_resolves_to_correct_handler(self, btn_def: ButtonDef):
        # Feature: button-driven-ui, Property 2: Router dispatches callback_data to correct handler
        result = _find_button_def(btn_def.callback_data)

        # _find_button_def must find a matching ButtonDef
        assert result is not None, (
            f"_find_button_def('{btn_def.callback_data}') returned None, "
            f"expected to find ButtonDef with handler_id='{btn_def.handler_id}'"
        )

        # The returned ButtonDef must have the correct handler_id
        assert result.handler_id == btn_def.handler_id, (
            f"_find_button_def('{btn_def.callback_data}') returned "
            f"handler_id='{result.handler_id}', expected '{btn_def.handler_id}'"
        )


# ---------------------------------------------------------------------------
# Property 5: Unrecognized callback prefix produces error
# Feature: button-driven-ui, Property 5: Unrecognized callback prefix produces error
# **Validates: Requirements 3.3**
# ---------------------------------------------------------------------------


class TestProperty5UnrecognizedPrefix:
    """Verify that unrecognized callback data is not found in the registry."""

    @given(random_str=random_string_st)
    @settings(max_examples=100)
    def test_unrecognized_callback_returns_none(self, random_str: str):
        # Feature: button-driven-ui, Property 5: Unrecognized callback prefix produces error

        # Filter out strings that start with any known prefix followed by ':'
        assume(
            not any(
                random_str.startswith(prefix + ":")
                for prefix in ALL_KNOWN_PREFIXES
            )
        )

        # The router should not find a ButtonDef for this random string
        result = _find_button_def(random_str)

        assert result is None, (
            f"_find_button_def('{random_str}') returned a ButtonDef "
            f"(label='{result.label}', handler_id='{result.handler_id}'), "
            f"but the string does not start with any known prefix"
        )


# ---------------------------------------------------------------------------
# Property 6: Pattern non-overlap between Live_Control_Panel and menu callbacks
# Feature: button-driven-ui, Property 6: Pattern non-overlap
# **Validates: Requirements 3.4**
# ---------------------------------------------------------------------------


class TestProperty6PatternNonOverlap:
    """Verify that Live_Control_Panel and menu callback patterns do not overlap."""

    @given(data=st.data())
    @settings(max_examples=100)
    def test_live_panel_prefixes_match_only_live_pattern(self, data):
        # Feature: button-driven-ui, Property 6: Pattern non-overlap
        prefix = data.draw(
            st.sampled_from(LIVE_PANEL_PREFIXES),
            label="live_panel_prefix",
        )
        test_string = prefix + ":test_value"

        # Must match LIVE_PANEL_PATTERN
        assert LIVE_PANEL_PATTERN.match(test_string), (
            f"Live_Control_Panel prefix '{prefix}:' should match "
            f"LIVE_PANEL_PATTERN but did not"
        )

        # Must NOT match MENU_PATTERN
        assert not MENU_PATTERN.match(test_string), (
            f"Live_Control_Panel prefix '{prefix}:' should NOT match "
            f"MENU_PATTERN but it did"
        )

    @given(data=st.data())
    @settings(max_examples=100)
    def test_menu_prefixes_match_only_menu_pattern(self, data):
        # Feature: button-driven-ui, Property 6: Pattern non-overlap
        prefix = data.draw(
            st.sampled_from(MENU_PREFIXES),
            label="menu_prefix",
        )
        test_string = prefix + ":test_value"

        # Must match MENU_PATTERN
        assert MENU_PATTERN.match(test_string), (
            f"Menu prefix '{prefix}:' should match MENU_PATTERN but did not"
        )

        # Must NOT match LIVE_PANEL_PATTERN
        assert not LIVE_PANEL_PATTERN.match(test_string), (
            f"Menu prefix '{prefix}:' should NOT match LIVE_PANEL_PATTERN "
            f"but it did"
        )
