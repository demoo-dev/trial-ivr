"""Unit tests for bot.routing.failover_manager — trunk failover chains.

Tests cover:
- Configuring failover chains
- get_available_trunk returns primary when healthy
- get_available_trunk walks chain when primary is down
- get_available_trunk returns None when all trunks are down
- mark_trunk_down / mark_trunk_up state transitions
- get_all_status returns a snapshot of all trunks
- TrunkStatus dataclass defaults

Requirements: 16.1, 16.4, 16.5
"""

from datetime import datetime, timezone

import pytest

from bot.routing.failover_manager import RouteFailoverManager, TrunkStatus


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def manager() -> RouteFailoverManager:
    """Create a fresh RouteFailoverManager."""
    return RouteFailoverManager()


# ---------------------------------------------------------------------------
# TrunkStatus dataclass
# ---------------------------------------------------------------------------


class TestTrunkStatusDataclass:
    def test_defaults(self):
        """TrunkStatus should default to available with no timestamps."""
        status = TrunkStatus(name="main")
        assert status.name == "main"
        assert status.is_available is True
        assert status.last_check is None
        assert status.last_failure is None

    def test_explicit_fields(self):
        """TrunkStatus should store all provided fields."""
        ts = datetime(2025, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        status = TrunkStatus(
            name="red",
            is_available=False,
            last_check=ts,
            last_failure=ts,
        )
        assert status.name == "red"
        assert status.is_available is False
        assert status.last_check == ts
        assert status.last_failure == ts


# ---------------------------------------------------------------------------
# configure_failover
# ---------------------------------------------------------------------------


class TestConfigureFailover:
    def test_configure_creates_chain(self, manager: RouteFailoverManager):
        """configure_failover should store the backup list for the primary."""
        manager.configure_failover("main", ["red", "black"])

        # The chain should be accessible via get_available_trunk
        trunk = manager.get_available_trunk("main")
        assert trunk == "main"

    def test_configure_creates_status_entries(self, manager: RouteFailoverManager):
        """configure_failover should create TrunkStatus for all trunks."""
        manager.configure_failover("main", ["red", "black"])

        statuses = manager.get_all_status()
        assert "main" in statuses
        assert "red" in statuses
        assert "black" in statuses
        for name in ("main", "red", "black"):
            assert statuses[name].is_available is True

    def test_configure_with_empty_backups(self, manager: RouteFailoverManager):
        """configure_failover with no backups should still work."""
        manager.configure_failover("main", [])

        trunk = manager.get_available_trunk("main")
        assert trunk == "main"

    def test_configure_replaces_existing_chain(self, manager: RouteFailoverManager):
        """Calling configure_failover again replaces the previous chain."""
        manager.configure_failover("main", ["red"])
        manager.configure_failover("main", ["black", "gold"])

        # Mark main down — should failover to black (new chain), not red
        manager.mark_trunk_down("main")
        trunk = manager.get_available_trunk("main")
        assert trunk == "black"

    def test_configure_does_not_reset_existing_status(
        self, manager: RouteFailoverManager
    ):
        """Re-configuring should not reset a trunk's existing status."""
        manager.configure_failover("main", ["red"])
        manager.mark_trunk_down("red")

        # Re-configure with red still in the chain
        manager.configure_failover("main", ["red", "black"])

        statuses = manager.get_all_status()
        assert statuses["red"].is_available is False


# ---------------------------------------------------------------------------
# get_available_trunk (Requirement 16.4)
# ---------------------------------------------------------------------------


class TestGetAvailableTrunk:
    def test_returns_primary_when_healthy(self, manager: RouteFailoverManager):
        """Should return the primary trunk when it is available."""
        manager.configure_failover("main", ["red", "black"])
        assert manager.get_available_trunk("main") == "main"

    def test_failover_to_first_backup(self, manager: RouteFailoverManager):
        """Should return first backup when primary is down."""
        manager.configure_failover("main", ["red", "black"])
        manager.mark_trunk_down("main")

        assert manager.get_available_trunk("main") == "red"

    def test_failover_to_second_backup(self, manager: RouteFailoverManager):
        """Should skip unavailable backups and return the next healthy one."""
        manager.configure_failover("main", ["red", "black"])
        manager.mark_trunk_down("main")
        manager.mark_trunk_down("red")

        assert manager.get_available_trunk("main") == "black"

    def test_all_down_returns_none(self, manager: RouteFailoverManager):
        """Should return None when all trunks in the chain are down (Req 16.5)."""
        manager.configure_failover("main", ["red", "black"])
        manager.mark_trunk_down("main")
        manager.mark_trunk_down("red")
        manager.mark_trunk_down("black")

        assert manager.get_available_trunk("main") is None

    def test_unknown_primary_returns_itself(self, manager: RouteFailoverManager):
        """An unconfigured primary with no status should be assumed healthy."""
        assert manager.get_available_trunk("unknown") == "unknown"

    def test_recovery_restores_primary(self, manager: RouteFailoverManager):
        """After marking primary back up, it should be returned again."""
        manager.configure_failover("main", ["red"])
        manager.mark_trunk_down("main")
        assert manager.get_available_trunk("main") == "red"

        manager.mark_trunk_up("main")
        assert manager.get_available_trunk("main") == "main"


# ---------------------------------------------------------------------------
# mark_trunk_down / mark_trunk_up
# ---------------------------------------------------------------------------


class TestTrunkHealthBookkeeping:
    def test_mark_down_sets_unavailable(self, manager: RouteFailoverManager):
        """mark_trunk_down should set is_available to False."""
        manager.configure_failover("main", [])
        manager.mark_trunk_down("main")

        status = manager.get_all_status()["main"]
        assert status.is_available is False
        assert status.last_failure is not None
        assert status.last_check is not None

    def test_mark_up_sets_available(self, manager: RouteFailoverManager):
        """mark_trunk_up should set is_available to True."""
        manager.configure_failover("main", [])
        manager.mark_trunk_down("main")
        manager.mark_trunk_up("main")

        status = manager.get_all_status()["main"]
        assert status.is_available is True
        assert status.last_check is not None
        # last_failure should still be set from the earlier down event
        assert status.last_failure is not None

    def test_mark_down_unknown_trunk_creates_entry(
        self, manager: RouteFailoverManager
    ):
        """Marking an unknown trunk down should create a status entry."""
        manager.mark_trunk_down("new-trunk")

        statuses = manager.get_all_status()
        assert "new-trunk" in statuses
        assert statuses["new-trunk"].is_available is False

    def test_mark_up_unknown_trunk_creates_entry(
        self, manager: RouteFailoverManager
    ):
        """Marking an unknown trunk up should create a status entry."""
        manager.mark_trunk_up("new-trunk")

        statuses = manager.get_all_status()
        assert "new-trunk" in statuses
        assert statuses["new-trunk"].is_available is True

    def test_repeated_mark_down_updates_timestamps(
        self, manager: RouteFailoverManager
    ):
        """Calling mark_trunk_down twice should update last_check each time."""
        manager.mark_trunk_down("main")
        first_check = manager.get_all_status()["main"].last_check

        manager.mark_trunk_down("main")
        second_check = manager.get_all_status()["main"].last_check

        assert second_check is not None
        assert first_check is not None
        assert second_check >= first_check


# ---------------------------------------------------------------------------
# get_all_status
# ---------------------------------------------------------------------------


class TestGetAllStatus:
    def test_empty_manager(self, manager: RouteFailoverManager):
        """get_all_status on a fresh manager should return an empty dict."""
        assert manager.get_all_status() == {}

    def test_returns_all_configured_trunks(self, manager: RouteFailoverManager):
        """get_all_status should include every trunk that has been seen."""
        manager.configure_failover("main", ["red", "black"])
        manager.mark_trunk_down("gold")  # not in any chain

        statuses = manager.get_all_status()
        assert set(statuses.keys()) == {"main", "red", "black", "gold"}

    def test_returns_shallow_copy(self, manager: RouteFailoverManager):
        """Mutating the returned dict should not affect internal state."""
        manager.configure_failover("main", [])

        statuses = manager.get_all_status()
        statuses.pop("main")

        # Internal state should still have "main"
        assert "main" in manager.get_all_status()
