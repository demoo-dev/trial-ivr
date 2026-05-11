"""Multi-route failover manager for PJSIP trunk resilience.

Maintains ordered failover chains (primary → backup1 → backup2 …) and
per-trunk health status.  When a call is initiated and the primary trunk
is unavailable, ``get_available_trunk`` walks the chain and returns the
first healthy alternative — or ``None`` when every trunk in the chain is
down.

Requirements: 16.1, 16.4, 16.5
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class TrunkStatus:
    """Health snapshot for a single PJSIP trunk.

    Attributes
    ----------
    name : str
        Trunk identifier (e.g. ``"main-trunk"``).
    is_available : bool
        ``True`` when the trunk last passed a health check.
    last_check : datetime | None
        Timestamp of the most recent health check.
    last_failure : datetime | None
        Timestamp of the most recent failure, or ``None`` if the trunk
        has never failed.
    """

    name: str
    is_available: bool = True
    last_check: Optional[datetime] = None
    last_failure: Optional[datetime] = None


# ---------------------------------------------------------------------------
# RouteFailoverManager
# ---------------------------------------------------------------------------


class RouteFailoverManager:
    """Manages trunk failover chains and health bookkeeping.

    Usage
    -----
    1. Call ``configure_failover("main", ["red", "black"])`` to define
       the chain *main → red → black*.
    2. The ``TrunkHealthMonitor`` (separate module) calls
       ``mark_trunk_down`` / ``mark_trunk_up`` as health checks run.
    3. At call-time, ``get_available_trunk("main")`` returns the first
       healthy trunk in the chain, or ``None`` if all are down
       (Requirement 16.5).
    """

    def __init__(self) -> None:
        # primary trunk name → ordered list of backup trunk names
        self._failover_chains: Dict[str, List[str]] = {}
        # trunk name → current health status
        self._trunk_status: Dict[str, TrunkStatus] = {}

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def configure_failover(
        self, primary: str, backups: List[str]
    ) -> None:
        """Define or replace the failover chain for *primary*.

        The chain is stored as ``[primary, backup1, backup2, …]`` so
        that ``get_available_trunk`` can iterate in order.

        Parameters
        ----------
        primary : str
            The primary trunk name (Requirement 16.1).
        backups : list[str]
            Ordered list of backup trunk names.
        """
        self._failover_chains[primary] = list(backups)

        # Ensure every trunk in the chain has a status entry.
        for trunk_name in [primary, *backups]:
            if trunk_name not in self._trunk_status:
                self._trunk_status[trunk_name] = TrunkStatus(
                    name=trunk_name
                )

        logger.info(
            "Failover chain configured: %s → %s",
            primary,
            " → ".join(backups) if backups else "(no backups)",
        )

    # ------------------------------------------------------------------
    # Trunk selection (Requirement 16.4)
    # ------------------------------------------------------------------

    def get_available_trunk(self, primary: str) -> Optional[str]:
        """Return the first healthy trunk in the failover chain.

        Walks ``[primary, backup1, backup2, …]`` and returns the first
        trunk whose ``is_available`` flag is ``True``.  Returns ``None``
        when every trunk in the chain is down (Requirement 16.5).

        Parameters
        ----------
        primary : str
            The primary trunk name to start the search from.
        """
        chain = [primary, *self._failover_chains.get(primary, [])]

        for trunk_name in chain:
            status = self._trunk_status.get(trunk_name)
            # Trunks with no explicit status entry are assumed healthy.
            if status is None or status.is_available:
                if trunk_name != primary:
                    logger.warning(
                        "Primary trunk '%s' unavailable — failing over "
                        "to '%s'",
                        primary,
                        trunk_name,
                    )
                return trunk_name

        logger.error(
            "All trunks in failover chain for '%s' are unavailable: %s",
            primary,
            chain,
        )
        return None

    # ------------------------------------------------------------------
    # Health bookkeeping
    # ------------------------------------------------------------------

    def mark_trunk_down(self, name: str) -> None:
        """Mark a trunk as unavailable after a failed health check.

        Parameters
        ----------
        name : str
            Trunk identifier.
        """
        now = datetime.now(timezone.utc)
        status = self._trunk_status.get(name)
        if status is None:
            status = TrunkStatus(name=name)
            self._trunk_status[name] = status

        was_available = status.is_available
        status.is_available = False
        status.last_check = now
        status.last_failure = now

        if was_available:
            logger.warning("Trunk '%s' marked DOWN", name)
        else:
            logger.debug("Trunk '%s' still DOWN (re-checked)", name)

    def mark_trunk_up(self, name: str) -> None:
        """Mark a trunk as available after a successful health check.

        Parameters
        ----------
        name : str
            Trunk identifier.
        """
        now = datetime.now(timezone.utc)
        status = self._trunk_status.get(name)
        if status is None:
            status = TrunkStatus(name=name)
            self._trunk_status[name] = status

        was_available = status.is_available
        status.is_available = True
        status.last_check = now

        if not was_available:
            logger.info("Trunk '%s' recovered — marked UP", name)
        else:
            logger.debug("Trunk '%s' still UP (re-checked)", name)

    # ------------------------------------------------------------------
    # Status queries
    # ------------------------------------------------------------------

    def get_all_status(self) -> Dict[str, TrunkStatus]:
        """Return a snapshot of all known trunk statuses.

        The returned dictionary is a shallow copy so callers cannot
        mutate the internal registry.  ``TrunkStatus`` instances are
        dataclasses and are safe to read without locking because the
        manager is only mutated from the single asyncio event loop.
        """
        return dict(self._trunk_status)
