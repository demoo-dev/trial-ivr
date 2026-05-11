"""Unit tests for bot.routing.trunk_health — TrunkHealthMonitor.

Tests cover:
- check_trunk returns True on AMI success, False on failure/exception
- _run_health_checks marks trunks down/up and sends notifications
- start_monitoring registers a repeating job on the PTB JobQueue
- Notification messages are sent to Super_Admin on failure and recovery

Requirements: 16.2, 16.3, 16.6
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from bot.routing.failover_manager import RouteFailoverManager, TrunkStatus
from bot.routing.trunk_health import TrunkHealthMonitor, DEFAULT_CHECK_INTERVAL


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SUPER_ADMIN_ID = 123456789


def _make_ami_response(response_value: str = "Success"):
    """Create a mock AMI response message list."""
    msg = MagicMock()
    msg.Response = response_value
    msg.get = MagicMock(return_value=response_value)
    return [msg]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def failover() -> RouteFailoverManager:
    return RouteFailoverManager()


@pytest.fixture
def ami() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
def monitor(ami: AsyncMock, failover: RouteFailoverManager) -> TrunkHealthMonitor:
    return TrunkHealthMonitor(
        ami_manager=ami,
        failover_manager=failover,
        super_admin_id=SUPER_ADMIN_ID,
        check_interval=30,
    )


@pytest.fixture
def bot() -> AsyncMock:
    """Mock Telegram Bot."""
    return AsyncMock()


# ---------------------------------------------------------------------------
# check_trunk
# ---------------------------------------------------------------------------


class TestCheckTrunk:
    @pytest.mark.asyncio
    async def test_returns_true_on_success(
        self, monitor: TrunkHealthMonitor, ami: AsyncMock
    ):
        """check_trunk should return True when AMI responds with 'Success'."""
        ami.send_action.return_value = _make_ami_response("Success")

        result = await monitor.check_trunk("main-trunk")

        assert result is True
        ami.send_action.assert_awaited_once_with(
            {"Action": "PJSIPQualify", "Endpoint": "main-trunk"}
        )

    @pytest.mark.asyncio
    async def test_returns_false_on_error_response(
        self, monitor: TrunkHealthMonitor, ami: AsyncMock
    ):
        """check_trunk should return False when AMI responds with 'Error'."""
        ami.send_action.return_value = _make_ami_response("Error")

        result = await monitor.check_trunk("main-trunk")

        assert result is False

    @pytest.mark.asyncio
    async def test_returns_false_on_exception(
        self, monitor: TrunkHealthMonitor, ami: AsyncMock
    ):
        """check_trunk should return False when AMI raises an exception."""
        ami.send_action.side_effect = ConnectionError("AMI disconnected")

        result = await monitor.check_trunk("main-trunk")

        assert result is False

    @pytest.mark.asyncio
    async def test_returns_false_on_empty_response(
        self, monitor: TrunkHealthMonitor, ami: AsyncMock
    ):
        """check_trunk should return False when AMI returns an empty list."""
        ami.send_action.return_value = []

        result = await monitor.check_trunk("main-trunk")

        assert result is False

    @pytest.mark.asyncio
    async def test_returns_true_case_insensitive(
        self, monitor: TrunkHealthMonitor, ami: AsyncMock
    ):
        """check_trunk should handle case-insensitive 'success' response."""
        ami.send_action.return_value = _make_ami_response("success")

        result = await monitor.check_trunk("main-trunk")

        assert result is True


# ---------------------------------------------------------------------------
# _run_health_checks
# ---------------------------------------------------------------------------


class TestRunHealthChecks:
    @pytest.mark.asyncio
    async def test_marks_trunk_down_on_failure(
        self,
        monitor: TrunkHealthMonitor,
        failover: RouteFailoverManager,
        ami: AsyncMock,
        bot: AsyncMock,
    ):
        """When a healthy trunk fails its check, it should be marked down
        and Super_Admin should be notified (Req 16.3)."""
        failover.configure_failover("main", [])
        ami.send_action.return_value = _make_ami_response("Error")

        await monitor._run_health_checks(bot)

        status = failover.get_all_status()["main"]
        assert status.is_available is False
        # Notification should have been sent
        bot.send_message.assert_awaited_once()
        sent_kwargs = bot.send_message.call_args
        assert sent_kwargs.kwargs["chat_id"] == SUPER_ADMIN_ID
        assert "DOWN" in sent_kwargs.kwargs["text"]

    @pytest.mark.asyncio
    async def test_marks_trunk_up_on_recovery(
        self,
        monitor: TrunkHealthMonitor,
        failover: RouteFailoverManager,
        ami: AsyncMock,
        bot: AsyncMock,
    ):
        """When a down trunk passes its check, it should be marked up
        and Super_Admin should be notified (Req 16.6)."""
        failover.configure_failover("main", [])
        failover.mark_trunk_down("main")
        ami.send_action.return_value = _make_ami_response("Success")

        await monitor._run_health_checks(bot)

        status = failover.get_all_status()["main"]
        assert status.is_available is True
        bot.send_message.assert_awaited_once()
        sent_kwargs = bot.send_message.call_args
        assert sent_kwargs.kwargs["chat_id"] == SUPER_ADMIN_ID
        assert "RECOVERED" in sent_kwargs.kwargs["text"]

    @pytest.mark.asyncio
    async def test_no_notification_when_status_unchanged(
        self,
        monitor: TrunkHealthMonitor,
        failover: RouteFailoverManager,
        ami: AsyncMock,
        bot: AsyncMock,
    ):
        """No notification should be sent when trunk status doesn't change."""
        failover.configure_failover("main", [])
        # Trunk is up and check succeeds — no transition
        ami.send_action.return_value = _make_ami_response("Success")

        await monitor._run_health_checks(bot)

        bot.send_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_notification_when_already_down(
        self,
        monitor: TrunkHealthMonitor,
        failover: RouteFailoverManager,
        ami: AsyncMock,
        bot: AsyncMock,
    ):
        """No notification when trunk was already down and stays down."""
        failover.configure_failover("main", [])
        failover.mark_trunk_down("main")
        ami.send_action.return_value = _make_ami_response("Error")

        await monitor._run_health_checks(bot)

        bot.send_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_checks_all_configured_trunks(
        self,
        monitor: TrunkHealthMonitor,
        failover: RouteFailoverManager,
        ami: AsyncMock,
        bot: AsyncMock,
    ):
        """All trunks known to the failover manager should be checked."""
        failover.configure_failover("main", ["red", "black"])
        ami.send_action.return_value = _make_ami_response("Success")

        await monitor._run_health_checks(bot)

        # Should have called send_action for each trunk
        assert ami.send_action.await_count == 3
        endpoints_checked = [
            c.args[0]["Endpoint"] for c in ami.send_action.call_args_list
        ]
        assert set(endpoints_checked) == {"main", "red", "black"}

    @pytest.mark.asyncio
    async def test_skips_when_no_trunks_configured(
        self,
        monitor: TrunkHealthMonitor,
        ami: AsyncMock,
        bot: AsyncMock,
    ):
        """Should do nothing when no trunks are configured."""
        await monitor._run_health_checks(bot)

        ami.send_action.assert_not_awaited()
        bot.send_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_notification_failure_does_not_crash(
        self,
        monitor: TrunkHealthMonitor,
        failover: RouteFailoverManager,
        ami: AsyncMock,
        bot: AsyncMock,
    ):
        """If Telegram notification fails, the monitor should not crash."""
        failover.configure_failover("main", [])
        ami.send_action.return_value = _make_ami_response("Error")
        bot.send_message.side_effect = Exception("Telegram API error")

        # Should not raise
        await monitor._run_health_checks(bot)

        # Trunk should still be marked down despite notification failure
        status = failover.get_all_status()["main"]
        assert status.is_available is False


# ---------------------------------------------------------------------------
# start_monitoring (PTB JobQueue integration)
# ---------------------------------------------------------------------------


class TestStartMonitoring:
    def test_registers_repeating_job(self, monitor: TrunkHealthMonitor):
        """start_monitoring should register a repeating job on the JobQueue."""
        app = MagicMock()
        job_queue = MagicMock()
        app.job_queue = job_queue

        monitor.start_monitoring(app)

        job_queue.run_repeating.assert_called_once()
        kwargs = job_queue.run_repeating.call_args.kwargs
        assert kwargs["interval"] == 30
        assert kwargs["name"] == "trunk_health_monitor"

    def test_no_crash_when_job_queue_is_none(self, monitor: TrunkHealthMonitor):
        """start_monitoring should log an error if JobQueue is None."""
        app = MagicMock()
        app.job_queue = None

        # Should not raise
        monitor.start_monitoring(app)

    def test_custom_interval(
        self, ami: AsyncMock, failover: RouteFailoverManager
    ):
        """Custom check_interval should be used for the repeating job."""
        custom_monitor = TrunkHealthMonitor(
            ami_manager=ami,
            failover_manager=failover,
            super_admin_id=SUPER_ADMIN_ID,
            check_interval=60,
        )
        app = MagicMock()
        job_queue = MagicMock()
        app.job_queue = job_queue

        custom_monitor.start_monitoring(app)

        kwargs = job_queue.run_repeating.call_args.kwargs
        assert kwargs["interval"] == 60


# ---------------------------------------------------------------------------
# _job_callback
# ---------------------------------------------------------------------------


class TestJobCallback:
    @pytest.mark.asyncio
    async def test_delegates_to_run_health_checks(
        self, monitor: TrunkHealthMonitor, ami: AsyncMock
    ):
        """_job_callback should call _run_health_checks with context.bot."""
        context = MagicMock()
        context.bot = AsyncMock()

        with patch.object(
            monitor, "_run_health_checks", new_callable=AsyncMock
        ) as mock_run:
            await monitor._job_callback(context)
            mock_run.assert_awaited_once_with(context.bot)


# ---------------------------------------------------------------------------
# Properties and defaults
# ---------------------------------------------------------------------------


class TestProperties:
    def test_default_check_interval(self):
        """DEFAULT_CHECK_INTERVAL should be 30 seconds."""
        assert DEFAULT_CHECK_INTERVAL == 30

    def test_check_interval_property(
        self, monitor: TrunkHealthMonitor
    ):
        """check_interval property should return the configured value."""
        assert monitor.check_interval == 30
