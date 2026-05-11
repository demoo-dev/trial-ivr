"""Unit tests for the refactored CallManager.

Covers:
- Failover-aware trunk selection during call initiation
- Registration with CallTracker and CallStateManager on initiation
- Call-connected hook: recording start + LiveControlPanel send
- Call cleanup: recording stop, CDR persistence, state removal
- StasisStart / StasisEnd event wiring
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.commands.call_manager import CallManager
from bot.conference.manager import Conference, ConferenceManager
from bot.routing.failover_manager import RouteFailoverManager
from bot.telephony.recording_manager import RecordingManager
from bot.tracking.call_state_manager import CallStateManager
from bot.tracking.call_tracker import ActiveCallRecord, CallTracker
from bot.utils.ari_manager import ARIManager


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


def _make_ami_mock() -> MagicMock:
    """Return a mock AMI manager whose send_action succeeds."""
    ami = MagicMock()
    ami.send_action = AsyncMock(return_value=[{"Response": "Success"}])
    return ami


def _make_ari_mock() -> MagicMock:
    """Return a mock ARI manager with event handler registration."""
    ari = MagicMock(spec=ARIManager)
    ari.register_event_handler = MagicMock()
    ari.originate_call = AsyncMock(return_value="chan-target-123")
    ari.create_bridge = AsyncMock(return_value={"id": "bridge-1"})
    ari.add_channel_to_bridge = AsyncMock(return_value=True)
    ari.destroy_bridge = AsyncMock(return_value=True)
    ari.hangup_channel = AsyncMock(return_value=True)
    return ari


def _make_conference_manager(ari: MagicMock) -> MagicMock:
    """Return a mock ConferenceManager."""
    cm = MagicMock(spec=ConferenceManager)
    conf = Conference(bridge_id="call-1")
    cm.create_conference = AsyncMock(return_value=conf)
    cm.add_participant = AsyncMock(return_value=True)
    cm.remove_participant = AsyncMock(return_value=True)
    cm.end_conference = AsyncMock(return_value=True)
    cm.get_conference_status = MagicMock(return_value={"participants": 0})
    cm.active_conferences = {}
    return cm


@pytest.fixture
def failover() -> RouteFailoverManager:
    fm = RouteFailoverManager()
    fm.configure_failover("main-trunk", ["red-trunk", "black-trunk"])
    return fm


@pytest.fixture
def call_tracker() -> CallTracker:
    return CallTracker()


@pytest.fixture
def call_state_manager() -> CallStateManager:
    return CallStateManager()


@pytest.fixture
def recording_manager() -> MagicMock:
    rm = MagicMock(spec=RecordingManager)
    rm.start_recording = AsyncMock(return_value="rec-001")
    rm.stop_recording = AsyncMock(return_value=None)
    return rm


@pytest.fixture
def bot_mock() -> MagicMock:
    bot = MagicMock()
    bot.send_message = AsyncMock()
    return bot


@pytest.fixture
def manager(
    failover,
    call_tracker,
    call_state_manager,
    recording_manager,
    bot_mock,
) -> CallManager:
    ami = _make_ami_mock()
    ari = _make_ari_mock()
    cm = _make_conference_manager(ari)
    mgr = CallManager(
        ami_manager=ami,
        ari_manager=ari,
        conference_manager=cm,
        call_tracker=call_tracker,
        call_state_manager=call_state_manager,
        failover_manager=failover,
        recording_manager=recording_manager,
        bot=bot_mock,
    )
    return mgr


# ---------------------------------------------------------------------------
# Tests: initiate_call
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_initiate_call_success(manager: CallManager):
    """A successful call initiation registers with tracker and state manager."""
    result = await manager.initiate_call(
        agent_number="100",
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559999999",
        agent_telegram_id=42,
    )

    assert result["success"] is True
    assert "call_id" in result

    # CallTracker should have one active call
    active = await manager.call_tracker.get_active_calls()
    assert len(active) == 1
    assert active[0].status == "ringing"
    assert active[0].agent_telegram_id == 42

    # CallStateManager should have state for agent 42
    state = await manager.call_state_manager.get_state(42)
    assert state is not None
    assert state.status == "ringing"


@pytest.mark.asyncio
async def test_initiate_call_failover_selects_backup(manager: CallManager):
    """When the primary trunk is down, the failover manager picks a backup."""
    manager.failover_manager.mark_trunk_down("main-trunk")

    result = await manager.initiate_call(
        agent_number="100",
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559999999",
        agent_telegram_id=42,
    )

    assert result["success"] is True

    # The tracker should record the backup trunk
    active = await manager.call_tracker.get_active_calls()
    assert active[0].trunk == "red-trunk"


@pytest.mark.asyncio
async def test_initiate_call_all_trunks_down(manager: CallManager):
    """When all trunks are down, the call is declined."""
    manager.failover_manager.mark_trunk_down("main-trunk")
    manager.failover_manager.mark_trunk_down("red-trunk")
    manager.failover_manager.mark_trunk_down("black-trunk")

    result = await manager.initiate_call(
        agent_number="100",
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559999999",
        agent_telegram_id=42,
    )

    assert result["success"] is False
    assert "No routes available" in result["message"]


@pytest.mark.asyncio
async def test_initiate_call_conference_failure(manager: CallManager):
    """If conference creation fails, the call is not initiated."""
    manager.conference_manager.create_conference = AsyncMock(return_value=None)

    result = await manager.initiate_call(
        agent_number="100",
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559999999",
    )

    assert result["success"] is False
    assert "conference" in result["message"].lower()


# ---------------------------------------------------------------------------
# Tests: _on_call_connected
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_call_connected_starts_recording_and_panel(manager: CallManager):
    """When both parties connect, recording starts and panel is sent."""
    # Set up a call first
    result = await manager.initiate_call(
        agent_number="100",
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559999999",
        agent_telegram_id=42,
    )
    call_id = result["call_id"]
    call_info = manager.active_calls[call_id]

    # Simulate the connected hook
    with patch(
        "bot.commands.call_manager.LiveControlPanel.send_panel",
        new_callable=AsyncMock,
    ) as mock_panel:
        await manager._on_call_connected(call_id, call_info)

    # Recording should have been started
    manager.recording_manager.start_recording.assert_awaited_once_with(
        bridge_id=call_id,
        call_id=call_id,
        agent_telegram_id=42,
    )
    assert call_id in manager._active_recordings

    # CallTracker status should be "connected"
    call_record = await manager.call_tracker.get_call(call_id)
    assert call_record is not None
    assert call_record.status == "connected"


# ---------------------------------------------------------------------------
# Tests: cleanup_call
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cleanup_call_stops_recording_and_persists_cdr(manager: CallManager):
    """Cleanup stops recording, persists CDR, and removes state."""
    # Initiate and simulate connect
    result = await manager.initiate_call(
        agent_number="100",
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559999999",
        agent_telegram_id=42,
    )
    call_id = result["call_id"]
    call_info = manager.active_calls[call_id]

    # Simulate recording started
    manager._active_recordings[call_id] = "rec-001"

    # Patch CDR persistence (end_call writes to DB)
    with patch.object(
        manager.call_tracker, "end_call", new_callable=AsyncMock
    ) as mock_end:
        await manager.cleanup_call(call_id)

    # Recording should have been stopped
    manager.recording_manager.stop_recording.assert_awaited_once_with("rec-001")

    # CDR should have been persisted
    mock_end.assert_awaited_once()
    assert mock_end.call_args[0][0] == call_id

    # CallStateManager should no longer have state for agent 42
    state = await manager.call_state_manager.get_state(42)
    assert state is None

    # Conference should have been ended
    manager.conference_manager.end_conference.assert_awaited()


# ---------------------------------------------------------------------------
# Tests: StasisStart / StasisEnd event wiring
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stasis_event_handlers_registered(manager: CallManager):
    """ARI event handlers for StasisStart and StasisEnd are registered."""
    calls = manager.ari.register_event_handler.call_args_list
    event_types = [c[0][0] for c in calls]
    assert "StasisStart" in event_types
    assert "StasisEnd" in event_types


@pytest.mark.asyncio
async def test_stasis_end_triggers_cleanup(manager: CallManager):
    """StasisEnd for the last channel in a conference triggers cleanup."""
    # Initiate a call
    result = await manager.initiate_call(
        agent_number="100",
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559999999",
        agent_telegram_id=42,
    )
    call_id = result["call_id"]

    # Simulate a conference with the channel
    conf = Conference(bridge_id=call_id)
    conf.participants = ["chan-agent-1"]
    manager.conference_manager.active_conferences[call_id] = conf

    # After remove_participant, conference is empty
    manager.conference_manager.get_conference_status.return_value = {
        "participants": 0
    }

    # Patch cleanup to verify it's called
    with patch.object(
        manager, "cleanup_call", new_callable=AsyncMock
    ) as mock_cleanup:
        event = {"channel": {"id": "chan-agent-1"}}
        await manager._on_stasis_end(event)

    mock_cleanup.assert_awaited_once_with(call_id)


# ---------------------------------------------------------------------------
# Tests: backward compatibility
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_legacy_handle_channel_entered_ari(manager: CallManager):
    """Legacy handle_channel_entered_ari still works."""
    # Set up a call
    result = await manager.initiate_call(
        agent_number="100",
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559999999",
        agent_telegram_id=42,
    )
    call_id = result["call_id"]

    ok = await manager.handle_channel_entered_ari(
        "chan-agent-1", call_id, "agent"
    )
    assert ok is True
    manager.conference_manager.add_participant.assert_awaited()


@pytest.mark.asyncio
async def test_get_call_status(manager: CallManager):
    """get_call_status returns call info merged with conference status."""
    result = await manager.initiate_call(
        agent_number="100",
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559999999",
    )
    call_id = result["call_id"]

    status = manager.get_call_status(call_id)
    assert status is not None
    assert status["agent_number"] == "100"


@pytest.mark.asyncio
async def test_cleanup_all(manager: CallManager):
    """cleanup_all cleans up every active call."""
    await manager.initiate_call(
        agent_number="100",
        target_number="+15551234567",
        trunk="main-trunk",
        caller_id="+15559999999",
        agent_telegram_id=42,
    )

    with patch.object(
        manager.call_tracker, "end_call", new_callable=AsyncMock
    ):
        await manager.cleanup_all()

    assert len(manager.active_calls) == 0
