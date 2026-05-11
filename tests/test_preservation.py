"""Preservation property tests — verify non-CallerID behavior is unchanged.

These tests confirm that the CallerID/AMI variable bugfixes do NOT alter
any existing behavior for inputs that are outside the bug condition scope.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6**
"""

from __future__ import annotations

import os
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bot.utils.ari_manager import ARIManager
from bot.commands.call_manager import CallManager
from bot.conference.manager import Conference, ConferenceManager
from bot.routing.failover_manager import RouteFailoverManager
from bot.tracking.call_state_manager import CallStateManager
from bot.tracking.call_tracker import CallTracker
from bot.telephony.dtmf_handler import DTMFHandler
from bot.telephony.transfer_manager import TransferManager
from bot.telephony.whisper_manager import WhisperManager


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

phone_number_st = st.from_regex(r"\+1[2-9]\d{9}", fullmatch=True)
trunk_st = st.sampled_from(["main-trunk", "red-trunk", "black-trunk"])


# ---------------------------------------------------------------------------
# Helpers (reused patterns from test_bug_condition_exploration.py)
# ---------------------------------------------------------------------------


def _make_ari() -> ARIManager:
    """Create an ARIManager with test credentials and mocked HTTP."""
    return ARIManager(
        url="http://localhost:8088",
        username="testuser",
        password="testpass",
        app_name="test_app",
    )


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
    ari.remove_channel_from_bridge = AsyncMock(return_value=True)
    ari.destroy_bridge = AsyncMock(return_value=True)
    ari.hangup_channel = AsyncMock(return_value=True)
    ari.play_media = AsyncMock(return_value={"id": "playback-1"})
    ari.stop_playback = AsyncMock(return_value=True)
    ari.mute_channel = AsyncMock(return_value=True)
    ari.unmute_channel = AsyncMock(return_value=True)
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
# Test 1 — Bare Number CallerID (Preservation of Req 3.1)
# ---------------------------------------------------------------------------


class TestBareNumberCallerID:
    """For originate_call() with caller_id but empty/None caller_id_name,
    assert callerId is set to the bare number only.

    **Validates: Requirements 3.1**
    """

    @given(number=phone_number_st)
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_bare_number_with_empty_name(self, number: str):
        """When caller_id_name is empty string, callerId = bare number.

        **Validates: Requirements 3.1**
        """
        ari = _make_ari()
        captured: list[Dict[str, Any]] = []

        async def mock_request(method, path, **kwargs):
            captured.append({"method": method, "path": path, **kwargs})
            return {"id": "ch-new"}

        ari._request = mock_request

        await ari.originate_call(
            endpoint=f"PJSIP/{number}@main-trunk",
            caller_id=number,
            caller_id_name="",
        )

        assert len(captured) == 1
        params = captured[0].get("params", {})
        assert "callerId" in params, "callerId should be present"
        assert params["callerId"] == number, (
            f"callerId should be bare number '{number}', "
            f"got '{params['callerId']}'"
        )

    @given(number=phone_number_st)
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_bare_number_with_none_name(self, number: str):
        """When caller_id_name is None (default), callerId = bare number.

        **Validates: Requirements 3.1**
        """
        ari = _make_ari()
        captured: list[Dict[str, Any]] = []

        async def mock_request(method, path, **kwargs):
            captured.append({"method": method, "path": path, **kwargs})
            return {"id": "ch-new"}

        ari._request = mock_request

        await ari.originate_call(
            endpoint=f"PJSIP/{number}@main-trunk",
            caller_id=number,
            # caller_id_name defaults to None
        )

        assert len(captured) == 1
        params = captured[0].get("params", {})
        assert "callerId" in params, "callerId should be present"
        assert params["callerId"] == number, (
            f"callerId should be bare number '{number}', "
            f"got '{params['callerId']}'"
        )


# ---------------------------------------------------------------------------
# Test 2 — No CallerID (Preservation of Req 3.2)
# ---------------------------------------------------------------------------


class TestNoCallerID:
    """For originate_call() without caller_id, assert callerId is NOT
    in the request params.

    **Validates: Requirements 3.2**
    """

    @given(number=phone_number_st)
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_no_caller_id_omits_field(self, number: str):
        """When caller_id is None, callerId must not appear in params.

        **Validates: Requirements 3.2**
        """
        ari = _make_ari()
        captured: list[Dict[str, Any]] = []

        async def mock_request(method, path, **kwargs):
            captured.append({"method": method, "path": path, **kwargs})
            return {"id": "ch-new"}

        ari._request = mock_request

        await ari.originate_call(
            endpoint=f"PJSIP/{number}@main-trunk",
            # caller_id defaults to None
        )

        assert len(captured) == 1
        params = captured[0].get("params", {})
        assert "callerId" not in params, (
            f"callerId should NOT be in params when caller_id is None, "
            f"but found: {params.get('callerId')!r}"
        )


# ---------------------------------------------------------------------------
# Test 3 — Core Variables Preserved (Preservation of Req 3.3)
# ---------------------------------------------------------------------------


class TestCoreVariablesPreserved:
    """For initiate_call(), assert CONF_ID, TARGET, and CALLER_ID are
    always present in channel variables.

    **Validates: Requirements 3.3**
    """

    @given(number=phone_number_st, trunk=trunk_st)
    @settings(max_examples=100)
    @pytest.mark.asyncio
    async def test_core_variables_always_present(
        self, number: str, trunk: str
    ):
        """CONF_ID, TARGET, CALLER_ID must always be in AMI variables.

        **Validates: Requirements 3.3**
        """
        mgr = _make_call_manager()

        result = await mgr.initiate_call(
            agent_number="100",
            target_number=number,
            trunk=trunk,
            caller_id=number,
            caller_id_name="",
            agent_telegram_id=42,
        )

        assert result["success"] is True

        mgr.ami.send_action.assert_awaited_once()
        action_dict = mgr.ami.send_action.call_args[0][0]
        variable_field = action_dict.get("Variable")

        assert variable_field is not None, "Variable field must be present"
        assert isinstance(variable_field, list), (
            f"Variable field must be a list, got {type(variable_field).__name__}"
        )

        # Parse list of "KEY=VALUE" strings into a dict
        var_dict = {}
        for item in variable_field:
            key, _, value = item.partition("=")
            var_dict[key] = value

        assert "CONF_ID" in var_dict, (
            f"CONF_ID must be in variables. Got keys: {list(var_dict.keys())}"
        )
        assert "TARGET" in var_dict, (
            f"TARGET must be in variables. Got keys: {list(var_dict.keys())}"
        )
        assert "CALLER_ID" in var_dict, (
            f"CALLER_ID must be in variables. Got keys: {list(var_dict.keys())}"
        )

        # Verify TARGET matches the target number
        assert var_dict["TARGET"] == number, (
            f"TARGET should be '{number}', got '{var_dict['TARGET']}'"
        )


# ---------------------------------------------------------------------------
# Test 4 — Other Dialplan Contexts Unchanged (Preservation of Req 3.4)
# ---------------------------------------------------------------------------


class TestOtherDialplanContextsUnchanged:
    """Assert [ari-ivr], [ari-press1], [ari-ivr-bridge] contexts in
    extensions_ari.conf contain Stasis() calls with expected arguments.

    **Validates: Requirements 3.4**
    """

    def _read_extensions_ari_conf(self) -> str:
        """Read the extensions_ari.conf file."""
        conf_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "asterisk",
            "extensions_ari.conf",
        )
        if not os.path.exists(conf_path):
            conf_path = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "extensions_ari.conf",
            )
        with open(conf_path, "r") as f:
            return f.read()

    def _extract_context(self, content: str, context_name: str) -> list[str]:
        """Extract lines belonging to a specific dialplan context."""
        lines = content.splitlines()
        in_context = False
        context_lines: list[str] = []

        for line in lines:
            stripped = line.strip()
            if stripped == f"[{context_name}]":
                in_context = True
                continue
            if in_context and stripped.startswith("[") and stripped.endswith("]"):
                break
            if in_context:
                context_lines.append(stripped)

        return context_lines

    def test_ari_ivr_context_has_stasis_with_ivr_arg(self):
        """[ari-ivr] must contain Stasis(trial_ccaas,...,ivr).

        **Validates: Requirements 3.4**
        """
        content = self._read_extensions_ari_conf()
        context_lines = self._extract_context(content, "ari-ivr")

        has_stasis_ivr = any(
            "Stasis(trial_ccaas,${CAMPAIGN_ID},ivr)" in line
            for line in context_lines
        )
        assert has_stasis_ivr, (
            "[ari-ivr] must contain Stasis(trial_ccaas,${CAMPAIGN_ID},ivr)"
        )

    def test_ari_press1_context_has_stasis_with_press1_arg(self):
        """[ari-press1] must contain Stasis(trial_ccaas,...,press1).

        **Validates: Requirements 3.4**
        """
        content = self._read_extensions_ari_conf()
        context_lines = self._extract_context(content, "ari-press1")

        has_stasis_press1 = any(
            "Stasis(trial_ccaas,${CAMPAIGN_ID},press1)" in line
            for line in context_lines
        )
        assert has_stasis_press1, (
            "[ari-press1] must contain Stasis(trial_ccaas,${CAMPAIGN_ID},press1)"
        )

    def test_ari_ivr_bridge_context_has_stasis_with_ivr_bridge_arg(self):
        """[ari-ivr-bridge] must contain Stasis(trial_ccaas,...,ivr_bridge).

        **Validates: Requirements 3.4**
        """
        content = self._read_extensions_ari_conf()
        context_lines = self._extract_context(content, "ari-ivr-bridge")

        has_stasis_ivr_bridge = any(
            "Stasis(trial_ccaas,${IVR_CALL_ID},ivr_bridge)" in line
            for line in context_lines
        )
        assert has_stasis_ivr_bridge, (
            "[ari-ivr-bridge] must contain "
            "Stasis(trial_ccaas,${IVR_CALL_ID},ivr_bridge)"
        )

    def test_ari_ivr_bridge_agent_extension_present(self):
        """[ari-ivr-bridge] must have agent extension with ivr_bridge_agent.

        **Validates: Requirements 3.4**
        """
        content = self._read_extensions_ari_conf()
        context_lines = self._extract_context(content, "ari-ivr-bridge")

        has_agent_stasis = any(
            "Stasis(trial_ccaas,${IVR_CALL_ID},ivr_bridge_agent)" in line
            for line in context_lines
        )
        assert has_agent_stasis, (
            "[ari-ivr-bridge] must contain "
            "Stasis(trial_ccaas,${IVR_CALL_ID},ivr_bridge_agent)"
        )


# ---------------------------------------------------------------------------
# Test 5 — Conference/Bridge/DTMF/Transfer Operations (Preservation of Req 3.5)
# ---------------------------------------------------------------------------


class TestConferenceBridgeDTMFTransferOperations:
    """Verify ConferenceManager, DTMFHandler, TransferManager, and
    IVRBridgeController instantiate and operate correctly with mocked
    dependencies.

    **Validates: Requirements 3.5**
    """

    @pytest.mark.asyncio
    async def test_conference_manager_create_and_add(self):
        """ConferenceManager can create a conference and add participants.

        **Validates: Requirements 3.5**
        """
        ari = _make_ari_mock()
        cm = ConferenceManager(ari)

        conference = await cm.create_conference("agent-100")
        assert conference is not None
        assert conference.bridge_id is not None
        assert conference.status == "initializing"

        # Add agent participant
        added = await cm.add_participant(
            conference.bridge_id, "chan-agent-1", "agent"
        )
        assert added is True
        assert conference.agent_channel == "chan-agent-1"
        assert "chan-agent-1" in conference.participants

    @pytest.mark.asyncio
    async def test_conference_manager_remove_participant(self):
        """ConferenceManager can remove a participant from a conference.

        **Validates: Requirements 3.5**
        """
        ari = _make_ari_mock()
        cm = ConferenceManager(ari)

        conference = await cm.create_conference("agent-100")
        assert conference is not None

        await cm.add_participant(conference.bridge_id, "chan-agent-1", "agent")
        await cm.add_participant(conference.bridge_id, "chan-target-1", "target")

        removed = await cm.remove_participant(
            conference.bridge_id, "chan-target-1"
        )
        assert removed is True
        assert conference.target_channel is None
        assert "chan-target-1" not in conference.participants

    def test_dtmf_handler_instantiation_and_registration(self):
        """DTMFHandler registers for ChannelDtmfReceived on init.

        **Validates: Requirements 3.5**
        """
        ari = _make_ari_mock()
        handler = DTMFHandler(ari)

        ari.register_event_handler.assert_called_with(
            "ChannelDtmfReceived", handler.on_dtmf_received
        )

    def test_dtmf_handler_callback_management(self):
        """DTMFHandler can register and unregister callbacks.

        **Validates: Requirements 3.5**
        """
        ari = _make_ari_mock()
        handler = DTMFHandler(ari)

        async def my_callback(digit: str, channel_id: str) -> None:
            pass

        handler.register_callback("chan-1", my_callback)
        assert "chan-1" in handler._callbacks

        handler.unregister_callback("chan-1")
        assert "chan-1" not in handler._callbacks

    @pytest.mark.asyncio
    async def test_transfer_manager_instantiation(self):
        """TransferManager instantiates with mocked dependencies.

        **Validates: Requirements 3.5**
        """
        ari = _make_ari_mock()
        cm_mock = _make_conference_manager()
        ct = CallTracker()
        csm = CallStateManager()
        wm = WhisperManager(ari)

        tm = TransferManager(
            ari_manager=ari,
            conference_manager=cm_mock,
            call_tracker=ct,
            call_state_manager=csm,
            whisper_manager=wm,
        )

        assert tm._ari is ari
        assert tm._conference is cm_mock
        assert tm._tracker is ct
        assert tm._call_state is csm
        assert tm._whisper is wm

    @pytest.mark.asyncio
    async def test_ivr_bridge_controller_instantiation(self):
        """IVRBridgeController instantiates with mocked dependencies.

        **Validates: Requirements 3.5**
        """
        from bot.telephony.ivr_engine import IVREngine
        from bot.telephony.ivr_bridge_controller import IVRBridgeController

        ari = _make_ari_mock()
        dtmf = DTMFHandler(ari)
        ivr_engine = IVREngine(ari, dtmf)
        cm_mock = _make_conference_manager()
        ct = CallTracker()
        wm = WhisperManager(ari)

        controller = IVRBridgeController(
            ari_manager=ari,
            ivr_engine=ivr_engine,
            dtmf_handler=dtmf,
            conference_manager=cm_mock,
            call_tracker=ct,
            whisper_manager=wm,
        )

        assert controller._ari is ari
        assert controller._ivr is ivr_engine
        assert controller._dtmf is dtmf
        assert controller._conference is cm_mock
        assert controller._tracker is ct
        assert controller._whisper is wm
