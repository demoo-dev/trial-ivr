"""Fix verification property tests for CallerID & AMI variable pipeline.

End-to-end tests that verify the complete fix pipeline works correctly
for all generated inputs. These extend the bug condition exploration tests
to confirm the four bugs are fully resolved.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4**
"""

from __future__ import annotations

import re
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bot.utils.ari_manager import ARIManager
from bot.commands.call_manager import CallManager
from bot.conference.manager import Conference, ConferenceManager
from bot.routing.failover_manager import RouteFailoverManager
from bot.tracking.call_state_manager import CallStateManager
from bot.tracking.call_tracker import CallTracker


# ---------------------------------------------------------------------------
# Strategies (reused from test_bug_condition_exploration.py)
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
# Helpers (reused from test_bug_condition_exploration.py)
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
# Test 1 — End-to-end CallerID Formatting
# For any generated caller_id + caller_id_name, verify originate_call()
# produces "Name" <+number> format.
# **Validates: Requirements 2.1**
# ---------------------------------------------------------------------------


class TestEndToEndCallerIDFormatting:
    """End-to-end verification that originate_call() always formats CallerID
    as '"Name" <+number>' when both caller_id and caller_id_name are provided."""

    @given(name=caller_id_name_st, number=phone_number_st)
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_originate_call_produces_quoted_name_angle_number(
        self, name: str, number: str
    ):
        """**Validates: Requirements 2.1**

        For any generated caller_id + caller_id_name, the ARI originate_call()
        must produce a callerId in the format: "Name" <+number>
        """
        ari = _make_ari()

        # Capture the params sent to _request
        captured: List[Dict[str, Any]] = []

        async def mock_request(method, path, **kwargs):
            captured.append({"method": method, "path": path, **kwargs})
            return {"id": "ch-test"}

        ari._request = mock_request

        await ari.originate_call(
            endpoint=f"PJSIP/{number}@main-trunk",
            caller_id=number,
            caller_id_name=name,
        )

        assert len(captured) == 1, "Expected exactly one ARI request"
        params = captured[0].get("params", {})

        # callerId must be present
        assert "callerId" in params, (
            "callerId must be present when both caller_id and caller_id_name are provided"
        )

        caller_id_value = params["callerId"]
        expected = f'"{name}" <{number}>'

        assert caller_id_value == expected, (
            f"Expected callerId='{expected}', got '{caller_id_value}'"
        )

        # Verify the format structurally: starts with quote, has angle brackets
        assert caller_id_value.startswith('"'), "callerId must start with a double quote"
        assert ">" in caller_id_value, "callerId must contain closing angle bracket"
        assert "<" in caller_id_value, "callerId must contain opening angle bracket"


# ---------------------------------------------------------------------------
# Test 2 — End-to-end AMI Variable + CALLER_ID_NAME
# For any generated inputs, verify initiate_call() sends Variable as a list
# AND includes CALLER_ID_NAME.
# **Validates: Requirements 2.2, 2.3**
# ---------------------------------------------------------------------------


class TestEndToEndAMIVariableAndCallerIDName:
    """End-to-end verification that initiate_call() sends Variable as a list
    of 'KEY=VALUE' strings AND includes CALLER_ID_NAME in the variables."""

    @given(name=caller_id_name_st, number=phone_number_st, trunk=trunk_st)
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_initiate_call_variable_is_list_with_caller_id_name(
        self, name: str, number: str, trunk: str
    ):
        """**Validates: Requirements 2.2, 2.3**

        For any generated inputs, the AMI Originate action must have:
        - Variable as a Python list of 'KEY=VALUE' strings
        - CALLER_ID_NAME present in the variables
        """
        mgr = _make_call_manager()

        result = await mgr.initiate_call(
            agent_number="100",
            target_number=number,
            trunk=trunk,
            caller_id=number,
            caller_id_name=name,
            agent_telegram_id=42,
        )

        assert result["success"] is True, f"Call initiation failed: {result.get('message')}"

        # Inspect the AMI send_action call
        mgr.ami.send_action.assert_awaited_once()
        action_dict = mgr.ami.send_action.call_args[0][0]

        # --- Verify Variable is a list ---
        variable_field = action_dict.get("Variable")
        assert variable_field is not None, "Variable field must be present in AMI action"
        assert isinstance(variable_field, list), (
            f"Variable must be a list, got {type(variable_field).__name__}: {variable_field!r}"
        )

        # Each element must be a "KEY=VALUE" string
        for item in variable_field:
            assert isinstance(item, str), (
                f"Each Variable item must be a string, got {type(item).__name__}"
            )
            assert "=" in item, f"Each Variable item must contain '=', got: {item!r}"

        # --- Verify CALLER_ID_NAME is present ---
        var_dict = {}
        for item in variable_field:
            key, _, value = item.partition("=")
            var_dict[key] = value

        assert "CALLER_ID_NAME" in var_dict, (
            f"CALLER_ID_NAME must be in AMI variables. Got keys: {list(var_dict.keys())}"
        )
        assert var_dict["CALLER_ID_NAME"], (
            "CALLER_ID_NAME value should be non-empty when caller_id_name is provided"
        )


# ---------------------------------------------------------------------------
# Test 3 — Full Call Initiation Flow
# Verify the complete initiate_call() flow: AMI Originate action has correct
# Callerid header format AND Variable as list AND CALLER_ID_NAME in variables
# — all in one test.
# **Validates: Requirements 2.1, 2.2, 2.3, 2.4**
# ---------------------------------------------------------------------------


class TestFullCallInitiationFlow:
    """End-to-end verification of the complete initiate_call() flow.

    Checks all three fix properties in a single test:
    1. Callerid header is formatted as '"Name" <+number>'
    2. Variable field is a Python list of 'KEY=VALUE' strings
    3. CALLER_ID_NAME is present in the Variable list
    """

    @given(name=caller_id_name_st, number=phone_number_st, trunk=trunk_st)
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_full_flow_callerid_and_variables_correct(
        self, name: str, number: str, trunk: str
    ):
        """**Validates: Requirements 2.1, 2.2, 2.3, 2.4**

        For any generated inputs, the complete initiate_call() flow must:
        - Set Callerid header as '"Name" <+number>'
        - Send Variable as a list of 'KEY=VALUE' strings
        - Include CALLER_ID_NAME in the Variable list
        """
        mgr = _make_call_manager()

        result = await mgr.initiate_call(
            agent_number="100",
            target_number=number,
            trunk=trunk,
            caller_id=number,
            caller_id_name=name,
            agent_telegram_id=42,
        )

        assert result["success"] is True, f"Call initiation failed: {result.get('message')}"

        # Inspect the AMI send_action call
        mgr.ami.send_action.assert_awaited_once()
        action_dict = mgr.ami.send_action.call_args[0][0]

        # ---- Property 1: Callerid header format ----
        callerid_header = action_dict.get("Callerid")
        assert callerid_header is not None, "Callerid header must be present in AMI action"

        # The Callerid header should be in the format: "DisplayName" <number>
        # The number may or may not have a + prefix depending on trunk formatting
        assert callerid_header.startswith('"'), (
            f"Callerid header must start with a double quote, got: {callerid_header!r}"
        )
        assert "<" in callerid_header and ">" in callerid_header, (
            f"Callerid header must contain angle brackets, got: {callerid_header!r}"
        )

        # Extract the name and number from the header
        match = re.match(r'^"(.+)"\s+<(.+)>$', callerid_header)
        assert match is not None, (
            f"Callerid header must match '\"Name\" <number>' format, got: {callerid_header!r}"
        )

        header_name = match.group(1)
        header_number = match.group(2)

        # The display name should be derived from caller_id_name (or fallback)
        assert header_name, "Display name in Callerid header must be non-empty"
        # The number should contain the phone number (possibly without + for some trunks)
        assert number.lstrip("+") in header_number.lstrip("+"), (
            f"Callerid number should contain the phone number. "
            f"Expected '{number}' in '{header_number}'"
        )

        # ---- Property 2: Variable as list ----
        variable_field = action_dict.get("Variable")
        assert variable_field is not None, "Variable field must be present"
        assert isinstance(variable_field, list), (
            f"Variable must be a list, got {type(variable_field).__name__}: {variable_field!r}"
        )

        for item in variable_field:
            assert isinstance(item, str), (
                f"Each Variable item must be a string, got {type(item).__name__}"
            )
            assert "=" in item, f"Each Variable item must contain '=', got: {item!r}"

        # ---- Property 3: CALLER_ID_NAME in variables ----
        var_dict = {}
        for item in variable_field:
            key, _, value = item.partition("=")
            var_dict[key] = value

        assert "CALLER_ID_NAME" in var_dict, (
            f"CALLER_ID_NAME must be in AMI variables. Got keys: {list(var_dict.keys())}"
        )
        assert var_dict["CALLER_ID_NAME"], (
            "CALLER_ID_NAME value must be non-empty when caller_id_name is provided"
        )

        # Also verify core variables are present (preservation)
        assert "CONF_ID" in var_dict, "CONF_ID must be in AMI variables"
        assert "TARGET" in var_dict, "TARGET must be in AMI variables"
        assert "CALLER_ID" in var_dict, "CALLER_ID must be in AMI variables"
