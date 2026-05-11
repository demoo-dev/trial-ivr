"""Unit tests for bot.handlers.commands — Telegram command handlers.

Tests cover:
- Async DB session usage in all existing handlers (start, call, setphone, route)
- /livecalls command (Super_Admin only, displays active calls)
- /callhistory command (Super_Admin only, queries CDRs by date range)
- /recordings command (Super_Admin only, lists recordings filtered by agent/date)
- /purgerecordings + /confirmpurge commands (Super_Admin only, bulk delete)
- /routeconfig command (Super_Admin only, configure failover chains)
- /status command (enhanced with trunk health)
- /myrecordings command (agent self-service)
- /mycalls command (agent self-service)
- Super_Admin access control on restricted commands

Requirements: 1.4, 8.3, 14.2, 14.3, 15.4, 15.7, 15.8, 16.1, 16.7
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.handlers.commands import (
    _format_duration,
    _is_super_admin,
    callhistory_command,
    confirmpurge_command,
    livecalls_command,
    mycalls_command,
    myrecordings_command,
    purgerecordings_command,
    recordings_command,
    route_command,
    routeconfig_command,
    setphone_command,
    start_command,
    status_command,
)
from bot.tracking.call_tracker import ActiveCallRecord


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SUPER_ADMIN_ID = 999


def _make_update(user_id: int = 100, username: str = "testuser") -> MagicMock:
    """Build a mock Telegram Update."""
    update = MagicMock()
    update.effective_user = MagicMock()
    update.effective_user.id = user_id
    update.effective_user.username = username
    update.message = AsyncMock()
    update.message.reply_text = AsyncMock()
    return update


def _make_context(
    args: list | None = None,
    super_admin_id: int = SUPER_ADMIN_ID,
    bot_data: dict | None = None,
) -> MagicMock:
    """Build a mock PTB context."""
    context = MagicMock()
    context.args = args or []
    context.bot_data = bot_data or {"SUPER_ADMIN_ID": str(super_admin_id)}
    context.user_data = {}
    return context


def _make_active_call(
    call_id: str = "call-1",
    agent_telegram_id: int = 100,
    target_phone: str = "+15559000001",
    trunk: str = "main-trunk",
    status: str = "connected",
) -> ActiveCallRecord:
    return ActiveCallRecord(
        call_id=call_id,
        agent_telegram_id=agent_telegram_id,
        agent_phone="+15551000001",
        target_phone=target_phone,
        trunk=trunk,
        caller_id_used="+15551000001",
        status=status,
        start_time=datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc),
        bridge_id="bridge-1",
    )


# ---------------------------------------------------------------------------
# _format_duration
# ---------------------------------------------------------------------------

class TestFormatDuration:
    def test_seconds_only(self):
        assert _format_duration(45) == "0m 45s"

    def test_minutes_and_seconds(self):
        assert _format_duration(125) == "2m 5s"

    def test_hours(self):
        assert _format_duration(3661) == "1h 1m 1s"

    def test_zero(self):
        assert _format_duration(0) == "0m 0s"


# ---------------------------------------------------------------------------
# _is_super_admin
# ---------------------------------------------------------------------------

class TestIsSuperAdmin:
    def test_matching_id(self):
        ctx = _make_context(super_admin_id=42)
        assert _is_super_admin(42, ctx) is True

    def test_non_matching_id(self):
        ctx = _make_context(super_admin_id=42)
        assert _is_super_admin(99, ctx) is False

    def test_missing_key(self):
        ctx = _make_context()
        ctx.bot_data = {}
        assert _is_super_admin(42, ctx) is False


# ---------------------------------------------------------------------------
# /start — async DB session usage (Requirement 1.4)
# ---------------------------------------------------------------------------

class TestStartCommand:
    @pytest.mark.asyncio
    async def test_start_creates_new_agent(self):
        """start_command should create a new Agent if none exists."""
        update = _make_update(user_id=100, username="newuser")
        context = _make_context()

        mock_agent = MagicMock()
        mock_agent.is_authorized = False
        mock_agent.phone_number = None
        mock_agent.route = None

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None  # no existing agent
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.refresh = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            # After session.add, the agent object is created; we need to
            # make the reply_text work with the agent that was added.
            # Since the agent is created inside the function, we just
            # verify the function completes without error.
            await start_command(update, context)

        update.message.reply_text.assert_awaited_once()
        call_text = update.message.reply_text.call_args[0][0]
        assert "Welcome to Trial Call Center" in call_text

    @pytest.mark.asyncio
    async def test_start_existing_agent(self):
        """start_command should greet an existing agent."""
        update = _make_update(user_id=100)
        context = _make_context()

        mock_agent = MagicMock()
        mock_agent.is_authorized = True
        mock_agent.phone_number = "+15551234567"
        mock_agent.route = "M"

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await start_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "Authorized" in call_text


# ---------------------------------------------------------------------------
# /setphone — async DB (Requirement 1.4)
# ---------------------------------------------------------------------------

class TestSetphoneCommand:
    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        update = _make_update()
        context = _make_context(args=[])
        await setphone_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Set Phone Number" in call_text

    @pytest.mark.asyncio
    async def test_invalid_phone(self):
        update = _make_update()
        context = _make_context(args=["notaphone"])

        with patch("bot.handlers.commands.validate_phone_number", return_value=False):
            await setphone_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "Invalid" in call_text

    @pytest.mark.asyncio
    async def test_valid_phone_updates_agent(self):
        update = _make_update(user_id=100)
        context = _make_context(args=["+15551234567"])

        mock_agent = MagicMock()
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.validate_phone_number", return_value=True), \
             patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await setphone_command(update, context)

        assert mock_agent.phone_number == "+15551234567"
        mock_session.commit.assert_awaited_once()
        call_text = update.message.reply_text.call_args[0][0]
        assert "updated successfully" in call_text


# ---------------------------------------------------------------------------
# /route — async DB (Requirement 1.4)
# ---------------------------------------------------------------------------

class TestRouteCommand:
    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        update = _make_update()
        context = _make_context(args=[])
        await route_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Set Route" in call_text

    @pytest.mark.asyncio
    async def test_invalid_route(self):
        update = _make_update()
        context = _make_context(args=["X"])
        await route_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Invalid route" in call_text

    @pytest.mark.asyncio
    async def test_valid_route_updates_agent(self):
        update = _make_update(user_id=100)
        context = _make_context(args=["M"])

        mock_agent = MagicMock()
        mock_agent.is_authorized = True
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_agent
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await route_command(update, context)

        assert mock_agent.route == "M"
        call_text = update.message.reply_text.call_args[0][0]
        assert "Route updated" in call_text


# ---------------------------------------------------------------------------
# /livecalls — Super_Admin only (Requirement 8.3)
# ---------------------------------------------------------------------------

class TestLivecallsCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context(super_admin_id=SUPER_ADMIN_ID)
        await livecalls_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_active_calls(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context()

        mock_tracker = AsyncMock()
        mock_tracker.get_active_calls = AsyncMock(return_value=[])
        context.bot_data["call_tracker"] = mock_tracker

        await livecalls_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "No active calls" in call_text

    @pytest.mark.asyncio
    async def test_displays_active_calls(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context()

        calls = [
            _make_active_call(call_id="call-abc123", status="connected"),
            _make_active_call(call_id="call-def456", status="ringing"),
        ]
        mock_tracker = AsyncMock()
        mock_tracker.get_active_calls = AsyncMock(return_value=calls)
        context.bot_data["call_tracker"] = mock_tracker

        await livecalls_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Active Calls" in call_text
        assert "connected" in call_text
        assert "ringing" in call_text

    @pytest.mark.asyncio
    async def test_no_tracker_available(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context()
        # No call_tracker in bot_data
        await livecalls_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "not available" in call_text.lower()


# ---------------------------------------------------------------------------
# /callhistory — Super_Admin only (Requirement 14.2)
# ---------------------------------------------------------------------------

class TestCallhistoryCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context()
        await callhistory_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_invalid_days_arg(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["abc"])
        await callhistory_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Invalid" in call_text

    @pytest.mark.asyncio
    async def test_no_records_found(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["7"])

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = []
        mock_result.scalars.return_value = mock_scalars
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await callhistory_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "No call records" in call_text

    @pytest.mark.asyncio
    async def test_displays_cdrs(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["7"])

        mock_cdr = MagicMock()
        mock_cdr.call_id = "call-abc12345"
        mock_cdr.call_start = datetime(2025, 1, 15, 10, 30, tzinfo=timezone.utc)
        mock_cdr.duration_seconds = 120
        mock_cdr.disposition = "answered"
        mock_cdr.agent_telegram_id = 100

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [mock_cdr]
        mock_result.scalars.return_value = mock_scalars
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await callhistory_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "Call History" in call_text
        assert "answered" in call_text


# ---------------------------------------------------------------------------
# /recordings — Super_Admin only (Requirement 15.4)
# ---------------------------------------------------------------------------

class TestRecordingsCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context()
        await recordings_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_recordings_found(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context()

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = []
        mock_result.scalars.return_value = mock_scalars
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await recordings_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "No recordings" in call_text

    @pytest.mark.asyncio
    async def test_displays_recordings(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["100", "30"])

        mock_rec = MagicMock()
        mock_rec.recording_id = "rec-abc12345"
        mock_rec.created_at = datetime(2025, 1, 15, 10, 30, tzinfo=timezone.utc)
        mock_rec.duration_seconds = 60
        mock_rec.file_size_bytes = 102400
        mock_rec.agent_telegram_id = 100

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [mock_rec]
        mock_result.scalars.return_value = mock_scalars
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await recordings_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "Recordings" in call_text
        assert "100 KB" in call_text

    @pytest.mark.asyncio
    async def test_invalid_agent_id(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["notanumber"])
        await recordings_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Invalid agent ID" in call_text


# ---------------------------------------------------------------------------
# /purgerecordings + /confirmpurge — Super_Admin only (Requirement 15.7)
# ---------------------------------------------------------------------------

class TestPurgerecordingsCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context()
        await purgerecordings_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=[])
        await purgerecordings_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Purge Recordings" in call_text

    @pytest.mark.asyncio
    async def test_invalid_days(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["-5"])
        await purgerecordings_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "positive number" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_recordings_to_purge(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["30"])

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar.return_value = 0
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await purgerecordings_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "No recordings" in call_text

    @pytest.mark.asyncio
    async def test_confirmation_prompt(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["30"])

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar.return_value = 5
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await purgerecordings_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "Confirm Purge" in call_text
        assert "5" in call_text
        assert context.user_data["pending_purge_days"] == 30
        assert context.user_data["pending_purge_count"] == 5


class TestConfirmpurgeCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context()
        await confirmpurge_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_pending_purge(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context()
        await confirmpurge_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "No pending purge" in call_text

    @pytest.mark.asyncio
    async def test_executes_purge(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context()
        context.user_data["pending_purge_days"] = 30
        context.user_data["pending_purge_count"] = 5

        mock_rm = AsyncMock()
        mock_rm.purge_older_than = AsyncMock(return_value=5)
        context.bot_data["recording_manager"] = mock_rm

        await confirmpurge_command(update, context)

        mock_rm.purge_older_than.assert_awaited_once_with(30)
        # The last reply_text call should be the completion message
        last_call_text = update.message.reply_text.call_args_list[-1][0][0]
        assert "5" in last_call_text
        assert "deleted" in last_call_text.lower()

    @pytest.mark.asyncio
    async def test_no_recording_manager(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context()
        context.user_data["pending_purge_days"] = 30
        context.user_data["pending_purge_count"] = 5
        # No recording_manager in bot_data

        await confirmpurge_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "not available" in call_text.lower()


# ---------------------------------------------------------------------------
# /routeconfig — Super_Admin only (Requirement 16.1)
# ---------------------------------------------------------------------------

class TestRouteconfigCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context()
        await routeconfig_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=[])
        await routeconfig_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Route Failover Configuration" in call_text

    @pytest.mark.asyncio
    async def test_configures_failover_chain(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["main-trunk", "red-trunk,black-trunk"])

        mock_failover = MagicMock()
        mock_failover.configure_failover = MagicMock()
        context.bot_data["failover_manager"] = mock_failover

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None  # no existing config
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await routeconfig_command(update, context)

        mock_failover.configure_failover.assert_called_once_with(
            "main-trunk", ["red-trunk", "black-trunk"]
        )
        mock_session.add.assert_called_once()
        mock_session.commit.assert_awaited_once()

        call_text = update.message.reply_text.call_args[0][0]
        assert "Failover chain configured" in call_text
        assert "main-trunk" in call_text

    @pytest.mark.asyncio
    async def test_updates_existing_config(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["main-trunk", "gold-trunk"])

        mock_failover = MagicMock()
        context.bot_data["failover_manager"] = mock_failover

        existing_config = MagicMock()
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = existing_config
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await routeconfig_command(update, context)

        # Should update existing config, not add new
        mock_session.add.assert_not_called()
        assert existing_config.backup_trunks_json is not None


# ---------------------------------------------------------------------------
# /status — enhanced with trunk health (Requirement 16.7)
# ---------------------------------------------------------------------------

class TestStatusCommand:
    @pytest.mark.asyncio
    async def test_basic_status_for_agent(self):
        update = _make_update(user_id=100)
        context = _make_context()

        mock_agent = MagicMock()
        mock_agent.username = "testuser"
        mock_agent.is_authorized = True
        mock_agent.route = "M"

        with patch("bot.handlers.commands._get_agent", return_value=mock_agent):
            await status_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "System Status" in call_text
        assert "testuser" in call_text

    @pytest.mark.asyncio
    async def test_super_admin_sees_trunk_health(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context()

        mock_agent = MagicMock()
        mock_agent.username = "admin"
        mock_agent.is_authorized = True
        mock_agent.route = "M"

        mock_trunk_status = MagicMock()
        mock_trunk_status.is_available = True
        mock_trunk_status.last_check = datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

        mock_failover = MagicMock()
        mock_failover.get_all_status.return_value = {
            "main-trunk": mock_trunk_status,
        }
        context.bot_data["failover_manager"] = mock_failover

        mock_tracker = AsyncMock()
        mock_tracker.get_active_calls = AsyncMock(return_value=[])
        context.bot_data["call_tracker"] = mock_tracker

        with patch("bot.handlers.commands._get_agent", return_value=mock_agent):
            await status_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "Trunk Health" in call_text
        assert "main-trunk" in call_text
        assert "🟢" in call_text

    @pytest.mark.asyncio
    async def test_non_admin_does_not_see_trunk_health(self):
        update = _make_update(user_id=100)
        context = _make_context()

        mock_agent = MagicMock()
        mock_agent.username = "agent"
        mock_agent.is_authorized = True
        mock_agent.route = "R"

        mock_failover = MagicMock()
        context.bot_data["failover_manager"] = mock_failover

        with patch("bot.handlers.commands._get_agent", return_value=mock_agent):
            await status_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "Trunk Health" not in call_text


# ---------------------------------------------------------------------------
# /myrecordings — Agent self-service (Requirement 15.8)
# ---------------------------------------------------------------------------

class TestMyrecordingsCommand:
    @pytest.mark.asyncio
    async def test_no_recordings(self):
        update = _make_update(user_id=100)
        context = _make_context()

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = []
        mock_result.scalars.return_value = mock_scalars
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await myrecordings_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "no recordings" in call_text.lower()

    @pytest.mark.asyncio
    async def test_displays_own_recordings(self):
        update = _make_update(user_id=100)
        context = _make_context()

        mock_rec = MagicMock()
        mock_rec.recording_id = "rec-abc12345"
        mock_rec.created_at = datetime(2025, 1, 15, 10, 30, tzinfo=timezone.utc)
        mock_rec.duration_seconds = 45

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [mock_rec]
        mock_result.scalars.return_value = mock_scalars
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await myrecordings_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "Your Recordings" in call_text


# ---------------------------------------------------------------------------
# /mycalls — Agent self-service (Requirement 14.3)
# ---------------------------------------------------------------------------

class TestMycallsCommand:
    @pytest.mark.asyncio
    async def test_no_calls(self):
        update = _make_update(user_id=100)
        context = _make_context()

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = []
        mock_result.scalars.return_value = mock_scalars
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await mycalls_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "No call records" in call_text

    @pytest.mark.asyncio
    async def test_displays_own_cdrs(self):
        update = _make_update(user_id=100)
        context = _make_context(args=["14"])

        mock_cdr = MagicMock()
        mock_cdr.call_id = "call-xyz12345"
        mock_cdr.call_start = datetime(2025, 1, 15, 10, 30, tzinfo=timezone.utc)
        mock_cdr.duration_seconds = 300
        mock_cdr.disposition = "answered"

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = [mock_cdr]
        mock_result.scalars.return_value = mock_scalars
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await mycalls_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "Your Call History" in call_text
        assert "14 day" in call_text
        assert "answered" in call_text

    @pytest.mark.asyncio
    async def test_invalid_days_arg(self):
        update = _make_update(user_id=100)
        context = _make_context(args=["abc"])
        await mycalls_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Invalid" in call_text


# ---------------------------------------------------------------------------
# /newcampaign — Super_Admin only (Requirements: 6.9, 7.3)
# ---------------------------------------------------------------------------

from bot.handlers.commands import (
    campaignstatus_command,
    csv_upload_handler,
    newcampaign_command,
    pausecampaign_command,
    startcampaign_command,
    stopcampaign_command,
)


class TestNewcampaignCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context()
        await newcampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=[])
        await newcampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "New Campaign" in call_text

    @pytest.mark.asyncio
    async def test_insufficient_args_shows_usage(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["MyCampaign", "main-trunk"])
        await newcampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "New Campaign" in call_text

    @pytest.mark.asyncio
    async def test_creates_campaign(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(
            args=["SalesCampaign", "main-trunk", "+15551234567", "sound:prompt"]
        )

        mock_campaign = MagicMock()
        mock_campaign.id = 42

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.refresh = AsyncMock(side_effect=lambda c: setattr(c, "id", 42))
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await newcampaign_command(update, context)

        mock_session.add.assert_called_once()
        mock_session.commit.assert_awaited_once()
        call_text = update.message.reply_text.call_args[0][0]
        assert "Campaign Created" in call_text
        assert "SalesCampaign" in call_text
        assert "main-trunk" in call_text

    @pytest.mark.asyncio
    async def test_db_error_handled(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(
            args=["TestCampaign", "trunk", "+15551234567", "sound:prompt"]
        )

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock(side_effect=SQLAlchemyError("DB error"))
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await newcampaign_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "Error creating campaign" in call_text


# ---------------------------------------------------------------------------
# CSV upload handler — Super_Admin only (Requirements: 7.1, 7.2, 7.5)
# ---------------------------------------------------------------------------

from sqlalchemy.exc import SQLAlchemyError


class TestCsvUploadHandler:
    @pytest.mark.asyncio
    async def test_non_admin_ignored(self):
        update = _make_update(user_id=100)
        update.message.document = MagicMock()
        context = _make_context()
        await csv_upload_handler(update, context)
        update.message.reply_text.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_campaign_id_shows_error(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        update.message.document = MagicMock()
        update.message.caption = ""
        context = _make_context()
        await csv_upload_handler(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Campaign ID required" in call_text

    @pytest.mark.asyncio
    async def test_campaign_id_from_caption(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        update.message.document = MagicMock()
        update.message.caption = "campaign_id:5"
        context = _make_context()

        # Campaign lookup returns None
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await csv_upload_handler(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "not found" in call_text.lower()

    @pytest.mark.asyncio
    async def test_successful_csv_import(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)

        mock_doc = MagicMock()
        mock_file = AsyncMock()
        mock_file.download_as_bytearray = AsyncMock(
            return_value=bytearray(b"phone_number,name\n+15551234567,John\n")
        )
        mock_doc.get_file = AsyncMock(return_value=mock_file)
        update.message.document = mock_doc
        update.message.caption = "campaign_id:3"

        mock_campaign = MagicMock()
        mock_campaign.name = "TestCampaign"

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_campaign
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        mock_summary = MagicMock()
        mock_summary.imported = 1
        mock_summary.rejected = 0
        mock_summary.duplicates = 0

        mock_lead_manager = AsyncMock()
        mock_lead_manager.import_csv = AsyncMock(return_value=mock_summary)

        context = _make_context()
        context.bot_data["lead_manager"] = mock_lead_manager

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await csv_upload_handler(update, context)

        mock_lead_manager.import_csv.assert_awaited_once_with(3, "phone_number,name\n+15551234567,John\n")
        call_text = update.message.reply_text.call_args[0][0]
        assert "CSV Import Complete" in call_text
        assert "Imported" in call_text

    @pytest.mark.asyncio
    async def test_no_lead_manager_available(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)

        mock_doc = MagicMock()
        mock_file = AsyncMock()
        mock_file.download_as_bytearray = AsyncMock(
            return_value=bytearray(b"phone_number\n+15551234567\n")
        )
        mock_doc.get_file = AsyncMock(return_value=mock_file)
        update.message.document = mock_doc
        update.message.caption = "campaign_id:1"

        mock_campaign = MagicMock()
        mock_campaign.name = "TestCampaign"

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_campaign
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        context = _make_context()
        # No lead_manager in bot_data

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await csv_upload_handler(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "not available" in call_text.lower()


# ---------------------------------------------------------------------------
# /campaignstatus — Super_Admin only (Requirement: 7.4)
# ---------------------------------------------------------------------------

class TestCampaignstatusCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context()
        await campaignstatus_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=[])
        await campaignstatus_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Campaign Status" in call_text

    @pytest.mark.asyncio
    async def test_invalid_campaign_id(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["abc"])
        await campaignstatus_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Invalid campaign ID" in call_text

    @pytest.mark.asyncio
    async def test_campaign_not_found(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["99"])

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await campaignstatus_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "not found" in call_text.lower()

    @pytest.mark.asyncio
    async def test_displays_campaign_status(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["1"])

        mock_campaign = MagicMock()
        mock_campaign.id = 1
        mock_campaign.name = "SalesCampaign"
        mock_campaign.status = "running"
        mock_campaign.trunk = "main-trunk"

        # First call returns campaign, second call returns lead counts
        call_count = 0

        async def mock_execute(stmt):
            nonlocal call_count
            call_count += 1
            result = MagicMock()
            if call_count == 1:
                result.scalar_one_or_none.return_value = mock_campaign
            else:
                result.all.return_value = [("pending", 10), ("answered", 3)]
            return result

        mock_session = AsyncMock()
        mock_session.execute = AsyncMock(side_effect=mock_execute)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await campaignstatus_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "SalesCampaign" in call_text
        assert "running" in call_text
        assert "pending" in call_text
        assert "answered" in call_text


# ---------------------------------------------------------------------------
# /startcampaign — Super_Admin only (Requirement: 6.9)
# ---------------------------------------------------------------------------

class TestStartcampaignCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context()
        await startcampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=[])
        await startcampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Start Campaign" in call_text

    @pytest.mark.asyncio
    async def test_invalid_campaign_id(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["abc"])
        await startcampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Invalid campaign ID" in call_text

    @pytest.mark.asyncio
    async def test_campaign_not_found(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["99"])

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await startcampaign_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "not found" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_dialer_available(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["1"])

        mock_campaign = MagicMock()
        mock_campaign.trunk = "main-trunk"
        mock_campaign.caller_id = "+15551234567"

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_campaign
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await startcampaign_command(update, context)

        call_text = update.message.reply_text.call_args[0][0]
        assert "not available" in call_text.lower()

    @pytest.mark.asyncio
    async def test_starts_campaign_successfully(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["1"])

        mock_campaign = MagicMock()
        mock_campaign.name = "SalesCampaign"
        mock_campaign.trunk = "main-trunk"
        mock_campaign.caller_id = "+15551234567"

        mock_db_campaign = MagicMock()

        call_count = 0

        async def mock_execute(stmt):
            nonlocal call_count
            call_count += 1
            result = MagicMock()
            if call_count == 1:
                result.scalar_one_or_none.return_value = mock_campaign
            else:
                result.scalar_one_or_none.return_value = mock_db_campaign
            return result

        mock_session = AsyncMock()
        mock_session.execute = AsyncMock(side_effect=mock_execute)
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        mock_dialer = AsyncMock()
        mock_dialer.start_campaign = AsyncMock()
        context.bot_data["press1_dialer"] = mock_dialer

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await startcampaign_command(update, context)

        mock_dialer.start_campaign.assert_awaited_once_with(1, "main-trunk", "+15551234567")
        call_text = update.message.reply_text.call_args[0][0]
        assert "Campaign Started" in call_text
        assert "SalesCampaign" in call_text


# ---------------------------------------------------------------------------
# /pausecampaign — Super_Admin only (Requirement: 6.9)
# ---------------------------------------------------------------------------

class TestPausecampaignCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context()
        await pausecampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=[])
        await pausecampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Pause Campaign" in call_text

    @pytest.mark.asyncio
    async def test_no_dialer_available(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["1"])
        # No press1_dialer in bot_data
        await pausecampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "not available" in call_text.lower()

    @pytest.mark.asyncio
    async def test_pauses_campaign_successfully(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["1"])

        mock_dialer = AsyncMock()
        mock_dialer.pause_campaign = AsyncMock()
        context.bot_data["press1_dialer"] = mock_dialer

        mock_campaign = MagicMock()
        mock_campaign.name = "SalesCampaign"

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_campaign
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await pausecampaign_command(update, context)

        mock_dialer.pause_campaign.assert_awaited_once_with(1)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Campaign Paused" in call_text
        assert mock_campaign.status == "paused"


# ---------------------------------------------------------------------------
# /stopcampaign — Super_Admin only (Requirement: 6.9)
# ---------------------------------------------------------------------------

class TestStopcampaignCommand:
    @pytest.mark.asyncio
    async def test_non_admin_rejected(self):
        update = _make_update(user_id=100)
        context = _make_context()
        await stopcampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    async def test_no_args_shows_usage(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=[])
        await stopcampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Stop Campaign" in call_text

    @pytest.mark.asyncio
    async def test_no_dialer_available(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["1"])
        # No press1_dialer in bot_data
        await stopcampaign_command(update, context)
        call_text = update.message.reply_text.call_args[0][0]
        assert "not available" in call_text.lower()

    @pytest.mark.asyncio
    async def test_stops_campaign_successfully(self):
        update = _make_update(user_id=SUPER_ADMIN_ID)
        context = _make_context(args=["1"])

        mock_dialer = AsyncMock()
        mock_dialer.stop_campaign = AsyncMock()
        context.bot_data["press1_dialer"] = mock_dialer

        mock_campaign = MagicMock()
        mock_campaign.name = "SalesCampaign"

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_campaign
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.handlers.commands.get_session", return_value=mock_ctx):
            await stopcampaign_command(update, context)

        mock_dialer.stop_campaign.assert_awaited_once_with(1)
        call_text = update.message.reply_text.call_args[0][0]
        assert "Campaign Stopped" in call_text
        assert mock_campaign.status == "stopped"
