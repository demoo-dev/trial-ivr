"""Preservation property tests for Call Bridge Audio Fixes.

These tests capture EXISTING CORRECT behavior on UNFIXED code. They verify
that non-buggy code paths remain unchanged after the fix is applied.

Properties tested:
1. Agent origination via AMI produces same Originate action with
   Context=ari-conference, Exten=start, all variables (CONF_ID, TARGET,
   CALLER_ID, CALLER_ID_NAME)
2. When both agent and target are in bridge, `_on_call_connected` is
   invoked with correct parameters
3. When both parties have left (conference empty), `cleanup_call`
   performs full cleanup
4. Unknown channels triggering StasisEnd are handled gracefully without
   calling cleanup_call if conference still has participants

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6**

EXPECTED OUTCOME: These tests PASS on unfixed code — they confirm baseline
behavior to preserve.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hypothesis import given, settings, assume
from hypothesis import strategies as st

from bot.utils.ari_manager import ARIManager
from bot.commands.call_manager import CallManager
from bot.conference.manager import Conference, ConferenceManager
from bot.routing.failover_manager import RouteFailoverManager
from bot.tracking.call_state_manager import CallStateManager
from bot.tracking.call_tracker import CallTracker


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Conference IDs — UUID-like strings
conf_id_st = st.uuids().map(str)

# Phone numbers in E.164-like format
phone_number_st = st.from_regex(r"\+1[2-9]\d{9}", fullmatch=True)

# Trunk names used in the system
trunk_st = st.sampled_from(["main-trunk", "red-trunk", "black-trunk"])

# Caller ID names — non-empty printable strings
caller_id_name_st = st.text(
    alphabet=st.characters(
        whitelist_categories=("L", "N", "Z"),
        blacklist_characters="\x00\n\r",
    ),
    min_size=1,
    max_size=40,
).filter(lambda s: s.strip())

# Channel IDs — alphanumeric strings
channel_id_st = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N")),
    min_size=8,
    max_size=20,
).filter(lambda s: s.strip())

# Agent numbers (extensions)
agent_number_st = st.from_regex(r"[1-9]\d{2}", fullmatch=True)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_ami_mock() -> MagicMock:
    """Return a mock AMI manager."""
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
    ari.remove_channel_from_bridge = AsyncMock(return_value=True)
    ari.destroy_bridge = AsyncMock(return_value=True)
    ari.hangup_channel = AsyncMock(return_value=True)
    ari.app_name = "trial_ccaas"
    return ari


def _make_conference_manager(ari_mock: MagicMock) -> ConferenceManager:
    """Return a real ConferenceManager backed by the mocked ARI."""
    cm = ConferenceManager(ari_mock)
    return cm


def _make_call_manager_for_initiate(
    ari_mock: MagicMock = None,
    ami_mock: MagicMock = None,
) -> CallManager:
    """Build a CallManager with mocked dependencies for initiate_call tests."""
    if ami_mock is None:
        ami_mock = _make_ami_mock()
    if ari_mock is None:
        ari_mock = _make_ari_mock()
    cm = _make_conference_manager(ari_mock)

    mgr = CallManager(
        ami_manager=ami_mock,
        ari_manager=ari_mock,
        conference_manager=cm,
        call_tracker=None,
        call_state_manager=None,
        failover_manager=None,
    )
    return mgr


def _make_call_manager_with_state(
    conf_id: str,
    target_number: str,
    trunk: str,
    caller_id: str,
    caller_id_name: str,
) -> CallManager:
    """Build a CallManager with pre-populated call state."""
    ami = _make_ami_mock()
    ari = _make_ari_mock()
    cm = _make_conference_manager(ari)

    mgr = CallManager(
        ami_manager=ami,
        ari_manager=ari,
        conference_manager=cm,
        call_tracker=None,
        call_state_manager=None,
        failover_manager=None,
    )

    # Pre-populate active_calls as if initiate_call already ran
    mgr.active_calls[conf_id] = {
        "agent_number": "100",
        "target_number": target_number,
        "conference_id": conf_id,
        "status": "initiating",
        "trunk": trunk,
        "caller_id": caller_id,
        "caller_id_name": caller_id_name,
        "agent_telegram_id": 42,
    }
    mgr._call_agents[conf_id] = 42

    return mgr


# ---------------------------------------------------------------------------
# Property 1: Agent Origination via AMI Preservation
# For all valid call initiation parameters, `initiate_call` produces the
# same AMI Originate action with Context=ari-conference, Exten=start,
# and all channel variables (CONF_ID, TARGET, CALLER_ID, CALLER_ID_NAME).
# **Validates: Requirements 3.1, 3.4**
# ---------------------------------------------------------------------------


class TestAgentOriginationPreservation:
    """Preservation: Agent origination via AMI must continue to produce
    the correct Originate action with Context=ari-conference, Exten=start,
    Priority=1, and all required channel variables.
    """

    @given(
        agent_number=agent_number_st,
        target_number=phone_number_st,
        trunk=trunk_st,
        caller_id=phone_number_st,
        caller_id_name=caller_id_name_st,
    )
    @settings(max_examples=50)
    @pytest.mark.asyncio
    async def test_initiate_call_sends_correct_ami_originate(
        self,
        agent_number: str,
        target_number: str,
        trunk: str,
        caller_id: str,
        caller_id_name: str,
    ):
        """**Validates: Requirements 3.1**

        For any valid call initiation parameters, initiate_call sends an
        AMI Originate action with Context=ari-conference, Exten=start,
        and channel variables CONF_ID, TARGET, CALLER_ID, CALLER_ID_NAME.
        """
        ami_mock = _make_ami_mock()
        ari_mock = _make_ari_mock()
        mgr = _make_call_manager_for_initiate(ari_mock=ari_mock, ami_mock=ami_mock)

        result = await mgr.initiate_call(
            agent_number=agent_number,
            target_number=target_number,
            trunk=trunk,
            caller_id=caller_id,
            caller_id_name=caller_id_name,
            agent_telegram_id=42,
        )

        # Call should succeed
        assert result["success"] is True, f"initiate_call failed: {result}"

        # Verify AMI send_action was called
        ami_mock.send_action.assert_awaited_once()

        # Get the action dict that was sent
        call_args = ami_mock.send_action.call_args
        action_dict = call_args[0][0] if call_args[0] else call_args[1].get("action", {})

        # Verify Context and Exten
        assert action_dict["Context"] == "ari-conference", (
            f"Expected Context='ari-conference', got {action_dict.get('Context')!r}"
        )
        assert action_dict["Exten"] == "start", (
            f"Expected Exten='start', got {action_dict.get('Exten')!r}"
        )
        assert action_dict["Priority"] == 1, (
            f"Expected Priority=1, got {action_dict.get('Priority')!r}"
        )

        # Verify channel variables are present
        variables = action_dict.get("Variable", [])
        var_dict = {}
        for v in variables:
            key, val = v.split("=", 1)
            var_dict[key] = val

        assert "CONF_ID" in var_dict, (
            f"CONF_ID variable missing from AMI Originate. Variables: {variables}"
        )
        assert "TARGET" in var_dict, (
            f"TARGET variable missing from AMI Originate. Variables: {variables}"
        )
        assert var_dict["TARGET"] == target_number, (
            f"TARGET should be {target_number!r}, got {var_dict['TARGET']!r}"
        )
        assert "CALLER_ID" in var_dict, (
            f"CALLER_ID variable missing from AMI Originate. Variables: {variables}"
        )
        assert "CALLER_ID_NAME" in var_dict, (
            f"CALLER_ID_NAME variable missing from AMI Originate. Variables: {variables}"
        )


# ---------------------------------------------------------------------------
# Property 2: Connected Call Flow Preservation
# When both agent and target are in the bridge, `_on_call_connected` is
# invoked with correct parameters (call status update, recording start,
# panel send).
# **Validates: Requirements 3.2, 3.5**
# ---------------------------------------------------------------------------


class TestConnectedCallFlowPreservation:
    """Preservation: When both agent and target channels are present in
    the bridge, `_on_call_connected` must be invoked, updating call
    status and triggering recording/panel delivery.
    """

    @given(
        conf_id=conf_id_st,
        target_number=phone_number_st,
        trunk=trunk_st,
        caller_id=phone_number_st,
        caller_id_name=caller_id_name_st,
        agent_channel_id=channel_id_st,
        target_channel_id=channel_id_st,
    )
    @settings(max_examples=50)
    @pytest.mark.asyncio
    async def test_on_call_connected_invoked_when_both_in_bridge(
        self,
        conf_id: str,
        target_number: str,
        trunk: str,
        caller_id: str,
        caller_id_name: str,
        agent_channel_id: str,
        target_channel_id: str,
    ):
        """**Validates: Requirements 3.2**

        When the target enters Stasis and both agent and target are in
        the bridge, _on_call_connected is invoked with the correct
        call_id and call_info.
        """
        assume(agent_channel_id != target_channel_id)

        mgr = _make_call_manager_with_state(
            conf_id, target_number, trunk, caller_id, caller_id_name
        )

        # Set up conference with agent already present
        conference = Conference(bridge_id=conf_id)
        conference.agent_channel = agent_channel_id
        conference.participants = [agent_channel_id]
        conference.status = "connecting"
        mgr.conference_manager.active_conferences[conf_id] = conference

        # Track _on_call_connected invocation
        mgr._on_call_connected = AsyncMock()

        # Simulate StasisStart for the TARGET channel
        event = {
            "channel": {
                "id": target_channel_id,
                "state": "Up",
                "channelvars": {},
            },
            "args": [conf_id, "target"],
        }

        await mgr._on_stasis_start(event)

        # After target joins, both are in bridge → _on_call_connected should fire
        mgr._on_call_connected.assert_awaited_once()

        # Verify it was called with correct parameters
        call_args = mgr._on_call_connected.call_args
        assert call_args[0][0] == conf_id, (
            f"_on_call_connected called with wrong call_id: {call_args[0][0]!r}"
        )
        call_info = call_args[0][1]
        assert call_info["target_number"] == target_number
        assert call_info["trunk"] == trunk


# ---------------------------------------------------------------------------
# Property 3: Normal End-of-Call Cleanup Preservation
# When both parties have left (conference empty), `cleanup_call` performs
# full cleanup — stops recording, persists CDR, removes call state,
# destroys bridge.
# **Validates: Requirements 3.3, 3.6**
# ---------------------------------------------------------------------------


class TestNormalCleanupPreservation:
    """Preservation: When both parties have left the conference (conference
    is empty), cleanup_call must be invoked and perform full cleanup.
    """

    @given(
        conf_id=conf_id_st,
        target_number=phone_number_st,
        trunk=trunk_st,
        agent_channel_id=channel_id_st,
        target_channel_id=channel_id_st,
    )
    @settings(max_examples=50)
    @pytest.mark.asyncio
    async def test_cleanup_called_when_conference_empty(
        self,
        conf_id: str,
        target_number: str,
        trunk: str,
        agent_channel_id: str,
        target_channel_id: str,
    ):
        """**Validates: Requirements 3.3**

        When both parties have left the conference (last party triggers
        StasisEnd and conference becomes empty), cleanup_call is invoked.
        """
        assume(agent_channel_id != target_channel_id)

        mgr = _make_call_manager_with_state(
            conf_id, target_number, trunk, "+15551234567", "Test"
        )

        # Set up conference with only the agent remaining (target already left)
        # When agent leaves, conference becomes empty → cleanup should fire
        conference = Conference(bridge_id=conf_id)
        conference.agent_channel = agent_channel_id
        conference.target_channel = None  # target already left
        conference.participants = [agent_channel_id]
        conference.status = "connecting"
        mgr.conference_manager.active_conferences[conf_id] = conference

        mgr.active_calls[conf_id]["agent_channel_id"] = agent_channel_id

        # Mock cleanup_call to track invocation
        mgr.cleanup_call = AsyncMock()

        # Simulate StasisEnd for the AGENT channel (last party leaves)
        event = {
            "channel": {"id": agent_channel_id},
        }

        await mgr._on_stasis_end(event)

        # cleanup_call SHOULD be called because conference is now empty
        mgr.cleanup_call.assert_awaited_once_with(conf_id), (
            f"cleanup_call must be invoked when the last party leaves "
            f"and the conference becomes empty."
        )


# ---------------------------------------------------------------------------
# Property 4: Unknown Channel StasisEnd Preservation
# Unknown channels triggering StasisEnd are handled gracefully without
# calling cleanup_call if conference still has participants.
# **Validates: Requirements 3.6**
# ---------------------------------------------------------------------------


class TestUnknownChannelStasisEndPreservation:
    """Preservation: When an unknown channel (not agent or target) triggers
    StasisEnd, it must be handled gracefully without calling cleanup_call
    if the conference still has participants.
    """

    @given(
        conf_id=conf_id_st,
        target_number=phone_number_st,
        trunk=trunk_st,
        agent_channel_id=channel_id_st,
        target_channel_id=channel_id_st,
        unknown_channel_id=channel_id_st,
    )
    @settings(max_examples=50)
    @pytest.mark.asyncio
    async def test_unknown_channel_stasis_end_no_cleanup(
        self,
        conf_id: str,
        target_number: str,
        trunk: str,
        agent_channel_id: str,
        target_channel_id: str,
        unknown_channel_id: str,
    ):
        """**Validates: Requirements 3.6**

        When an unknown channel (not matching agent or target) triggers
        StasisEnd, cleanup_call must NOT be invoked if the conference
        still has participants.
        """
        # Ensure all channel IDs are distinct
        assume(agent_channel_id != target_channel_id)
        assume(unknown_channel_id != agent_channel_id)
        assume(unknown_channel_id != target_channel_id)

        mgr = _make_call_manager_with_state(
            conf_id, target_number, trunk, "+15551234567", "Test"
        )

        # Set up conference with agent, target, and an unknown participant
        conference = Conference(bridge_id=conf_id)
        conference.agent_channel = agent_channel_id
        conference.target_channel = target_channel_id
        conference.participants = [agent_channel_id, target_channel_id, unknown_channel_id]
        conference.status = "active"
        mgr.conference_manager.active_conferences[conf_id] = conference

        mgr.active_calls[conf_id]["agent_channel_id"] = agent_channel_id
        mgr.active_calls[conf_id]["target_channel_id"] = target_channel_id

        # Mock cleanup_call to track invocation
        mgr.cleanup_call = AsyncMock()

        # Simulate StasisEnd for the UNKNOWN channel
        event = {
            "channel": {"id": unknown_channel_id},
        }

        await mgr._on_stasis_end(event)

        # cleanup_call should NOT be called because agent and target are
        # still in the conference
        mgr.cleanup_call.assert_not_awaited(), (
            f"cleanup_call must NOT be invoked when an unknown channel "
            f"leaves but agent and target are still in the conference. "
            f"Unknown channel: {unknown_channel_id}"
        )
