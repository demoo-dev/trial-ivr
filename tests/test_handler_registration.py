"""Integration tests for handler registration and coexistence.

Tests cover:
1. Live_Control_Panel callbacks match LIVE_PANEL_PATTERN and NOT MENU_PATTERN
2. Menu callbacks match MENU_PATTERN and NOT LIVE_PANEL_PATTERN
3. ConversationHandlers are returned by get_all_conversation_handlers
4. All ConversationHandlers have correct settings (timeout=300, allow_reentry=True)

Requirements: 3.4, 17.1, 17.2
"""

from __future__ import annotations

import pytest
from telegram.ext import ConversationHandler

from bot.menus import LIVE_PANEL_PATTERN, MENU_PATTERN, get_all_conversation_handlers


# ---------------------------------------------------------------------------
# 1. Live_Control_Panel callbacks match LIVE_PANEL_PATTERN and NOT MENU_PATTERN
# ---------------------------------------------------------------------------


class TestLivePanelPatternMatching:
    """Verify that Live_Control_Panel callback prefixes match LIVE_PANEL_PATTERN
    and do NOT match MENU_PATTERN."""

    LIVE_PANEL_CALLBACKS = [
        "mute:channel123",
        "unmute:channel123",
        "hold:channel123",
        "hold_music:channel123:default",
        "hold_cancel:channel123",
        "resume:channel123",
        "transfer:channel123",
        "hangup:channel123",
        "voice_effect:channel123",
        "translate:channel123",
        "noop:placeholder",
    ]

    @pytest.mark.parametrize("callback_data", LIVE_PANEL_CALLBACKS)
    def test_live_panel_matches_live_pattern(self, callback_data: str):
        """Each Live_Control_Panel callback_data should match LIVE_PANEL_PATTERN."""
        assert LIVE_PANEL_PATTERN.search(callback_data) is not None, (
            f"{callback_data!r} should match LIVE_PANEL_PATTERN"
        )

    @pytest.mark.parametrize("callback_data", LIVE_PANEL_CALLBACKS)
    def test_live_panel_does_not_match_menu_pattern(self, callback_data: str):
        """Each Live_Control_Panel callback_data should NOT match MENU_PATTERN."""
        assert MENU_PATTERN.search(callback_data) is None, (
            f"{callback_data!r} should NOT match MENU_PATTERN"
        )


# ---------------------------------------------------------------------------
# 2. Menu callbacks match MENU_PATTERN and NOT LIVE_PANEL_PATTERN
# ---------------------------------------------------------------------------


class TestMenuPatternMatching:
    """Verify that menu-namespaced callback prefixes match MENU_PATTERN
    and do NOT match LIVE_PANEL_PATTERN."""

    MENU_CALLBACKS = [
        "menu:make_call",
        "menu:set_phone",
        "menu:status",
        "menu:admin_panel",
        "admin:agent_mgmt",
        "admin:live_calls",
        "admin:recordings",
        "admin:campaigns",
        "admin:trunk_health",
        "setup:agent_quick",
        "setup:admin_quick",
        "tutorial:topics",
        "tutorial:topic:phone_setup:0",
        "campaign:new",
        "campaign:status",
        "agent_mgmt:view",
        "agent_mgmt:edit",
        "recording:list",
        "recording:purge",
        "route:M",
        "ivr:list",
        "ivr:create",
        "trunk:main-trunk",
        "call:direct",
        "call:campaign",
        "nav:main_menu",
        "nav:admin_panel",
    ]

    @pytest.mark.parametrize("callback_data", MENU_CALLBACKS)
    def test_menu_matches_menu_pattern(self, callback_data: str):
        """Each menu callback_data should match MENU_PATTERN."""
        assert MENU_PATTERN.search(callback_data) is not None, (
            f"{callback_data!r} should match MENU_PATTERN"
        )

    @pytest.mark.parametrize("callback_data", MENU_CALLBACKS)
    def test_menu_does_not_match_live_panel_pattern(self, callback_data: str):
        """Each menu callback_data should NOT match LIVE_PANEL_PATTERN."""
        assert LIVE_PANEL_PATTERN.search(callback_data) is None, (
            f"{callback_data!r} should NOT match LIVE_PANEL_PATTERN"
        )


# ---------------------------------------------------------------------------
# 3. get_all_conversation_handlers returns non-empty list of ConversationHandlers
# ---------------------------------------------------------------------------


class TestGetAllConversationHandlers:
    """Verify that get_all_conversation_handlers returns a non-empty list
    of ConversationHandler instances."""

    def test_returns_non_empty_list(self):
        """get_all_conversation_handlers should return a non-empty list."""
        handlers = get_all_conversation_handlers()
        assert isinstance(handlers, list)
        assert len(handlers) > 0, "Expected at least one ConversationHandler"

    def test_all_items_are_conversation_handlers(self):
        """Every item returned should be a ConversationHandler instance."""
        handlers = get_all_conversation_handlers()
        for handler in handlers:
            assert isinstance(handler, ConversationHandler), (
                f"Expected ConversationHandler, got {type(handler).__name__}"
            )


# ---------------------------------------------------------------------------
# 4. All ConversationHandlers have correct settings
# ---------------------------------------------------------------------------


class TestConversationHandlerSettings:
    """Verify that each ConversationHandler has conversation_timeout=300
    and allow_reentry=True."""

    def test_all_handlers_have_timeout_300(self):
        """Each ConversationHandler should have conversation_timeout=300."""
        handlers = get_all_conversation_handlers()
        for handler in handlers:
            assert handler.conversation_timeout == 300, (
                f"Handler {handler!r} has conversation_timeout="
                f"{handler.conversation_timeout}, expected 300"
            )

    def test_all_handlers_have_allow_reentry(self):
        """Each ConversationHandler should have allow_reentry=True."""
        handlers = get_all_conversation_handlers()
        for handler in handlers:
            assert handler.allow_reentry is True, (
                f"Handler {handler!r} has allow_reentry="
                f"{handler.allow_reentry}, expected True"
            )
