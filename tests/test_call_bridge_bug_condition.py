"""Bug condition exploration property tests for Call Bridge Audio Fixes.

Uses Hypothesis to verify the two primary bugs in the call bridge system:

Bug 1 — Target Origination Mode: For any target origination, `originate_call`
should be called with `context="ari-conference"` and `extension="join"` (NOT
with `app_args`). The unfixed code uses `app_args=f"{conf_id},target"` which
causes the target channel to exit Stasis immediately.

Bug 2 — Unconditional Cleanup: For any `StasisEnd` where one party departs
but the other remains, `cleanup_call` should NOT be invoked. The unfixed code
unconditionally calls `cleanup_call` when agent or target leaves.

**Validates: Requirements 1.1, 1.2, 2.1, 2.2**

EXPECTED OUTCOME: These tests FAIL on unfixed code — failure confirms bugs exist.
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

# Caller ID names
caller_id_name_st = st.text(
    alphabet=st.characters(
        whitelist_categories=("L", "N", "Z"),
        blacklist_characters="\x00\n\r",
    ),
    min_size=1,
    max_size=40,
).filter(lambda s: s.strip())

# Channel IDs
channel_id_st = st.text(
    alphabet=st.characters(whitelist_categories=("L", "N")),
    min_size=8,
    max_size=20,
).filter(lambda s: s.strip())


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


def _make_call_manager(
    conf_id: str,
    target_number: str,
    trunk: str,
    caller_id: str,
    caller_id_name: str,
) -> CallManager:
    """Build a CallManager with mocked dependencies and pre-populated call state."""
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
# Test 1 — Bug 1: Target Origination Mode
# Property: For any target origination, originate_call is called with
# context="ari-conference" and extension="join" (NOT with app_args)
# **Validates: Requirements 1.1, 2.1**
# ---------------------------------------------------------------------------


class TestTargetOriginationUsesDialplanContext:
    """Bug 1: When the agent enters Stasis and the target is originated,
    originate_call MUST be called with context='ari-conference' and
    extension='join', and MUST NOT be called with app_args.

    On UNFIXED code, this test is EXPECTED TO FAIL because the current
    implementation uses app_args=f"{conf_id},target" without context/extension.
    """

    @given(
        conf_id=conf_id_st,
        target_number=phone_number_st,
        trunk=trunk_st,
        caller_id=phone_number_st,
        caller_id_name=caller_id_name_st,
        agent_channel_id=channel_id_st,
    )
    @settings(max_examples=50)
    @pytest.mark.asyncio
    async def test_originate_call_uses_context_and_extension(
        self,
        conf_id: str,
        target_number: str,
        trunk: str,
        caller_id: str,
        caller_id_name: str,
        agent_channel_id: str,
    ):
        """**Validates: Requirements 2.1**

        For any target origination triggered by agent StasisStart,
        originate_call must be called with context="ari-conference"
        and extension="join".
        """
        mgr = _make_call_manager(conf_id, target_number, trunk, caller_id, caller_id_name)

        # Create conference in the conference manager
        conference = Conference(bridge_id=conf_id)
        mgr.conference_manager.active_conferences[conf_id] = conference

        # Simulate StasisStart event for the agent channel
        event = {
            "channel": {"id": agent_channel_id, "channelvars": {}},
            "args": [conf_id, "agent"],
        }

        await mgr._on_stasis_start(event)

        # Assert originate_call was called
        mgr.ari.originate_call.assert_awaited_once()

        # Get the call kwargs
        call_kwargs = mgr.ari.originate_call.call_args

        # Check that context and extension are passed
        # They can be in args or kwargs
        _, kwargs = call_kwargs

        assert kwargs.get("context") == "ari-conference", (
            f"originate_call must be called with context='ari-conference', "
            f"got context={kwargs.get('context')!r}. "
            f"Full kwargs: {kwargs}"
        )
        assert kwargs.get("extension") == "join", (
            f"originate_call must be called with extension='join', "
            f"got extension={kwargs.get('extension')!r}. "
            f"Full kwargs: {kwargs}"
        )

    @given(
        conf_id=conf_id_st,
        target_number=phone_number_st,
        trunk=trunk_st,
        caller_id=phone_number_st,
        caller_id_name=caller_id_name_st,
        agent_channel_id=channel_id_st,
    )
    @settings(max_examples=50)
    @pytest.mark.asyncio
    async def test_originate_call_does_not_use_app_args(
        self,
        conf_id: str,
        target_number: str,
        trunk: str,
        caller_id: str,
        caller_id_name: str,
        agent_channel_id: str,
    ):
        """**Validates: Requirements 2.1**

        For any target origination triggered by agent StasisStart,
        originate_call must NOT be called with app_args parameter.
        """
        mgr = _make_call_manager(conf_id, target_number, trunk, caller_id, caller_id_name)

        # Create conference in the conference manager
        conference = Conference(bridge_id=conf_id)
        mgr.conference_manager.active_conferences[conf_id] = conference

        # Simulate StasisStart event for the agent channel
        event = {
            "channel": {"id": agent_channel_id, "channelvars": {}},
            "args": [conf_id, "agent"],
        }

        await mgr._on_stasis_start(event)

        # Assert originate_call was called
        mgr.ari.originate_call.assert_awaited_once()

        # Get the call kwargs
        _, kwargs = mgr.ari.originate_call.call_args

        # app_args should NOT be present (or should be None/empty)
        app_args_value = kwargs.get("app_args")
        assert app_args_value is None or app_args_value == "", (
            f"originate_call must NOT be called with app_args for target "
            f"origination. Got app_args={app_args_value!r}. "
            f"Bug: target is originated via app+appArgs mode instead of "
            f"dialplan context, causing immediate StasisEnd."
        )


# ---------------------------------------------------------------------------
# Test 2 — Bug 2: Unconditional Cleanup on Single-Channel Departure
# Property: For any StasisEnd where one party departs but the other remains,
# cleanup_call should NOT be invoked
# **Validates: Requirements 1.2, 2.2**
# ---------------------------------------------------------------------------


class TestConditionalCleanupOnChannelDeparture:
    """Bug 2: When one party (agent or target) leaves the conference but
    the other party is still present, cleanup_call MUST NOT be invoked.

    On UNFIXED code, this test is EXPECTED TO FAIL because the current
    implementation unconditionally calls cleanup_call when agent or target
    triggers StasisEnd.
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
    async def test_target_departure_does_not_cleanup_when_agent_present(
        self,
        conf_id: str,
        target_number: str,
        trunk: str,
        agent_channel_id: str,
        target_channel_id: str,
    ):
        """**Validates: Requirements 2.2**

        When the target channel triggers StasisEnd but the agent is still
        in the bridge, cleanup_call must NOT be invoked.
        """
        # Ensure distinct channel IDs
        assume(agent_channel_id != target_channel_id)

        mgr = _make_call_manager(conf_id, target_number, trunk, "+15551234567", "Test")

        # Set up conference state with both agent and target present
        conference = Conference(bridge_id=conf_id)
        conference.agent_channel = agent_channel_id
        conference.target_channel = target_channel_id
        conference.participants = [agent_channel_id, target_channel_id]
        conference.status = "active"
        mgr.conference_manager.active_conferences[conf_id] = conference

        # Also set channel IDs in active_calls
        mgr.active_calls[conf_id]["agent_channel_id"] = agent_channel_id
        mgr.active_calls[conf_id]["target_channel_id"] = target_channel_id

        # Mock cleanup_call to track if it's called
        mgr.cleanup_call = AsyncMock()

        # Simulate StasisEnd for the TARGET channel (target departs)
        event = {
            "channel": {"id": target_channel_id},
        }

        await mgr._on_stasis_end(event)

        # cleanup_call should NOT be called because agent is still present
        mgr.cleanup_call.assert_not_awaited(), (
            f"cleanup_call must NOT be invoked when only the target departed "
            f"but the agent (channel {agent_channel_id}) is still in the bridge. "
            f"Bug: unconditional cleanup tears down the entire call on single "
            f"channel departure."
        )

    @given(
        conf_id=conf_id_st,
        target_number=phone_number_st,
        trunk=trunk_st,
        agent_channel_id=channel_id_st,
        target_channel_id=channel_id_st,
    )
    @settings(max_examples=50)
    @pytest.mark.asyncio
    async def test_agent_departure_does_not_cleanup_when_target_present(
        self,
        conf_id: str,
        target_number: str,
        trunk: str,
        agent_channel_id: str,
        target_channel_id: str,
    ):
        """**Validates: Requirements 2.2**

        When the agent channel triggers StasisEnd but the target is still
        in the bridge, cleanup_call must NOT be invoked.
        """
        # Ensure distinct channel IDs
        assume(agent_channel_id != target_channel_id)

        mgr = _make_call_manager(conf_id, target_number, trunk, "+15551234567", "Test")

        # Set up conference state with both agent and target present
        conference = Conference(bridge_id=conf_id)
        conference.agent_channel = agent_channel_id
        conference.target_channel = target_channel_id
        conference.participants = [agent_channel_id, target_channel_id]
        conference.status = "active"
        mgr.conference_manager.active_conferences[conf_id] = conference

        # Also set channel IDs in active_calls
        mgr.active_calls[conf_id]["agent_channel_id"] = agent_channel_id
        mgr.active_calls[conf_id]["target_channel_id"] = target_channel_id

        # Mock cleanup_call to track if it's called
        mgr.cleanup_call = AsyncMock()

        # Simulate StasisEnd for the AGENT channel (agent departs)
        event = {
            "channel": {"id": agent_channel_id},
        }

        await mgr._on_stasis_end(event)

        # cleanup_call should NOT be called because target is still present
        mgr.cleanup_call.assert_not_awaited(), (
            f"cleanup_call must NOT be invoked when only the agent departed "
            f"but the target (channel {target_channel_id}) is still in the bridge. "
            f"Bug: unconditional cleanup tears down the entire call on single "
            f"channel departure."
        )
