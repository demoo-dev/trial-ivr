"""Unit tests for access control enforcement at handler level.

Tests cover:
1. Non-admin pressing admin-only callback_data gets restriction message
2. Non-admin selecting Campaign Mode gets restriction message
3. Non-admin accessing recording features gets restriction message

Requirements: 7.5, 10.7
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram import Update
from telegram.ext import ConversationHandler

from bot.menus.router import menu_router_callback
from bot.menus.flows.campaign_flows import (
    _new_campaign_entry,
    _campaign_status_entry,
    _start_campaign_entry,
)
from bot.menus.flows.recording_flows import (
    _list_recordings_entry,
    _filter_by_agent_entry,
    _filter_by_date_entry,
    _purge_recordings_entry,
)


# ---------------------------------------------------------------------------
# Helpers (same patterns as test_action_handlers.py)
# ---------------------------------------------------------------------------

ADMIN_ID = 999
NON_ADMIN_ID = 100


def _make_update(callback_data: str, user_id: int = NON_ADMIN_ID) -> MagicMock:
    """Build a mock Update with a callback_query carrying *callback_data*."""
    update = MagicMock(spec=Update)
    update.effective_user = MagicMock()
    update.effective_user.id = user_id

    query = MagicMock()
    query.data = callback_data
    query.from_user = MagicMock()
    query.from_user.id = user_id
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    query.message = MagicMock()
    query.message.reply_text = AsyncMock()

    update.callback_query = query
    return update


def _make_context(**bot_data_overrides) -> MagicMock:
    """Build a minimal mock PTB context."""
    context = MagicMock()
    bot_data = {"SUPER_ADMIN_ID": ADMIN_ID}
    bot_data.update(bot_data_overrides)
    context.bot_data = bot_data
    context.user_data = {}
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()
    return context


# ---------------------------------------------------------------------------
# 1. Non-admin pressing admin-only callback_data gets restriction message
# ---------------------------------------------------------------------------


class TestAdminOnlyCallbackRestriction:
    """Non-admin users pressing admin-only callback_data should receive
    a restriction message via the router's access control check."""

    ADMIN_ONLY_CALLBACKS = [
        "admin:agent_mgmt",
        "admin:live_calls",
        "admin:call_history",
        "admin:recordings",
        "admin:route_config",
        "admin:campaigns",
        "admin:ivr_config",
        "admin:trunk_health",
    ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("callback_data", ADMIN_ONLY_CALLBACKS)
    async def test_non_admin_gets_restriction(self, callback_data: str):
        """Non-admin pressing an admin-only button should get a restriction alert."""
        update = _make_update(callback_data, user_id=NON_ADMIN_ID)
        context = _make_context()

        await menu_router_callback(update, context)

        query = update.callback_query
        # The router should answer with a restriction alert
        # Check that answer was called with the restriction message
        answer_calls = query.answer.call_args_list
        # First call is the immediate answer(), second (if any) is the alert
        # The router calls answer() first, then checks access control and
        # calls answer() again with the restriction message
        restriction_found = False
        for call in answer_calls:
            args = call.args if call.args else ()
            kwargs = call.kwargs if call.kwargs else {}
            text = args[0] if args else kwargs.get("text", "")
            if "restricted" in str(text).lower():
                restriction_found = True
                break
        assert restriction_found, (
            f"Expected restriction message for non-admin pressing {callback_data!r}"
        )


# ---------------------------------------------------------------------------
# 2. Non-admin selecting Campaign Mode gets restriction message
# ---------------------------------------------------------------------------


class TestCampaignModeRestriction:
    """Non-admin users attempting to enter campaign flows should receive
    a restriction message."""

    @pytest.mark.asyncio
    async def test_non_admin_new_campaign_restricted(self):
        """Non-admin pressing New Campaign entry should see restriction and END."""
        update = _make_update("campaign:new", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _new_campaign_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_non_admin_campaign_status_restricted(self, mock_get_session):
        """Non-admin pressing Campaign Status entry should see restriction and END."""
        update = _make_update("campaign:status", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _campaign_status_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_non_admin_start_campaign_restricted(self, mock_get_session):
        """Non-admin pressing Start Campaign entry should see restriction and END."""
        update = _make_update("campaign:start", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _start_campaign_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()


# ---------------------------------------------------------------------------
# 3. Non-admin accessing recording features gets restriction message
# ---------------------------------------------------------------------------


class TestRecordingAccessRestriction:
    """Non-admin users attempting to access recording features should receive
    a restriction message."""

    @pytest.mark.asyncio
    async def test_non_admin_list_recordings_restricted(self):
        """Non-admin pressing List Recordings should see restriction and END."""
        update = _make_update("recording:list", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _list_recordings_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_non_admin_filter_by_agent_restricted(self):
        """Non-admin pressing Filter by Agent should see restriction and END."""
        update = _make_update("recording:by_agent", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _filter_by_agent_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_non_admin_filter_by_date_restricted(self):
        """Non-admin pressing Filter by Date should see restriction and END."""
        update = _make_update("recording:by_date", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _filter_by_date_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_non_admin_purge_recordings_restricted(self):
        """Non-admin pressing Purge Recordings should see restriction and END."""
        update = _make_update("recording:purge", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _purge_recordings_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()
