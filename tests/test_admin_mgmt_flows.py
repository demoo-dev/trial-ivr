"""Unit tests for admin management flows — Agent, Recording, and Call History.

Tests cover:
- View Agent Profile with valid telegram_id
- Edit Agent field selection and value update
- Reset Agent confirmation flow
- Delete Agent confirmation flow
- Export Calls CSV generation
- Recording access restriction for non-admin
- Purge Recordings confirmation flow
- Call History date range selection

Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 10.2, 10.5, 10.7, 14.1
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.ext import ConversationHandler

from bot.menus.flows.agent_mgmt_flows import (
    _EA_WAITING_VALUE,
    _view_agent_receive_id,
    _edit_agent_select_field,
    _edit_agent_receive_value,
    _reset_agent_confirm,
    _delete_agent_confirm,
    _export_calls_receive_id,
)
from bot.menus.flows.recording_flows import (
    _list_recordings_entry,
    _purge_recordings_confirm,
)
from bot.menus.flows.call_history_flow import (
    _call_history_select_range,
)


# ---------------------------------------------------------------------------
# Helpers (same patterns as test_campaign_flows.py)
# ---------------------------------------------------------------------------

ADMIN_ID = 999
NON_ADMIN_ID = 100


def _make_update_with_callback(data: str, user_id: int = ADMIN_ID) -> MagicMock:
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


def _make_update_with_message(text: str, user_id: int = ADMIN_ID) -> MagicMock:
    """Build a mock Update whose .message.text is *text*."""
    update = MagicMock()
    update.effective_user = MagicMock()
    update.effective_user.id = user_id
    update.message = MagicMock()
    update.message.text = text
    update.message.reply_text = AsyncMock()
    update.message.reply_document = AsyncMock()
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


def _make_mock_agent(telegram_id: int = 12345, username: str = "testuser",
                     phone_number: str = "+15551234567", caller_id: str = "+15559876543",
                     caller_id_name: str = "Test Agent", route: str = "M",
                     is_authorized: bool = True):
    """Return a MagicMock that behaves like an Agent row."""
    agent = MagicMock()
    agent.id = 1
    agent.telegram_id = telegram_id
    agent.username = username
    agent.phone_number = phone_number
    agent.caller_id = caller_id
    agent.caller_id_name = caller_id_name
    agent.route = route
    agent.is_authorized = is_authorized
    agent.last_active_at = datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc)
    return agent


def _make_mock_cdr(call_id: str = "call-001", agent_telegram_id: int = 12345,
                   target_number: str = "+15550001111", trunk_used: str = "main-trunk",
                   caller_id_used: str = "+15559876543", duration_seconds: int = 120,
                   disposition: str = "answered"):
    """Return a MagicMock that behaves like a CallDetailRecord row."""
    cdr = MagicMock()
    cdr.call_id = call_id
    cdr.agent_telegram_id = agent_telegram_id
    cdr.target_number = target_number
    cdr.trunk_used = trunk_used
    cdr.caller_id_used = caller_id_used
    cdr.call_start = datetime(2024, 1, 15, 10, 0, tzinfo=timezone.utc)
    cdr.call_end = datetime(2024, 1, 15, 10, 2, tzinfo=timezone.utc)
    cdr.duration_seconds = duration_seconds
    cdr.disposition = disposition
    return cdr


def _mock_session_execute_sequence(results_sequence):
    """Return an async session mock that returns different results for sequential execute() calls.

    *results_sequence* is a list of values; each call to session.execute() pops the next one.
    Each value can be:
      - a single object  → scalar_one_or_none() returns it, scalar() returns it
      - a list           → scalars().all() returns it
      - an int           → scalar() returns it
    """
    call_index = {"i": 0}

    async def _execute_side_effect(*_args, **_kwargs):
        idx = call_index["i"]
        call_index["i"] += 1
        value = results_sequence[idx] if idx < len(results_sequence) else None

        mock_result = MagicMock()
        if isinstance(value, list):
            mock_result.scalars.return_value.all.return_value = value
            mock_result.scalar_one_or_none.return_value = value[0] if value else None
            mock_result.scalar.return_value = len(value)
        elif isinstance(value, int):
            mock_result.scalar.return_value = value
            mock_result.scalar_one_or_none.return_value = value
        else:
            mock_result.scalar_one_or_none.return_value = value
            mock_result.scalar.return_value = value
            mock_result.scalars.return_value.all.return_value = [value] if value else []
        return mock_result

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=_execute_side_effect)
    session.commit = AsyncMock()
    session.delete = AsyncMock()
    return session


# ---------------------------------------------------------------------------
# 1. View Agent Profile with valid telegram_id
# ---------------------------------------------------------------------------


class TestViewAgentProfile:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.agent_mgmt_flows.get_session")
    async def test_view_agent_displays_profile(self, mock_get_session):
        """Valid telegram_id should display agent profile and return END."""
        agent = _make_mock_agent(telegram_id=12345)
        # Sequence: agent lookup, total calls count, total duration, recording count
        session = _mock_session_execute_sequence([agent, 5, 600, 3])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("12345")
        context = _make_context()

        result = await _view_agent_receive_id(update, context)

        assert result == ConversationHandler.END
        call_text = update.message.reply_text.call_args.args[0]
        assert "Agent Profile" in call_text
        assert "12345" in call_text


# ---------------------------------------------------------------------------
# 2. Edit Agent field selection and value update
# ---------------------------------------------------------------------------


class TestEditAgentFlow:
    @pytest.mark.asyncio
    async def test_select_field_returns_waiting_value(self):
        """Selecting a field should store it and return _EA_WAITING_VALUE."""
        update = _make_update_with_callback("amflow:field:phone_number", user_id=ADMIN_ID)
        context = _make_context()
        context.user_data["amflow_edit"] = {"target_id": 12345}

        result = await _edit_agent_select_field(update, context)

        assert result == _EA_WAITING_VALUE
        assert context.user_data["amflow_edit"]["field"] == "phone_number"
        update.callback_query.answer.assert_awaited_once()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.agent_mgmt_flows.get_session")
    async def test_receive_value_saves_and_returns_end(self, mock_get_session):
        """Providing a new value should save it and return END."""
        agent = _make_mock_agent(telegram_id=12345)
        session = _mock_session_execute_sequence([agent])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("+15559999999")
        context = _make_context()
        context.user_data["amflow_edit"] = {"target_id": 12345, "field": "phone_number"}

        result = await _edit_agent_receive_value(update, context)

        assert result == ConversationHandler.END
        session.commit.assert_awaited_once()
        call_text = update.message.reply_text.call_args.args[0]
        assert "updated" in call_text.lower()


# ---------------------------------------------------------------------------
# 3. Reset Agent confirmation flow
# ---------------------------------------------------------------------------


class TestResetAgentConfirm:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.agent_mgmt_flows.get_session")
    async def test_reset_clears_fields_and_returns_end(self, mock_get_session):
        """Confirming reset should clear phone/caller_id/route and return END."""
        agent = _make_mock_agent(telegram_id=12345)
        session = _mock_session_execute_sequence([agent])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("amflow:reset_confirm", user_id=ADMIN_ID)
        context = _make_context()
        context.user_data["amflow_reset_target"] = 12345

        result = await _reset_agent_confirm(update, context)

        assert result == ConversationHandler.END
        # Verify fields were cleared
        assert agent.phone_number is None
        assert agent.caller_id is None
        assert agent.route is None
        session.commit.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "reset" in call_text.lower()


# ---------------------------------------------------------------------------
# 4. Delete Agent confirmation flow
# ---------------------------------------------------------------------------


class TestDeleteAgentConfirm:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.agent_mgmt_flows.get_session")
    async def test_delete_removes_agent_and_returns_end(self, mock_get_session):
        """Confirming delete should remove agent and associated data, return END."""
        agent = _make_mock_agent(telegram_id=12345)
        # Sequence: recording rows query, delete recordings, delete CDRs, agent lookup,
        # delete caller_id_history, delete agent
        recording_rows = []  # no recordings on disk
        mock_result_recordings = MagicMock()
        mock_result_recordings.all.return_value = recording_rows

        mock_result_agent = MagicMock()
        mock_result_agent.scalar_one_or_none.return_value = agent

        call_index = {"i": 0}

        async def _execute_side_effect(*_args, **_kwargs):
            idx = call_index["i"]
            call_index["i"] += 1
            if idx == 0:
                # select recordings (file paths)
                return mock_result_recordings
            elif idx == 1:
                # delete recordings
                return MagicMock()
            elif idx == 2:
                # delete CDRs
                return MagicMock()
            elif idx == 3:
                # select agent
                return mock_result_agent
            elif idx == 4:
                # delete caller_id_history
                return MagicMock()
            return MagicMock()

        session = AsyncMock()
        session.execute = AsyncMock(side_effect=_execute_side_effect)
        session.commit = AsyncMock()
        session.delete = AsyncMock()

        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("amflow:delete_confirm", user_id=ADMIN_ID)
        context = _make_context()
        context.user_data["amflow_delete"] = {"target_id": 12345, "username": "testuser"}

        result = await _delete_agent_confirm(update, context)

        assert result == ConversationHandler.END
        session.delete.assert_awaited_once_with(agent)
        session.commit.assert_awaited_once()
        # Verify the final message mentions deletion
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "deleted" in call_text.lower()


# ---------------------------------------------------------------------------
# 5. Export Calls CSV generation
# ---------------------------------------------------------------------------


class TestExportCallsCSV:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.agent_mgmt_flows.get_session")
    async def test_export_sends_csv_document_and_returns_end(self, mock_get_session):
        """Valid agent with CDRs should send CSV document and return END."""
        agent = _make_mock_agent(telegram_id=12345)
        cdrs = [
            _make_mock_cdr(call_id="call-001", agent_telegram_id=12345),
            _make_mock_cdr(call_id="call-002", agent_telegram_id=12345, disposition="no-answer"),
        ]
        # Sequence: agent lookup, CDRs query
        session = _mock_session_execute_sequence([agent, cdrs])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_message("12345")
        context = _make_context()

        result = await _export_calls_receive_id(update, context)

        assert result == ConversationHandler.END
        # Verify document was sent
        update.message.reply_document.assert_awaited_once()
        doc_kwargs = update.message.reply_document.call_args.kwargs
        assert doc_kwargs["filename"] == "calls_12345.csv"
        assert "12345" in doc_kwargs["caption"]


# ---------------------------------------------------------------------------
# 6. Recording access restriction for non-admin
# ---------------------------------------------------------------------------


class TestRecordingAccessRestriction:
    @pytest.mark.asyncio
    async def test_non_admin_gets_restriction_message(self):
        """Non-admin accessing list recordings should see restriction and return END."""
        update = _make_update_with_callback("recording:list", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _list_recordings_entry(update, context)

        assert result == ConversationHandler.END
        update.callback_query.answer.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()


# ---------------------------------------------------------------------------
# 7. Purge Recordings confirmation flow
# ---------------------------------------------------------------------------


class TestPurgeRecordingsConfirm:
    @pytest.mark.asyncio
    async def test_purge_calls_recording_manager_and_returns_end(self):
        """Confirming purge should call recording_manager.purge_older_than and return END."""
        update = _make_update_with_callback("recflow:purge_confirm", user_id=ADMIN_ID)
        context = _make_context()
        context.user_data["recflow_purge_days"] = 30
        context.user_data["recflow_purge_count"] = 5

        mock_recording_manager = AsyncMock()
        mock_recording_manager.purge_older_than = AsyncMock(return_value=5)
        context.bot_data["recording_manager"] = mock_recording_manager

        result = await _purge_recordings_confirm(update, context)

        assert result == ConversationHandler.END
        mock_recording_manager.purge_older_than.assert_awaited_once_with(30)
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Purge Complete" in call_text
        assert "5" in call_text


# ---------------------------------------------------------------------------
# 8. Call History date range selection
# ---------------------------------------------------------------------------


class TestCallHistoryDateRange:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.call_history_flow.get_session")
    async def test_select_range_7_days_returns_end(self, mock_get_session):
        """Selecting '7' days should query CDRs and return END."""
        cdrs = [
            _make_mock_cdr(call_id="call-abc1"),
            _make_mock_cdr(call_id="call-abc2"),
        ]
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = cdrs

        session = AsyncMock()
        session.execute = AsyncMock(return_value=mock_result)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("chflow:range:7", user_id=ADMIN_ID)
        context = _make_context()

        result = await _call_history_select_range(update, context)

        assert result == ConversationHandler.END
        session.execute.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "7 day" in call_text
