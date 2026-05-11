"""Unit tests for bot.tracking.call_state_manager — per-agent call state.

Tests cover:
- Setting and retrieving call state
- Removing call state without affecting other agents
- get_state returns a deep copy, not a reference
- get_all_states returns a deep copy
- Concurrent access is serialised by asyncio.Lock
- Missing state returns None

Requirements: 2.1, 2.2, 2.3, 2.4
"""

import asyncio
from datetime import datetime

import pytest

from bot.tracking.call_state_manager import CallState, CallStateManager


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_state(
    call_id: str = "call-1",
    status: str = "ringing",
    agent_channel_id: str = "agent-ch-1",
    target_channel_id: str = "target-ch-1",
    bridge_id: str = "bridge-1",
    trunk: str = "main-trunk",
) -> CallState:
    """Build a CallState with sensible defaults."""
    return CallState(
        call_id=call_id,
        status=status,
        agent_channel_id=agent_channel_id,
        target_channel_id=target_channel_id,
        bridge_id=bridge_id,
        start_time=datetime(2025, 1, 1, 12, 0, 0),
        trunk=trunk,
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def manager() -> CallStateManager:
    """Create a fresh CallStateManager."""
    return CallStateManager()


# ---------------------------------------------------------------------------
# CallState dataclass
# ---------------------------------------------------------------------------

class TestCallStateDataclass:
    def test_fields_stored(self):
        """CallState should store all provided fields."""
        ts = datetime(2025, 6, 15, 10, 30, 0)
        state = CallState(
            call_id="c1",
            status="connected",
            agent_channel_id="ach",
            target_channel_id="tch",
            bridge_id="br",
            start_time=ts,
            trunk="red-trunk",
        )
        assert state.call_id == "c1"
        assert state.status == "connected"
        assert state.agent_channel_id == "ach"
        assert state.target_channel_id == "tch"
        assert state.bridge_id == "br"
        assert state.start_time == ts
        assert state.trunk == "red-trunk"

    def test_defaults(self):
        """start_time defaults to utcnow and trunk defaults to empty string."""
        state = CallState(
            call_id="c1",
            status="ringing",
            agent_channel_id="a",
            target_channel_id="t",
            bridge_id="b",
        )
        assert isinstance(state.start_time, datetime)
        assert state.trunk == ""


# ---------------------------------------------------------------------------
# set_state / get_state
# ---------------------------------------------------------------------------

class TestSetAndGetState:
    @pytest.mark.asyncio
    async def test_set_and_get(self, manager: CallStateManager):
        """Setting state for an agent should be retrievable via get_state."""
        state = _make_state(call_id="call-42")
        await manager.set_state(100, state)

        result = await manager.get_state(100)
        assert result is not None
        assert result.call_id == "call-42"

    @pytest.mark.asyncio
    async def test_get_nonexistent_returns_none(self, manager: CallStateManager):
        """get_state for an unknown agent should return None."""
        result = await manager.get_state(999)
        assert result is None

    @pytest.mark.asyncio
    async def test_set_overwrites_previous(self, manager: CallStateManager):
        """Setting state for the same agent replaces the previous state."""
        await manager.set_state(100, _make_state(call_id="old"))
        await manager.set_state(100, _make_state(call_id="new"))

        result = await manager.get_state(100)
        assert result is not None
        assert result.call_id == "new"

    @pytest.mark.asyncio
    async def test_multiple_agents(self, manager: CallStateManager):
        """Different agents should have independent state."""
        await manager.set_state(1, _make_state(call_id="c1"))
        await manager.set_state(2, _make_state(call_id="c2"))

        r1 = await manager.get_state(1)
        r2 = await manager.get_state(2)
        assert r1 is not None and r1.call_id == "c1"
        assert r2 is not None and r2.call_id == "c2"


# ---------------------------------------------------------------------------
# remove_state
# ---------------------------------------------------------------------------

class TestRemoveState:
    @pytest.mark.asyncio
    async def test_remove_existing(self, manager: CallStateManager):
        """Removing an existing agent's state should make get_state return None."""
        await manager.set_state(100, _make_state())
        await manager.remove_state(100)

        assert await manager.get_state(100) is None

    @pytest.mark.asyncio
    async def test_remove_nonexistent_does_not_raise(self, manager: CallStateManager):
        """Removing state for an agent with no state should be a no-op."""
        await manager.remove_state(999)  # should not raise

    @pytest.mark.asyncio
    async def test_remove_does_not_affect_others(self, manager: CallStateManager):
        """Removing one agent's state must not affect other agents (Req 2.3)."""
        await manager.set_state(1, _make_state(call_id="c1"))
        await manager.set_state(2, _make_state(call_id="c2"))

        await manager.remove_state(1)

        assert await manager.get_state(1) is None
        r2 = await manager.get_state(2)
        assert r2 is not None and r2.call_id == "c2"


# ---------------------------------------------------------------------------
# Copy semantics (Requirement 2.4)
# ---------------------------------------------------------------------------

class TestCopySemantics:
    @pytest.mark.asyncio
    async def test_get_state_returns_copy(self, manager: CallStateManager):
        """get_state must return a copy — mutating it should not affect internal state."""
        await manager.set_state(100, _make_state(status="ringing"))

        copy = await manager.get_state(100)
        assert copy is not None
        copy.status = "MUTATED"

        original = await manager.get_state(100)
        assert original is not None
        assert original.status == "ringing"

    @pytest.mark.asyncio
    async def test_get_all_states_returns_copy(self, manager: CallStateManager):
        """get_all_states must return a copy of the entire dict."""
        await manager.set_state(1, _make_state(call_id="c1"))
        await manager.set_state(2, _make_state(call_id="c2"))

        all_states = await manager.get_all_states()

        # Mutate the returned dict
        all_states[1].status = "MUTATED"
        all_states.pop(2)

        # Internal state should be unaffected
        r1 = await manager.get_state(1)
        r2 = await manager.get_state(2)
        assert r1 is not None and r1.status != "MUTATED"
        assert r2 is not None and r2.call_id == "c2"

    @pytest.mark.asyncio
    async def test_get_all_states_empty(self, manager: CallStateManager):
        """get_all_states on an empty manager should return an empty dict."""
        result = await manager.get_all_states()
        assert result == {}


# ---------------------------------------------------------------------------
# Concurrent access (Requirement 2.2)
# ---------------------------------------------------------------------------

class TestConcurrency:
    @pytest.mark.asyncio
    async def test_concurrent_set_and_remove(self, manager: CallStateManager):
        """Concurrent set/remove operations should not corrupt state."""
        async def set_and_remove(agent_id: int) -> None:
            await manager.set_state(agent_id, _make_state(call_id=f"c-{agent_id}"))
            await asyncio.sleep(0)  # yield to event loop
            await manager.remove_state(agent_id)

        # Run 50 concurrent set-then-remove operations
        await asyncio.gather(*(set_and_remove(i) for i in range(50)))

        # All should be removed
        all_states = await manager.get_all_states()
        assert len(all_states) == 0

    @pytest.mark.asyncio
    async def test_concurrent_sets_all_persist(self, manager: CallStateManager):
        """Concurrent set operations for different agents should all persist."""
        async def set_state(agent_id: int) -> None:
            await manager.set_state(
                agent_id, _make_state(call_id=f"c-{agent_id}")
            )

        await asyncio.gather(*(set_state(i) for i in range(100)))

        all_states = await manager.get_all_states()
        assert len(all_states) == 100
        for i in range(100):
            assert all_states[i].call_id == f"c-{i}"
