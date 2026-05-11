"""Unit tests for bot.menus.flows.call_flow — Direct Call flow.

Tests cover:
- Valid phone number initiates call successfully
- Invalid phone number triggers re-prompt
- Agent not found returns END with error
- Unauthorized agent returns END with error
- Agent missing phone number returns END with error
- Agent missing route returns END with error
- Call manager not available returns END with error
- Call initiation failure returns END with error
- Cancel returns to call mode menu (ConversationHandler.END)
- Timeout clears state and sends message

Requirements: 7.1, 7.2, 7.3, 7.6, 18.1
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.ext import ConversationHandler

from bot.menus.flows.call_flow import (
    WAITING_NUMBER,
    _call_flow_cancel,
    _call_flow_entry,
    _call_flow_receive_number,
    _call_flow_timeout,
    build_call_flow_handler,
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


def _make_context(**bot_data_overrides) -> MagicMock:
    """Build a minimal mock PTB context."""
    context = MagicMock()
    bot_data = {"SUPER_ADMIN_ID": "999"}
    bot_data.update(bot_data_overrides)
    context.bot_data = bot_data
    context.user_data = {}
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()
    return context


def _make_mock_agent(**overrides):
    """Return a MagicMock that behaves like an Agent row."""
    agent = MagicMock()
    agent.phone_number = overrides.get("phone_number", "+15551234567")
    agent.caller_id = overrides.get("caller_id", "+15559876543")
    agent.caller_id_name = overrides.get("caller_id_name", "Test Agent")
    agent.route = overrides.get("route", "M")
    agent.is_authorized = overrides.get("is_authorized", True)
    agent.telegram_id = overrides.get("telegram_id", USER_ID)
    return agent


def _mock_session_with_agent(agent):
    """Return an AsyncMock session whose execute().scalar_one_or_none() returns *agent*."""
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = agent

    session = AsyncMock()
    session.execute = AsyncMock(return_value=mock_result)
    session.commit = AsyncMock()
    return session


def _make_call_manager(success: bool = True, call_id: str = "call-123", message: str = "Call initiated"):
    """Return a mock call_manager with initiate_call configured."""
    cm = AsyncMock()
    cm.initiate_call = AsyncMock(return_value={
        "success": success,
        "call_id": call_id,
        "message": message,
    })
    return cm


# ---------------------------------------------------------------------------
# 1. Entry point
# ---------------------------------------------------------------------------


class TestCallFlowEntry:
    @pytest.mark.asyncio
    async def test_entry_prompts_for_number(self):
        """Entry should answer callback, edit message, and return WAITING_NUMBER."""
        update = _make_update_with_callback("call:direct")
        context = _make_context()

        result = await _call_flow_entry(update, context)

        assert result == WAITING_NUMBER
        update.callback_query.answer.assert_awaited_once()
        update.callback_query.edit_message_text.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Direct Call" in call_text
        assert "E.164" in call_text


# ---------------------------------------------------------------------------
# 2. Valid phone number initiates call
# ---------------------------------------------------------------------------


class TestCallFlowReceiveNumber:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.call_flow.get_session")
    async def test_valid_number_initiates_call(self, mock_get_session):
        """Valid phone + authorized agent should initiate call and return END."""
        agent = _make_mock_agent()
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        call_manager = _make_call_manager(success=True, call_id="call-abc")

        update = _make_update_with_message("+19998887777")
        # reply_text returns a mock message with edit_text
        status_msg = MagicMock()
        status_msg.edit_text = AsyncMock()
        update.message.reply_text = AsyncMock(return_value=status_msg)

        context = _make_context(call_manager=call_manager)

        result = await _call_flow_receive_number(update, context)

        assert result == ConversationHandler.END
        call_manager.initiate_call.assert_awaited_once()
        # Verify call_id stored in user_data
        assert context.user_data["current_call_id"] == "call-abc"
        # Verify status message was edited to show connecting
        status_msg.edit_text.assert_awaited()

    @pytest.mark.asyncio
    async def test_invalid_number_reprompts(self):
        """Invalid phone number should return WAITING_NUMBER (re-prompt)."""
        update = _make_update_with_message("not-a-phone")
        context = _make_context()

        result = await _call_flow_receive_number(update, context)

        assert result == WAITING_NUMBER
        update.message.reply_text.assert_awaited_once()
        call_text = update.message.reply_text.call_args.args[0]
        assert "Invalid" in call_text

    @pytest.mark.asyncio
    @patch("bot.menus.flows.call_flow.get_session")
    async def test_agent_not_found(self, mock_get_session):
        """Agent not in DB should return END with error."""
        session = _mock_session_with_agent(None)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("+1234567890")
        context = _make_context()

        result = await _call_flow_receive_number(update, context)

        assert result == ConversationHandler.END
        call_text = update.message.reply_text.call_args.args[0]
        assert "not found" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.call_flow.get_session")
    async def test_unauthorized_agent(self, mock_get_session):
        """Unauthorized agent should return END with error."""
        agent = _make_mock_agent(is_authorized=False)
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("+1234567890")
        context = _make_context()

        result = await _call_flow_receive_number(update, context)

        assert result == ConversationHandler.END
        call_text = update.message.reply_text.call_args.args[0]
        assert "not authorized" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.call_flow.get_session")
    async def test_agent_no_phone(self, mock_get_session):
        """Agent without phone number should return END with error."""
        agent = _make_mock_agent(phone_number=None)
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("+1234567890")
        context = _make_context()

        result = await _call_flow_receive_number(update, context)

        assert result == ConversationHandler.END
        call_text = update.message.reply_text.call_args.args[0]
        assert "phone number" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.call_flow.get_session")
    async def test_agent_no_route(self, mock_get_session):
        """Agent without route should return END with error."""
        agent = _make_mock_agent(route=None)
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("+1234567890")
        context = _make_context()

        result = await _call_flow_receive_number(update, context)

        assert result == ConversationHandler.END
        call_text = update.message.reply_text.call_args.args[0]
        assert "route" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.call_flow.get_session")
    async def test_no_call_manager(self, mock_get_session):
        """Missing call_manager in bot_data should return END with error."""
        agent = _make_mock_agent()
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("+1234567890")
        # No call_manager in bot_data
        context = _make_context()

        result = await _call_flow_receive_number(update, context)

        assert result == ConversationHandler.END
        call_text = update.message.reply_text.call_args.args[0]
        assert "not available" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.call_flow.get_session")
    async def test_call_initiation_failure(self, mock_get_session):
        """Call manager returning success=False should show error and return END."""
        agent = _make_mock_agent()
        session = _mock_session_with_agent(agent)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        call_manager = _make_call_manager(success=False, message="Trunk unavailable")

        update = _make_update_with_message("+1234567890")
        status_msg = MagicMock()
        status_msg.edit_text = AsyncMock()
        update.message.reply_text = AsyncMock(return_value=status_msg)

        context = _make_context(call_manager=call_manager)

        result = await _call_flow_receive_number(update, context)

        assert result == ConversationHandler.END
        # Status message should be edited to show failure
        status_msg.edit_text.assert_awaited()
        call_text = status_msg.edit_text.call_args.args[0]
        assert "Failed" in call_text
        assert "Trunk unavailable" in call_text


# ---------------------------------------------------------------------------
# 3. Cancel
# ---------------------------------------------------------------------------


class TestCallFlowCancel:
    @pytest.mark.asyncio
    async def test_cancel_returns_end(self):
        """Cancel should return ConversationHandler.END."""
        update = _make_update_with_callback("menu:make_call")
        context = _make_context()

        result = await _call_flow_cancel(update, context)

        assert result == ConversationHandler.END
        update.callback_query.answer.assert_awaited_once()
        update.callback_query.edit_message_text.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "cancelled" in call_text.lower()


# ---------------------------------------------------------------------------
# 4. Timeout
# ---------------------------------------------------------------------------


class TestCallFlowTimeout:
    @pytest.mark.asyncio
    async def test_timeout_clears_state(self):
        """Timeout should clear flow_state and send timeout message."""
        update = MagicMock()
        update.effective_user = MagicMock()
        update.effective_user.id = USER_ID

        context = _make_context()
        context.user_data["flow_state"] = {"some": "data"}

        result = await _call_flow_timeout(update, context)

        assert result == ConversationHandler.END
        assert "flow_state" not in context.user_data
        context.bot.send_message.assert_awaited_once()
        call_kwargs = context.bot.send_message.call_args.kwargs
        assert call_kwargs["chat_id"] == USER_ID
        assert "timed out" in call_kwargs["text"].lower()


# ---------------------------------------------------------------------------
# 5. Handler factory
# ---------------------------------------------------------------------------


class TestBuildCallFlowHandler:
    def test_handler_structure(self):
        """build_call_flow_handler should return a valid ConversationHandler."""
        handler = build_call_flow_handler()

        assert isinstance(handler, ConversationHandler)
        assert handler.conversation_timeout == 300
        assert handler.allow_reentry is True
        # Entry point should match call:direct
        assert len(handler.entry_points) == 1
        # States should include WAITING_NUMBER
        assert WAITING_NUMBER in handler.states
