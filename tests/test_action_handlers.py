"""Unit tests for one-shot action handlers in bot.menus.router.

Tests cover:
1. Test status display for agent
2. Test my_calls display
3. Test live_calls with active calls
4. Test live_calls with empty state
5. Test trunk_health display

Requirements: 13.1, 13.2, 13.3, 15.4, 15.5
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.menus.router import (
    _action_live_calls,
    _action_my_calls,
    _action_status,
    _action_trunk_health,
)
from bot.routing.failover_manager import TrunkStatus
from bot.tracking.call_tracker import ActiveCallRecord


# ---------------------------------------------------------------------------
# Helpers (same patterns as test_admin_mgmt_flows.py)
# ---------------------------------------------------------------------------

ADMIN_ID = 999
AGENT_ID = 100


def _make_query(user_id: int = AGENT_ID) -> MagicMock:
    """Build a mock CallbackQuery for action handlers."""
    query = MagicMock()
    query.from_user = MagicMock()
    query.from_user.id = user_id
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    query.message = MagicMock()
    query.message.reply_text = AsyncMock()
    return query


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


def _make_mock_agent(
    telegram_id: int = AGENT_ID,
    username: str = "testagent",
    phone_number: str = "+15551234567",
    caller_id: str = "+15559876543",
    caller_id_name: str = "Test Agent",
    route: str = "M",
    is_authorized: bool = True,
):
    """Return a MagicMock that behaves like an Agent row."""
    agent = MagicMock()
    agent.telegram_id = telegram_id
    agent.username = username
    agent.phone_number = phone_number
    agent.caller_id = caller_id
    agent.caller_id_name = caller_id_name
    agent.route = route
    agent.is_authorized = is_authorized
    return agent


def _make_mock_cdr(
    call_id: str = "call-001",
    agent_telegram_id: int = AGENT_ID,
    target_number: str = "+15550001111",
    duration_seconds: int = 120,
    disposition: str = "answered",
):
    """Return a MagicMock that behaves like a CallDetailRecord row."""
    cdr = MagicMock()
    cdr.call_id = call_id
    cdr.agent_telegram_id = agent_telegram_id
    cdr.target_number = target_number
    cdr.call_start = datetime(2024, 1, 15, 10, 0, tzinfo=timezone.utc)
    cdr.call_end = datetime(2024, 1, 15, 10, 2, tzinfo=timezone.utc)
    cdr.duration_seconds = duration_seconds
    cdr.disposition = disposition
    return cdr


def _get_edit_text(query: MagicMock) -> str:
    """Extract the text passed to edit_message_text (always keyword arg via edit_or_send)."""
    return query.edit_message_text.call_args.kwargs["text"]


def _get_edit_markup(query: MagicMock):
    """Extract the reply_markup passed to edit_message_text."""
    return query.edit_message_text.call_args.kwargs["reply_markup"]


# ---------------------------------------------------------------------------
# 1. Test status display for agent
# ---------------------------------------------------------------------------


class TestActionStatus:
    @pytest.mark.asyncio
    @patch("bot.menus.router.get_session")
    async def test_status_displays_agent_info(self, mock_get_session):
        """action:status should display agent profile info."""
        agent = _make_mock_agent()

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = agent

        session = AsyncMock()
        session.execute = AsyncMock(return_value=mock_result)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        query = _make_query(user_id=AGENT_ID)
        context = _make_context()

        await _action_status(query, context)

        query.edit_message_text.assert_awaited_once()
        call_text = _get_edit_text(query)
        assert "System Status" in call_text
        assert "testagent" in call_text
        assert "+15551234567" in call_text


# ---------------------------------------------------------------------------
# 2. Test my_calls display
# ---------------------------------------------------------------------------


class TestActionMyCalls:
    @pytest.mark.asyncio
    @patch("bot.menus.router.get_session")
    async def test_my_calls_displays_cdr_list(self, mock_get_session):
        """action:my_calls should display the agent's CDR list."""
        cdrs = [
            _make_mock_cdr(call_id="call-001"),
            _make_mock_cdr(call_id="call-002", disposition="no-answer"),
        ]

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = cdrs

        session = AsyncMock()
        session.execute = AsyncMock(return_value=mock_result)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        query = _make_query(user_id=AGENT_ID)
        context = _make_context()

        await _action_my_calls(query, context)

        query.edit_message_text.assert_awaited_once()
        call_text = _get_edit_text(query)
        assert "Call History" in call_text
        # call_id is truncated to first 8 chars in display
        assert "call-001" in call_text

    @pytest.mark.asyncio
    @patch("bot.menus.router.get_session")
    async def test_my_calls_empty_shows_no_records(self, mock_get_session):
        """action:my_calls with no CDRs should show 'No call records' message."""
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []

        session = AsyncMock()
        session.execute = AsyncMock(return_value=mock_result)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        query = _make_query(user_id=AGENT_ID)
        context = _make_context()

        await _action_my_calls(query, context)

        query.edit_message_text.assert_awaited_once()
        call_text = _get_edit_text(query)
        assert "No call records" in call_text


# ---------------------------------------------------------------------------
# 3. Test live_calls with active calls
# ---------------------------------------------------------------------------


class TestActionLiveCallsActive:
    @pytest.mark.asyncio
    async def test_live_calls_displays_active_calls_with_refresh(self):
        """action:live_calls with active calls should display call list and Refresh button."""
        active_call = ActiveCallRecord(
            call_id="call-abc-123",
            agent_telegram_id=AGENT_ID,
            agent_phone="+15551234567",
            target_phone="+15559999999",
            trunk="main-trunk",
            caller_id_used="+15559876543",
            status="connected",
            start_time=datetime.now(timezone.utc) - timedelta(minutes=5),
            bridge_id="bridge-1",
        )

        call_tracker = AsyncMock()
        call_tracker.get_active_calls = AsyncMock(return_value=[active_call])

        query = _make_query(user_id=ADMIN_ID)
        context = _make_context(call_tracker=call_tracker)

        await _action_live_calls(query, context)

        query.edit_message_text.assert_awaited_once()
        call_text = _get_edit_text(query)
        assert "Active Calls" in call_text
        assert "call-abc" in call_text
        assert "+15559999999" in call_text

        # Verify Refresh button is present in the keyboard
        reply_markup = _get_edit_markup(query)
        assert reply_markup is not None
        all_buttons = [btn for row in reply_markup.inline_keyboard for btn in row]
        refresh_buttons = [b for b in all_buttons if "Refresh" in b.text]
        assert len(refresh_buttons) == 1


# ---------------------------------------------------------------------------
# 4. Test live_calls with empty state
# ---------------------------------------------------------------------------


class TestActionLiveCallsEmpty:
    @pytest.mark.asyncio
    async def test_live_calls_empty_shows_no_active_calls(self):
        """action:live_calls with no active calls should show 'No active calls' message."""
        call_tracker = AsyncMock()
        call_tracker.get_active_calls = AsyncMock(return_value=[])

        query = _make_query(user_id=ADMIN_ID)
        context = _make_context(call_tracker=call_tracker)

        await _action_live_calls(query, context)

        query.edit_message_text.assert_awaited_once()
        call_text = _get_edit_text(query)
        assert "No active calls" in call_text


# ---------------------------------------------------------------------------
# 5. Test trunk_health display
# ---------------------------------------------------------------------------


class TestActionTrunkHealth:
    @pytest.mark.asyncio
    async def test_trunk_health_displays_trunk_statuses(self):
        """action:trunk_health should display trunk health with status icons."""
        trunk_statuses = {
            "main-trunk": TrunkStatus(
                name="main-trunk",
                is_available=True,
                last_check=datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
            ),
            "red-trunk": TrunkStatus(
                name="red-trunk",
                is_available=False,
                last_check=datetime(2024, 1, 15, 11, 55, 0, tzinfo=timezone.utc),
                last_failure=datetime(2024, 1, 15, 11, 55, 0, tzinfo=timezone.utc),
            ),
        }

        failover_manager = MagicMock()
        failover_manager.get_all_status.return_value = trunk_statuses

        query = _make_query(user_id=ADMIN_ID)
        context = _make_context(failover_manager=failover_manager)

        await _action_trunk_health(query, context)

        query.edit_message_text.assert_awaited_once()
        call_text = _get_edit_text(query)
        assert "Trunk Health" in call_text
        assert "main-trunk" in call_text
        assert "red-trunk" in call_text
        # Green icon for available, red for unavailable
        assert "🟢" in call_text
        assert "🔴" in call_text

    @pytest.mark.asyncio
    async def test_trunk_health_no_trunks_configured(self):
        """action:trunk_health with no trunks should show 'No trunks configured'."""
        failover_manager = MagicMock()
        failover_manager.get_all_status.return_value = {}

        query = _make_query(user_id=ADMIN_ID)
        context = _make_context(failover_manager=failover_manager)

        await _action_trunk_health(query, context)

        query.edit_message_text.assert_awaited_once()
        call_text = _get_edit_text(query)
        assert "No trunks configured" in call_text
