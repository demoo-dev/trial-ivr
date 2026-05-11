"""Bug condition exploration property tests for CallerID & AMI variable fixes.

Uses Hypothesis to verify the four bugs are resolved in the fixed codebase:
1. ARI CallerID Name Formatting — originate_call() formats as "Name" <+number>
2. AMI Variable as List — initiate_call() sends Variable as a Python list
3. CALLER_ID_NAME in Variables — initiate_call() includes CALLER_ID_NAME
4. Dialplan CALLERID Set — extensions_ari.conf sets CALLERID before Stasis

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 2.1, 2.2, 2.3, 2.4**
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict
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

# Non-empty text for caller ID names — includes commas, quotes, special chars
caller_id_name_st = st.text(
    alphabet=st.characters(
        whitelist_categories=("L", "N", "P", "S", "Z"),
        blacklist_characters="\x00",
    ),
    min_size=1,
    max_size=80,
).filter(lambda s: s.strip())

# Phone numbers in E.164-like format
phone_number_st = st.from_regex(r"\+1[2-9]\d{9}", fullmatch=True)

# Trunk names
trunk_st = st.sampled_from(["main-trunk", "red-trunk", "black-trunk"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_ari() -> ARIManager:
    """Create an ARIManager with test credentials and mocked HTTP."""
    ari = ARIManager(
        url="http://localhost:8088",
        username="testuser",
        password="testpass",
        app_name="test_app",
    )
    return ari


def _make_ami_mock() -> MagicMock:
    """Return a mock AMI manager whose send_action captures the action dict."""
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


def _make_conference_manager() -> MagicMock:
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


def _make_call_manager() -> CallManager:
    """Build a CallManager with mocked dependencies for testing."""
    ami = _make_ami_mock()
    ari = _make_ari_mock()
    cm = _make_conference_manager()
    fm = RouteFailoverManager()
    fm.configure_failover("main-trunk", ["red-trunk", "black-trunk"])
    ct = CallTracker()
    csm = CallStateManager()

    mgr = CallManager(
        ami_manager=ami,
        ari_manager=ari,
        conference_manager=cm,
        call_tracker=ct,
        call_state_manager=csm,
        failover_manager=fm,
    )
    return mgr


# ---------------------------------------------------------------------------
# Test 1 — ARI CallerID Name Formatting (Bug 1)
# Property 1: Bug Condition - CallerID Name Properly Formatted in ARI Originate
# **Validates: Requirements 2.1**
# ---------------------------------------------------------------------------


class TestARICallerIDNameFormatting:
    """For any originate_call() with both caller_id and caller_id_name non-empty,
    the callerId parameter must be formatted as '"<name>" <<number>>'."""

    @given(name=caller_id_name_st, number=phone_number_st)
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_caller_id_formatted_with_name_and_number(
        self, name: str, number: str
    ):
        """**Validates: Requirements 2.1**"""
        ari = _make_ari()
        # Mock _request to capture the params it receives
        captured_calls: list[Dict[str, Any]] = []

        async def mock_request(method, path, **kwargs):
            captured_calls.append({"method": method, "path": path, **kwargs})
            return {"id": "ch-new"}

        ari._request = mock_request

        await ari.originate_call(
            endpoint=f"PJSIP/{number}@main-trunk",
            caller_id=number,
            caller_id_name=name,
        )

        assert len(captured_calls) == 1
        call = captured_calls[0]
        params = call.get("params", {})

        assert "callerId" in params, (
            f"callerId should be present when both caller_id and "
            f"caller_id_name are provided"
        )

        caller_id_value = params["callerId"]
        expected = f'"{name}" <{number}>'
        assert caller_id_value == expected, (
            f"callerId should be '{expected}', got '{caller_id_value}'"
        )


# ---------------------------------------------------------------------------
# Test 2 — AMI Variable as List (Bug 2)
# Property 2: Bug Condition - AMI Variable Sent as List
# **Validates: Requirements 2.2**
# ---------------------------------------------------------------------------


class TestAMIVariableAsList:
    """For any initiate_call() with channel variables, the Variable field
    must be a Python list of 'KEY=VALUE' strings, NOT a comma-joined string."""

    @given(name=caller_id_name_st, number=phone_number_st, trunk=trunk_st)
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_variable_field_is_list(
        self, name: str, number: str, trunk: str
    ):
        """**Validates: Requirements 2.2**"""
        mgr = _make_call_manager()

        result = await mgr.initiate_call(
            agent_number="100",
            target_number=number,
            trunk=trunk,
            caller_id=number,
            caller_id_name=name,
            agent_telegram_id=42,
        )

        assert result["success"] is True

        # Inspect the AMI send_action call
        mgr.ami.send_action.assert_awaited_once()
        action_dict = mgr.ami.send_action.call_args[0][0]

        variable_field = action_dict.get("Variable")
        assert variable_field is not None, "Variable field must be present"
        assert isinstance(variable_field, list), (
            f"Variable field must be a list, got {type(variable_field).__name__}: "
            f"{variable_field!r}"
        )

        # Each element must be a "KEY=VALUE" string
        for item in variable_field:
            assert isinstance(item, str), (
                f"Each Variable item must be a string, got {type(item).__name__}"
            )
            assert "=" in item, (
                f"Each Variable item must contain '=', got: {item!r}"
            )


# ---------------------------------------------------------------------------
# Test 3 — CALLER_ID_NAME in Variables (Bug 3)
# Property 3: Bug Condition - CALLER_ID_NAME in Channel Variables
# **Validates: Requirements 2.3**
# ---------------------------------------------------------------------------


class TestCallerIDNameInVariables:
    """For any initiate_call() where caller_id_name is provided, the AMI
    Originate variables must include CALLER_ID_NAME."""

    @given(name=caller_id_name_st, number=phone_number_st, trunk=trunk_st)
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_caller_id_name_present_in_variables(
        self, name: str, number: str, trunk: str
    ):
        """**Validates: Requirements 2.3**"""
        mgr = _make_call_manager()

        result = await mgr.initiate_call(
            agent_number="100",
            target_number=number,
            trunk=trunk,
            caller_id=number,
            caller_id_name=name,
            agent_telegram_id=42,
        )

        assert result["success"] is True

        # Inspect the AMI send_action call
        mgr.ami.send_action.assert_awaited_once()
        action_dict = mgr.ami.send_action.call_args[0][0]

        variable_field = action_dict.get("Variable")
        assert variable_field is not None, "Variable field must be present"

        # Parse the list of "KEY=VALUE" strings into a dict
        var_dict = {}
        for item in variable_field:
            key, _, value = item.partition("=")
            var_dict[key] = value

        assert "CALLER_ID_NAME" in var_dict, (
            f"CALLER_ID_NAME must be present in AMI Originate variables. "
            f"Got keys: {list(var_dict.keys())}"
        )

        # The value should be non-empty (it's the display name)
        assert var_dict["CALLER_ID_NAME"], (
            "CALLER_ID_NAME value should be non-empty when caller_id_name "
            "is provided"
        )


# ---------------------------------------------------------------------------
# Test 4 — Dialplan CALLERID Set (Bug 4)
# Property 4: Bug Condition - Dialplan Explicit CALLERID Set
# **Validates: Requirements 2.4**
# ---------------------------------------------------------------------------


class TestDialplanCallerIDSet:
    """The [ari-conference] context in extensions_ari.conf must contain
    Set(CALLERID(num)=${CALLER_ID}) and Set(CALLERID(name)=${CALLER_ID_NAME})
    before Stasis()."""

    def _read_extensions_ari_conf(self) -> str:
        """Read the extensions_ari.conf file from the asterisk/ directory."""
        # Try the canonical location first
        conf_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "asterisk",
            "extensions_ari.conf",
        )
        if not os.path.exists(conf_path):
            # Fall back to root-level copy
            conf_path = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "extensions_ari.conf",
            )
        with open(conf_path, "r") as f:
            return f.read()

    def _extract_ari_conference_start(self, content: str) -> list[str]:
        """Extract the lines of the [ari-conference] start extension."""
        lines = content.splitlines()
        in_context = False
        start_lines: list[str] = []

        for line in lines:
            stripped = line.strip()
            # Detect context header
            if stripped == "[ari-conference]":
                in_context = True
                continue
            # Detect next context header — stop
            if in_context and stripped.startswith("[") and stripped.endswith("]"):
                break
            if in_context:
                start_lines.append(stripped)

        return start_lines

    def test_callerid_num_set_before_stasis(self):
        """**Validates: Requirements 2.4**"""
        content = self._read_extensions_ari_conf()
        context_lines = self._extract_ari_conference_start(content)

        # Find the line indices for Set(CALLERID(num)=...) and Stasis()
        callerid_num_idx = None
        stasis_idx = None

        for i, line in enumerate(context_lines):
            if "Set(CALLERID(num)=${CALLER_ID})" in line:
                callerid_num_idx = i
            if "Stasis(" in line:
                stasis_idx = i

        assert callerid_num_idx is not None, (
            "Set(CALLERID(num)=${CALLER_ID}) must be present in "
            "[ari-conference] context"
        )
        assert stasis_idx is not None, (
            "Stasis() must be present in [ari-conference] context"
        )
        assert callerid_num_idx < stasis_idx, (
            f"Set(CALLERID(num)=${{CALLER_ID}}) (line {callerid_num_idx}) "
            f"must appear before Stasis() (line {stasis_idx})"
        )

    def test_callerid_name_set_before_stasis(self):
        """**Validates: Requirements 2.4**"""
        content = self._read_extensions_ari_conf()
        context_lines = self._extract_ari_conference_start(content)

        # Find the line indices for Set(CALLERID(name)=...) and Stasis()
        callerid_name_idx = None
        stasis_idx = None

        for i, line in enumerate(context_lines):
            if "Set(CALLERID(name)=${CALLER_ID_NAME})" in line:
                callerid_name_idx = i
            if "Stasis(" in line:
                stasis_idx = i

        assert callerid_name_idx is not None, (
            "Set(CALLERID(name)=${CALLER_ID_NAME}) must be present in "
            "[ari-conference] context"
        )
        assert stasis_idx is not None, (
            "Stasis() must be present in [ari-conference] context"
        )
        assert callerid_name_idx < stasis_idx, (
            f"Set(CALLERID(name)=${{CALLER_ID_NAME}}) (line {callerid_name_idx}) "
            f"must appear before Stasis() (line {stasis_idx})"
        )

    @given(
        name=caller_id_name_st,
        number=phone_number_st,
    )
    @settings(max_examples=50)
    def test_callerid_set_lines_use_variable_syntax(
        self, name: str, number: str
    ):
        """Verify the Set() lines use ${VARIABLE} syntax that would resolve
        any generated caller ID name and number correctly.

        **Validates: Requirements 2.4**
        """
        content = self._read_extensions_ari_conf()
        context_lines = self._extract_ari_conference_start(content)

        # The Set lines must use ${CALLER_ID} and ${CALLER_ID_NAME} variables
        has_num_set = any(
            "Set(CALLERID(num)=${CALLER_ID})" in line
            for line in context_lines
        )
        has_name_set = any(
            "Set(CALLERID(name)=${CALLER_ID_NAME})" in line
            for line in context_lines
        )

        assert has_num_set, (
            "extensions_ari.conf [ari-conference] must contain "
            "Set(CALLERID(num)=${CALLER_ID})"
        )
        assert has_name_set, (
            "extensions_ari.conf [ari-conference] must contain "
            "Set(CALLERID(name)=${CALLER_ID_NAME})"
        )
