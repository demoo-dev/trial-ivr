"""Unit tests for bot.menus.flows.self_service_flows and bot.menus.flows.route_flows.

Tests cover:
- Set Phone: valid E.164 saves, invalid re-prompts
- Set Caller ID: valid E.164 saves
- Set CID Name: valid saves, too-long re-prompts
- Set Route: valid route saves, invalid route re-prompts
- Cancel returns to parent menu (ConversationHandler.END)
- Skip advances without saving (ConversationHandler.END)

Requirements: 4.4, 15.1, 15.2, 15.3, 18.2, 18.4
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.ext import ConversationHandler

from bot.menus.flows.self_service_flows import (
    SET_PHONE_WAITING,
    SET_CID_WAITING,
    SET_CIDNAME_WAITING,
    _flow_cancel as ss_flow_cancel,
    _flow_skip,
    _set_cidname_receive,
    _set_cid_receive,
    _set_phone_receive,
)
from bot.menus.flows.route_flows import (
    SELECT_ROUTE,
    _flow_cancel as rt_flow_cancel,
    _set_route_select,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

USER_ID = 100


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


def _make_context() -> MagicMock:
    """Build a minimal mock PTB context."""
    context = MagicMock()
    context.bot_data = {"SUPER_ADMIN_ID": "999"}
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
# 1. Set Phone — valid input saves correctly
# ---------------------------------------------------------------------------


class TestSetPhoneReceive:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.self_service_flows.get_session")
    async def test_valid_phone_saves(self, mock_get_session):
        """Valid E.164 phone number should update Agent.phone_number and return END."""
        agent = _make_mock_agent()
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("+1234567890")
        context = _make_context()

        result = await _set_phone_receive(update, context)

        assert result == ConversationHandler.END
        assert agent.phone_number == "+1234567890"
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_invalid_phone_reprompts(self):
        """Invalid phone number should return SET_PHONE_WAITING (re-prompt)."""
        update = _make_update_with_message("not-a-phone")
        context = _make_context()

        result = await _set_phone_receive(update, context)

        assert result == SET_PHONE_WAITING
        update.message.reply_text.assert_awaited_once()
        call_args = update.message.reply_text.call_args
        assert "Invalid" in call_args.args[0] or "Invalid" in str(call_args)


# ---------------------------------------------------------------------------
# 2. Set Caller ID — valid input saves correctly
# ---------------------------------------------------------------------------


class TestSetCidReceive:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.self_service_flows.get_session")
    async def test_valid_cid_saves(self, mock_get_session):
        """Valid E.164 caller ID should update Agent.caller_id and return END."""
        agent = _make_mock_agent(caller_id_name="Test Name")
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("+9876543210")
        context = _make_context()

        result = await _set_cid_receive(update, context)

        assert result == ConversationHandler.END
        assert agent.caller_id == "+9876543210"
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_invalid_cid_reprompts(self):
        """Invalid caller ID should return SET_CID_WAITING (re-prompt)."""
        update = _make_update_with_message("abc")
        context = _make_context()

        result = await _set_cid_receive(update, context)

        assert result == SET_CID_WAITING
        update.message.reply_text.assert_awaited_once()


# ---------------------------------------------------------------------------
# 3. Set CID Name — valid and too-long inputs
# ---------------------------------------------------------------------------


class TestSetCidnameReceive:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.self_service_flows.get_session")
    async def test_valid_cidname_saves(self, mock_get_session):
        """CID name ≤50 chars should update Agent.caller_id_name and return END."""
        agent = _make_mock_agent(caller_id="+ 15551234567")
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("Acme Corp Support")
        context = _make_context()

        result = await _set_cidname_receive(update, context)

        assert result == ConversationHandler.END
        assert agent.caller_id_name == "Acme Corp Support"
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_cidname_too_long_reprompts(self):
        """CID name >50 chars should return SET_CIDNAME_WAITING (re-prompt)."""
        long_name = "A" * 51
        update = _make_update_with_message(long_name)
        context = _make_context()

        result = await _set_cidname_receive(update, context)

        assert result == SET_CIDNAME_WAITING
        update.message.reply_text.assert_awaited_once()
        call_text = update.message.reply_text.call_args.args[0]
        assert "too long" in call_text.lower() or "50" in call_text


# ---------------------------------------------------------------------------
# 4. Cancel returns to parent menu
# ---------------------------------------------------------------------------


class TestFlowCancel:
    @pytest.mark.asyncio
    async def test_self_service_cancel_returns_end(self):
        """Cancel in self-service flows should return ConversationHandler.END."""
        update = _make_update_with_callback("flow:cancel")
        context = _make_context()

        result = await ss_flow_cancel(update, context)

        assert result == ConversationHandler.END
        update.callback_query.answer.assert_awaited_once()
        update.callback_query.edit_message_text.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Cancelled" in call_text

    @pytest.mark.asyncio
    async def test_route_cancel_returns_end(self):
        """Cancel in route flows should return ConversationHandler.END."""
        update = _make_update_with_callback("flow:cancel")
        context = _make_context()

        result = await rt_flow_cancel(update, context)

        assert result == ConversationHandler.END
        update.callback_query.answer.assert_awaited_once()


# ---------------------------------------------------------------------------
# 5. Skip advances without saving
# ---------------------------------------------------------------------------


class TestFlowSkip:
    @pytest.mark.asyncio
    async def test_skip_returns_end(self):
        """Skip should return ConversationHandler.END without saving."""
        update = _make_update_with_callback("flow:skip")
        context = _make_context()

        result = await _flow_skip(update, context)

        assert result == ConversationHandler.END
        update.callback_query.answer.assert_awaited_once()
        update.callback_query.edit_message_text.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Skipped" in call_text


# ---------------------------------------------------------------------------
# 6. Set Route — valid and invalid selections
# ---------------------------------------------------------------------------


class TestSetRouteSelect:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.route_flows.get_session")
    async def test_valid_route_saves(self, mock_get_session):
        """Selecting a valid route (M/R/B) should update Agent.route and return END."""
        agent = _make_mock_agent()
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("route:select:M")
        context = _make_context()

        result = await _set_route_select(update, context)

        assert result == ConversationHandler.END
        assert agent.route == "M"
        session.commit.assert_awaited_once()
        # Verify success message was shown
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Main" in call_text or "updated" in call_text.lower()

    @pytest.mark.asyncio
    async def test_invalid_route_reprompts(self):
        """Selecting an invalid route should return SELECT_ROUTE (re-prompt)."""
        update = _make_update_with_callback("route:select:X")
        context = _make_context()

        result = await _set_route_select(update, context)

        assert result == SELECT_ROUTE
        update.callback_query.edit_message_text.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Invalid" in call_text or "invalid" in call_text.lower()

    @pytest.mark.asyncio
    async def test_malformed_callback_reprompts(self):
        """Callback data with too few parts should return SELECT_ROUTE."""
        update = _make_update_with_callback("route:select")
        context = _make_context()

        result = await _set_route_select(update, context)

        assert result == SELECT_ROUTE
