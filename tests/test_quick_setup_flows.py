"""Unit tests for bot.menus.flows.quick_setup and bot.menus.flows.admin_setup.

Tests cover:
- Full Agent Quick Setup walkthrough with valid inputs
- Admin Quick Setup choice screen for Super_Admin
- Validation errors at each step trigger re-prompt
- Skip at each step advances without saving
- Cancel returns to Main Menu

Requirements: 4.1, 4.2, 4.3, 4.4, 5.1, 5.2, 5.3
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.ext import ConversationHandler

from bot.menus.flows.quick_setup import (
    SET_PHONE,
    SET_CID,
    SET_CIDNAME,
    SET_ROUTE,
    _cancel,
    _entry,
    _receive_cid,
    _receive_cidname,
    _receive_phone,
    _receive_route,
    _skip_cid,
    _skip_cidname,
    _skip_phone,
    _skip_route,
)
from bot.menus.flows.admin_setup import (
    _entry as admin_entry,
    _is_super_admin,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

USER_ID = 100
SUPER_ADMIN_ID = 999


def _make_update_with_message(text: str, user_id: int = USER_ID) -> MagicMock:
    """Build a mock Update whose .message.text is *text*."""
    update = MagicMock()
    update.effective_user = MagicMock()
    update.effective_user.id = user_id
    update.message = MagicMock()
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


def _make_update_with_callback(data: str, user_id: int = USER_ID) -> MagicMock:
    """Build a mock Update whose .callback_query.data is *data*."""
    update = MagicMock()
    update.effective_user = MagicMock()
    update.effective_user.id = user_id
    update.callback_query = MagicMock()
    update.callback_query.data = data
    update.callback_query.answer = AsyncMock()
    update.callback_query.edit_message_text = AsyncMock()
    update.callback_query.from_user = MagicMock()
    update.callback_query.from_user.id = user_id
    return update


def _make_context(user_id: int = USER_ID) -> MagicMock:
    """Build a minimal mock PTB context."""
    context = MagicMock()
    context.bot_data = {"SUPER_ADMIN_ID": SUPER_ADMIN_ID}
    context.user_data = {}
    return context


def _make_mock_agent(**overrides):
    """Return a MagicMock that behaves like an Agent row."""
    agent = MagicMock()
    agent.phone_number = overrides.get("phone_number", None)
    agent.caller_id = overrides.get("caller_id", None)
    agent.caller_id_name = overrides.get("caller_id_name", None)
    agent.route = overrides.get("route", None)
    return agent


def _mock_session_with_agent(agent):
    """Return an AsyncMock session whose execute().scalar_one_or_none() returns *agent*."""
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = agent

    session = AsyncMock()
    session.execute = AsyncMock(return_value=mock_result)
    session.commit = AsyncMock()
    return session


# ---------------------------------------------------------------------------
# 1. Full Agent Quick Setup walkthrough with valid inputs
# ---------------------------------------------------------------------------


class TestAgentQuickSetupWalkthrough:
    """Test the full 4-step Agent Quick Setup with valid inputs at each step."""

    @pytest.mark.asyncio
    @patch("bot.menus.flows.quick_setup.get_session")
    async def test_receive_phone_valid_saves_and_returns_set_cid(self, mock_get_session):
        """Valid phone number saves to DB and returns SET_CID."""
        agent = _make_mock_agent()
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("+1234567890")
        context = _make_context()
        context.user_data["qsetup"] = {}

        result = await _receive_phone(update, context)

        assert result == SET_CID
        assert agent.phone_number == "+1234567890"
        session.commit.assert_awaited_once()
        assert context.user_data["qsetup"]["phone"] == "+1234567890"

    @pytest.mark.asyncio
    @patch("bot.menus.flows.quick_setup.get_session")
    async def test_receive_cid_valid_saves_and_returns_set_cidname(self, mock_get_session):
        """Valid caller ID saves to DB and returns SET_CIDNAME."""
        agent = _make_mock_agent()
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("+9876543210")
        context = _make_context()
        context.user_data["qsetup"] = {}

        result = await _receive_cid(update, context)

        assert result == SET_CIDNAME
        assert agent.caller_id == "+9876543210"
        session.commit.assert_awaited_once()
        assert context.user_data["qsetup"]["cid"] == "+9876543210"

    @pytest.mark.asyncio
    @patch("bot.menus.flows.quick_setup.get_session")
    async def test_receive_cidname_valid_saves_and_returns_set_route(self, mock_get_session):
        """Valid CID name saves to DB and returns SET_ROUTE."""
        agent = _make_mock_agent()
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("Acme Corp Support")
        context = _make_context()
        context.user_data["qsetup"] = {}

        result = await _receive_cidname(update, context)

        assert result == SET_ROUTE
        assert agent.caller_id_name == "Acme Corp Support"
        session.commit.assert_awaited_once()
        assert context.user_data["qsetup"]["cidname"] == "Acme Corp Support"

    @pytest.mark.asyncio
    @patch("bot.menus.flows.quick_setup.get_session")
    async def test_receive_route_valid_saves_and_returns_end(self, mock_get_session):
        """Valid route selection saves to DB and returns ConversationHandler.END."""
        agent = _make_mock_agent()
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("qsetup:route:M")
        context = _make_context()
        context.user_data["qsetup"] = {"phone": "+1234567890", "cid": "+9876543210", "cidname": "Acme"}

        result = await _receive_route(update, context)

        assert result == ConversationHandler.END
        assert agent.route == "M"
        session.commit.assert_awaited_once()


# ---------------------------------------------------------------------------
# 2. Admin Quick Setup choice screen for Super_Admin
# ---------------------------------------------------------------------------


class TestAdminQuickSetupEntry:
    """Test that _entry in admin_setup checks admin access."""

    @pytest.mark.asyncio
    async def test_entry_allows_super_admin(self):
        """Super_Admin should be allowed into admin setup (returns CONFIGURE_TRUNKS_PRIMARY=0)."""
        update = _make_update_with_callback("setup:admin_quick", user_id=SUPER_ADMIN_ID)
        context = _make_context()

        result = await admin_entry(update, context)

        # CONFIGURE_TRUNKS_PRIMARY = 0
        assert result == 0
        # Verify the setup scratch space was initialised
        assert "asetup" in context.user_data

    @pytest.mark.asyncio
    async def test_entry_denies_non_admin(self):
        """Non-admin user should be denied and returned to END."""
        update = _make_update_with_callback("setup:admin_quick", user_id=USER_ID)
        context = _make_context()

        result = await admin_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()

    def test_is_super_admin_helper(self):
        """_is_super_admin returns True only for matching user_id."""
        context = _make_context()
        assert _is_super_admin(SUPER_ADMIN_ID, context) is True
        assert _is_super_admin(USER_ID, context) is False


# ---------------------------------------------------------------------------
# 3. Validation errors at each step trigger re-prompt
# ---------------------------------------------------------------------------


class TestValidationErrors:
    """Test that invalid inputs at each step return the same state (re-prompt)."""

    @pytest.mark.asyncio
    async def test_invalid_phone_returns_set_phone(self):
        """Invalid phone number should return SET_PHONE (re-prompt)."""
        update = _make_update_with_message("not-a-phone")
        context = _make_context()

        result = await _receive_phone(update, context)

        assert result == SET_PHONE
        update.message.reply_text.assert_awaited_once()
        call_text = update.message.reply_text.call_args.args[0]
        assert "Invalid" in call_text

    @pytest.mark.asyncio
    async def test_invalid_cid_returns_set_cid(self):
        """Invalid caller ID should return SET_CID (re-prompt)."""
        update = _make_update_with_message("abc")
        context = _make_context()

        result = await _receive_cid(update, context)

        assert result == SET_CID
        update.message.reply_text.assert_awaited_once()
        call_text = update.message.reply_text.call_args.args[0]
        assert "Invalid" in call_text

    @pytest.mark.asyncio
    async def test_too_long_cidname_returns_set_cidname(self):
        """CID name >50 chars should return SET_CIDNAME (re-prompt)."""
        long_name = "A" * 51
        update = _make_update_with_message(long_name)
        context = _make_context()

        result = await _receive_cidname(update, context)

        assert result == SET_CIDNAME
        update.message.reply_text.assert_awaited_once()
        call_text = update.message.reply_text.call_args.args[0]
        assert "too long" in call_text.lower() or "50" in call_text

    @pytest.mark.asyncio
    async def test_invalid_route_returns_set_route(self):
        """Invalid route selection should return SET_ROUTE (re-prompt)."""
        update = _make_update_with_callback("qsetup:route:X")
        context = _make_context()

        result = await _receive_route(update, context)

        assert result == SET_ROUTE
        update.callback_query.edit_message_text.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Invalid" in call_text or "invalid" in call_text.lower()


# ---------------------------------------------------------------------------
# 4. Skip at each step advances without saving
# ---------------------------------------------------------------------------


class TestSkipAtEachStep:
    """Test that Skip at each step advances to the next state without saving."""

    @pytest.mark.asyncio
    async def test_skip_phone_returns_set_cid(self):
        """Skipping phone should advance to SET_CID."""
        update = _make_update_with_callback("qsetup:skip")
        context = _make_context()

        result = await _skip_phone(update, context)

        assert result == SET_CID
        update.callback_query.answer.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "skipped" in call_text.lower() or "Skip" in call_text

    @pytest.mark.asyncio
    async def test_skip_cid_returns_set_cidname(self):
        """Skipping CID should advance to SET_CIDNAME."""
        update = _make_update_with_callback("qsetup:skip")
        context = _make_context()

        result = await _skip_cid(update, context)

        assert result == SET_CIDNAME
        update.callback_query.answer.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "skipped" in call_text.lower() or "Skip" in call_text

    @pytest.mark.asyncio
    async def test_skip_cidname_returns_set_route(self):
        """Skipping CID name should advance to SET_ROUTE."""
        update = _make_update_with_callback("qsetup:skip")
        context = _make_context()

        result = await _skip_cidname(update, context)

        assert result == SET_ROUTE
        update.callback_query.answer.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "skipped" in call_text.lower() or "Skip" in call_text

    @pytest.mark.asyncio
    async def test_skip_route_returns_end(self):
        """Skipping route should show summary and return END."""
        update = _make_update_with_callback("qsetup:skip")
        context = _make_context()
        context.user_data["qsetup"] = {}

        result = await _skip_route(update, context)

        assert result == ConversationHandler.END
        update.callback_query.answer.assert_awaited_once()


# ---------------------------------------------------------------------------
# 5. Cancel returns to Main Menu
# ---------------------------------------------------------------------------


class TestCancelReturnsToMainMenu:
    """Test that Cancel returns ConversationHandler.END."""

    @pytest.mark.asyncio
    async def test_cancel_returns_end(self):
        """Cancel should return ConversationHandler.END and clean up state."""
        update = _make_update_with_callback("qsetup:cancel")
        context = _make_context()
        context.user_data["qsetup"] = {"phone": "+1234567890"}

        result = await _cancel(update, context)

        assert result == ConversationHandler.END
        update.callback_query.answer.assert_awaited_once()
        update.callback_query.edit_message_text.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "cancelled" in call_text.lower() or "Cancel" in call_text
        # Verify state was cleaned up
        assert "qsetup" not in context.user_data
