"""Periodic trunk health monitoring via AMI PJSIPQualify.

Sends ``PJSIPQualify`` actions at a configurable interval (default 30 s)
for every trunk known to the :class:`RouteFailoverManager`.  When a trunk
transitions from *up → down* or *down → up*, the monitor updates the
failover manager and notifies the Super_Admin via Telegram.

Designed to be registered as a PTB ``JobQueue`` repeating job so that it
runs inside the same asyncio event loop as the rest of the application.

Requirements: 16.2, 16.3, 16.6
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Optional

from bot.routing.failover_manager import RouteFailoverManager

if TYPE_CHECKING:
    from panoramisk import Manager as PanoramiskManager
    from telegram import Bot
    from telegram.ext import Application, CallbackContext

logger = logging.getLogger(__name__)

# Default health-check interval in seconds (Requirement 16.2).
DEFAULT_CHECK_INTERVAL: int = 30


class TrunkHealthMonitor:
    """Monitors PJSIP trunk health and drives failover state transitions.

    Parameters
    ----------
    ami_manager : panoramisk.Manager
        Connected AMI manager used to send ``PJSIPQualify`` actions.
    failover_manager : RouteFailoverManager
        Failover manager whose ``mark_trunk_down`` / ``mark_trunk_up``
        methods are called on health-check results.
    super_admin_id : int
        Telegram chat ID of the Super_Admin who receives health alerts.
    check_interval : int
        Seconds between health-check sweeps (default 30).
    """

    def __init__(
        self,
        ami_manager: "PanoramiskManager",
        failover_manager: RouteFailoverManager,
        super_admin_id: int,
        check_interval: int = DEFAULT_CHECK_INTERVAL,
    ) -> None:
        self._ami: "PanoramiskManager" = ami_manager
        self._failover: RouteFailoverManager = failover_manager
        self._super_admin_id: int = super_admin_id
        self._check_interval: int = check_interval

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    @property
    def check_interval(self) -> int:
        """Return the configured health-check interval in seconds."""
        return self._check_interval

    # ------------------------------------------------------------------
    # Individual trunk check (Requirement 16.2)
    # ------------------------------------------------------------------

    async def check_trunk(self, trunk_name: str) -> bool:
        """Send an AMI ``PJSIPQualify`` action for *trunk_name*.

        Returns ``True`` when the trunk responds successfully, ``False``
        on any error or non-success response.

        Parameters
        ----------
        trunk_name : str
            The PJSIP endpoint name to qualify.
        """
        try:
            response = await self._ami.send_action(
                {"Action": "PJSIPQualify", "Endpoint": trunk_name}
            )
            # panoramisk returns a list of ``Message`` objects.  The
            # first message carries the ``Response`` header.
            if response and hasattr(response, "__iter__"):
                for msg in response:
                    resp_value = getattr(msg, "Response", None) or msg.get(
                        "Response", ""
                    )
                    if str(resp_value).lower() == "success":
                        return True
                return False

            # Single-message shortcut (some panoramisk versions).
            resp_value = getattr(response, "Response", None) or ""
            return str(resp_value).lower() == "success"
        except Exception:
            logger.exception(
                "AMI PJSIPQualify failed for trunk '%s'", trunk_name
            )
            return False

    # ------------------------------------------------------------------
    # Monitoring sweep
    # ------------------------------------------------------------------

    async def _run_health_checks(self, bot: "Bot") -> None:
        """Check every known trunk and handle state transitions.

        Called by the PTB ``JobQueue`` callback.  For each trunk:

        * **Failure** (was up, now down): call ``mark_trunk_down`` and
          notify Super_Admin (Requirement 16.3).
        * **Recovery** (was down, now up): call ``mark_trunk_up`` and
          notify Super_Admin (Requirement 16.6).
        * **No change**: update the failover manager silently.
        """
        all_status = self._failover.get_all_status()
        if not all_status:
            logger.debug("No trunks configured — skipping health check.")
            return

        for trunk_name, status in all_status.items():
            healthy = await self.check_trunk(trunk_name)
            was_available = status.is_available

            if healthy:
                self._failover.mark_trunk_up(trunk_name)
                if not was_available:
                    # Recovery — notify Super_Admin (Req 16.6).
                    await self._notify_recovery(bot, trunk_name)
            else:
                self._failover.mark_trunk_down(trunk_name)
                if was_available:
                    # New failure — notify Super_Admin (Req 16.3).
                    await self._notify_failure(bot, trunk_name)

    # ------------------------------------------------------------------
    # Telegram notifications
    # ------------------------------------------------------------------

    async def _notify_failure(self, bot: "Bot", trunk_name: str) -> None:
        """Send a trunk-down alert to the Super_Admin."""
        text = (
            f"\u26a0\ufe0f *Trunk DOWN*: `{trunk_name}`\n"
            "The trunk failed its health check and has been marked "
            "unavailable.  Calls will fail over to the next backup trunk."
        )
        try:
            await bot.send_message(
                chat_id=self._super_admin_id,
                text=text,
                parse_mode="Markdown",
            )
        except Exception:
            logger.exception(
                "Failed to send trunk-down notification for '%s'",
                trunk_name,
            )

    async def _notify_recovery(self, bot: "Bot", trunk_name: str) -> None:
        """Send a trunk-recovered alert to the Super_Admin."""
        text = (
            f"\u2705 *Trunk RECOVERED*: `{trunk_name}`\n"
            "The trunk passed its health check and is available again."
        )
        try:
            await bot.send_message(
                chat_id=self._super_admin_id,
                text=text,
                parse_mode="Markdown",
            )
        except Exception:
            logger.exception(
                "Failed to send trunk-recovery notification for '%s'",
                trunk_name,
            )

    # ------------------------------------------------------------------
    # PTB JobQueue integration
    # ------------------------------------------------------------------

    async def _job_callback(self, context: "CallbackContext") -> None:
        """PTB ``JobQueue`` callback — delegates to ``_run_health_checks``."""
        bot: "Bot" = context.bot
        await self._run_health_checks(bot)

    def start_monitoring(self, application: "Application") -> None:
        """Register a repeating job on the PTB ``JobQueue``.

        The job fires every ``check_interval`` seconds and runs
        ``_run_health_checks`` with the application's ``Bot`` instance.

        Parameters
        ----------
        application : telegram.ext.Application
            The running PTB application whose ``job_queue`` is used.
        """
        job_queue = application.job_queue
        if job_queue is None:
            logger.error(
                "Cannot start trunk health monitoring — "
                "Application has no JobQueue."
            )
            return

        job_queue.run_repeating(
            callback=self._job_callback,
            interval=self._check_interval,
            first=self._check_interval,
            name="trunk_health_monitor",
        )
        logger.info(
            "Trunk health monitoring started (interval=%ds).",
            self._check_interval,
        )
