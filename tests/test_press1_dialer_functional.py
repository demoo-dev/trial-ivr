"""Press 1 Dialer functional tests.

Validates:
1. Campaign creation — start_campaign() transitions state from IDLE to RUNNING
2. IVR menu definition — digit "1" mapped to transfer_to_agent action
3. Lead dialing — _dial_lead() originates call via ARI with correct params
4. Press-1 detection — IVR TRANSFER_TO_AGENT triggers _bridge_to_agent()
5. DTMF press-1 simulation — ChannelDtmfReceived dispatches callback
6. Campaign lifecycle — start → pause → stop state transitions
7. Concurrency controls — max_concurrent clamped to [1, 50], semaphore created

Requirements: 3.4, 3.5
"""

from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet

import bot.encryption as encryption_module
from bot.database import init_db, dispose, get_session
from bot.models import Campaign, Lead
from bot.dialer.press1_dialer import (
    CampaignState,
    Press1Dialer,
    DEFAULT_MAX_CONCURRENT,
    MAX_CONCURRENT_LIMIT,
)
from bot.telephony.ivr_engine import (
    IVRAction,
    IVREngine,
    IVRMenuStep,
    IVROutcome,
    IVRResult,
)
from bot.telephony.dtmf_handler import DTMFHandler
from bot.utils.ari_manager import ARIManager
from bot.conference.manager import ConferenceManager
from bot.dialer.lead_manager import LeadManager


# ---------------------------------------------------------------------------
# Encryption / DB fixtures (same pattern as test_architecture.py)
# ---------------------------------------------------------------------------

_FERNET_KEY = Fernet.generate_key().decode()
_FILE_KEY_HEX = os.urandom(32).hex()


@pytest_asyncio.fixture
async def db():
    """Initialise in-memory DB and encryption, tear down after test."""
    encryption_module._fernet = None
    encryption_module._file_key = None
    encryption_module.init_encryption(_FERNET_KEY, _FILE_KEY_HEX)
    await init_db("sqlite+aiosqlite:///:memory:")
    yield
    await dispose()
    encryption_module._fernet = None
    encryption_module._file_key = None


@pytest_asyncio.fixture
async def campaign_id(db) -> int:
    """Create a campaign and return its id."""
    async with get_session() as session:
        campaign = Campaign(
            name="Press1 Test Campaign",
            status="idle",
            trunk="main",
            caller_id="+18005551234",
            created_by=12345,
        )
        session.add(campaign)
        await session.commit()
        return campaign.id


@pytest_asyncio.fixture
async def campaign_with_leads(campaign_id) -> int:
    """Create a campaign with some leads and return the campaign id."""
    mgr = LeadManager()
    csv_content = (
        "phone_number,name\n"
        "+12025551234,Alice\n"
        "+442071234567,Bob\n"
        "+33123456789,Carol\n"
    )
    await mgr.import_csv(campaign_id, csv_content)
    return campaign_id


# ---------------------------------------------------------------------------
# Helper: build a Press1Dialer with mocked dependencies
# ---------------------------------------------------------------------------

def _make_dialer(
    ari: ARIManager | None = None,
    ivr: IVREngine | None = None,
    lead_mgr: LeadManager | None = None,
    conf_mgr: ConferenceManager | None = None,
    agents: list[str] | None = None,
) -> Press1Dialer:
    """Build a Press1Dialer with mocked or real dependencies."""
    if ari is None:
        ari = MagicMock(spec=ARIManager)
        ari.register_event_handler = MagicMock()
        ari.originate_call = AsyncMock(return_value="chan-001")
        ari.create_bridge = AsyncMock(return_value={"id": "bridge-001"})
        ari.add_channel_to_bridge = AsyncMock(return_value=True)
        ari.destroy_bridge = AsyncMock(return_value=True)
        ari.hangup_channel = AsyncMock(return_value=True)
        ari.play_media = AsyncMock(return_value={"id": "playback-001"})

    if ivr is None:
        dtmf = MagicMock(spec=DTMFHandler)
        ivr = IVREngine(ari, dtmf)

    if lead_mgr is None:
        lead_mgr = LeadManager()

    if conf_mgr is None:
        conf_mgr = MagicMock(spec=ConferenceManager)

    return Press1Dialer(
        ivr_engine=ivr,
        ari_manager=ari,
        lead_manager=lead_mgr,
        conference_manager=conf_mgr,
        available_agents=agents or ["PJSIP/1001"],
    )


# ---------------------------------------------------------------------------
# 1. Campaign creation — state transitions from IDLE to RUNNING
# ---------------------------------------------------------------------------

class TestCampaignCreation:
    @pytest.mark.asyncio
    async def test_start_campaign_transitions_to_running(self, db):
        """start_campaign() should create a CampaignContext and set state to RUNNING."""
        dialer = _make_dialer()

        assert dialer.get_campaign_state(1) is None  # not yet known

        await dialer.start_campaign(
            campaign_id=1,
            trunk="main",
            caller_id="+18005551234",
        )

        state = dialer.get_campaign_state(1)
        assert state == CampaignState.RUNNING

        # Cleanup: stop the campaign to cancel the background task
        await dialer.stop_campaign(1)

    @pytest.mark.asyncio
    async def test_start_campaign_creates_context(self, db):
        """start_campaign() should store a CampaignContext with correct fields."""
        dialer = _make_dialer()

        await dialer.start_campaign(
            campaign_id=42,
            trunk="sip-trunk",
            caller_id="+15551234567",
        )

        ctx = dialer._campaigns.get(42)
        assert ctx is not None
        assert ctx.campaign_id == 42
        assert ctx.trunk == "sip-trunk"
        assert ctx.caller_id == "+15551234567"
        assert ctx.state == CampaignState.RUNNING

        await dialer.stop_campaign(42)


# ---------------------------------------------------------------------------
# 2. IVR menu definition — digit "1" mapped to transfer_to_agent
# ---------------------------------------------------------------------------

class TestIVRMenuDefinition:
    @pytest.mark.asyncio
    async def test_defines_ivr_menu_with_press1(self, db):
        """start_campaign() should define an IVR menu with digit '1' → transfer_to_agent."""
        ari = MagicMock(spec=ARIManager)
        ari.register_event_handler = MagicMock()
        ari.originate_call = AsyncMock(return_value=None)
        ari.hangup_channel = AsyncMock(return_value=True)
        ari.destroy_bridge = AsyncMock(return_value=True)

        dtmf = MagicMock(spec=DTMFHandler)
        ivr = IVREngine(ari, dtmf)
        dialer = _make_dialer(ari=ari, ivr=ivr)

        await dialer.start_campaign(
            campaign_id=10,
            trunk="main",
            caller_id="+18005551234",
        )

        menu_id = "press1_campaign_10"
        assert menu_id in ivr._menus

        steps = ivr._menus[menu_id]
        assert len(steps) == 1

        step = steps[0]
        assert "1" in step.valid_digits
        action = step.valid_digits["1"]
        assert action.action_type == "transfer_to_agent"

        await dialer.stop_campaign(10)

    @pytest.mark.asyncio
    async def test_ivr_menu_has_audio_and_timeout(self, db):
        """The IVR menu step should have an audio file and timeout configured."""
        ari = MagicMock(spec=ARIManager)
        ari.register_event_handler = MagicMock()
        ari.originate_call = AsyncMock(return_value=None)
        ari.hangup_channel = AsyncMock(return_value=True)
        ari.destroy_bridge = AsyncMock(return_value=True)

        dtmf = MagicMock(spec=DTMFHandler)
        ivr = IVREngine(ari, dtmf)
        dialer = _make_dialer(ari=ari, ivr=ivr)

        await dialer.start_campaign(
            campaign_id=11,
            trunk="main",
            caller_id="+18005551234",
        )

        step = ivr._menus["press1_campaign_11"][0]
        assert step.audio_file == "sound:campaign-prompt"
        assert step.timeout_seconds > 0
        assert step.max_retries >= 0

        await dialer.stop_campaign(11)


# ---------------------------------------------------------------------------
# 3. Lead dialing — _dial_lead() originates call with correct params
# ---------------------------------------------------------------------------

class TestLeadDialing:
    @pytest.mark.asyncio
    async def test_dial_lead_originates_call(self, campaign_with_leads):
        """_dial_lead() should call ari.originate_call with correct endpoint, context, and variables."""
        cid = campaign_with_leads

        ari = MagicMock(spec=ARIManager)
        ari.register_event_handler = MagicMock()
        # Return a channel ID on originate
        ari.originate_call = AsyncMock(return_value="chan-lead-001")
        ari.create_bridge = AsyncMock(return_value={"id": "bridge-001"})
        ari.add_channel_to_bridge = AsyncMock(return_value=True)
        ari.destroy_bridge = AsyncMock(return_value=True)
        ari.hangup_channel = AsyncMock(return_value=True)
        ari.play_media = AsyncMock(return_value={"id": "pb-001"})

        dtmf = MagicMock(spec=DTMFHandler)
        ivr = IVREngine(ari, dtmf)
        # Mock start_ivr to return TIMEOUT so _dial_lead completes quickly
        ivr.start_ivr = AsyncMock(
            return_value=IVRResult(
                outcome=IVROutcome.TIMEOUT,
                digit_pressed=None,
                channel_id="chan-lead-001",
            )
        )

        lead_mgr = LeadManager()
        dialer = _make_dialer(ari=ari, ivr=ivr, lead_mgr=lead_mgr)

        # Build a CampaignContext manually (don't start the loop)
        from bot.dialer.press1_dialer import CampaignContext
        ctx = CampaignContext(
            campaign_id=cid,
            trunk="main",
            caller_id="+18005551234",
        )
        ctx.state = CampaignState.RUNNING

        # Get a lead
        lead = await lead_mgr.get_next_pending_lead(cid)
        assert lead is not None

        # Define the IVR menu so _dial_lead can reference it
        menu_id = f"press1_campaign_{cid}"
        ivr.define_menu(
            menu_id,
            [IVRMenuStep(
                audio_file="sound:campaign-prompt",
                valid_digits={"1": IVRAction(action_type="transfer_to_agent")},
            )],
        )

        await dialer._dial_lead(ctx, lead, menu_id)

        # Verify originate_call was called
        ari.originate_call.assert_called_once()
        call_kwargs = ari.originate_call.call_args

        # Check context is ari-ivr
        assert call_kwargs.kwargs.get("context") == "ari-ivr"

        # Check variables contain CAMPAIGN_ID, LEAD_ID, CALLER_ID
        variables = call_kwargs.kwargs.get("variables", {})
        assert "CAMPAIGN_ID" in variables
        assert "LEAD_ID" in variables
        assert "CALLER_ID" in variables
        assert variables["CAMPAIGN_ID"] == str(cid)

        # Check endpoint contains the phone number and trunk
        endpoint = call_kwargs.kwargs.get("endpoint", "")
        assert "main" in endpoint  # trunk name in endpoint


# ---------------------------------------------------------------------------
# 4. Press-1 detection — TRANSFER_TO_AGENT triggers _bridge_to_agent()
# ---------------------------------------------------------------------------

class TestPress1Detection:
    @pytest.mark.asyncio
    async def test_transfer_to_agent_calls_bridge(self, campaign_with_leads):
        """When IVR returns TRANSFER_TO_AGENT, _bridge_to_agent() should be called."""
        cid = campaign_with_leads

        ari = MagicMock(spec=ARIManager)
        ari.register_event_handler = MagicMock()
        ari.originate_call = AsyncMock(return_value="chan-lead-002")
        ari.create_bridge = AsyncMock(return_value={"id": "bridge-002"})
        ari.add_channel_to_bridge = AsyncMock(return_value=True)
        ari.destroy_bridge = AsyncMock(return_value=True)
        ari.hangup_channel = AsyncMock(return_value=True)
        ari.play_media = AsyncMock(return_value={"id": "pb-002"})

        dtmf = MagicMock(spec=DTMFHandler)
        ivr = IVREngine(ari, dtmf)
        # Mock start_ivr to return TRANSFER_TO_AGENT (lead pressed "1")
        ivr.start_ivr = AsyncMock(
            return_value=IVRResult(
                outcome=IVROutcome.TRANSFER_TO_AGENT,
                digit_pressed="1",
                channel_id="chan-lead-002",
            )
        )

        lead_mgr = LeadManager()
        dialer = _make_dialer(
            ari=ari, ivr=ivr, lead_mgr=lead_mgr,
            agents=["PJSIP/1001"],
        )

        from bot.dialer.press1_dialer import CampaignContext
        ctx = CampaignContext(
            campaign_id=cid,
            trunk="main",
            caller_id="+18005551234",
        )
        ctx.state = CampaignState.RUNNING

        lead = await lead_mgr.get_next_pending_lead(cid)
        assert lead is not None

        menu_id = f"press1_campaign_{cid}"
        ivr.define_menu(
            menu_id,
            [IVRMenuStep(
                audio_file="sound:campaign-prompt",
                valid_digits={"1": IVRAction(action_type="transfer_to_agent")},
            )],
        )

        await dialer._dial_lead(ctx, lead, menu_id)

        # Verify a bridge was created (mixing bridge for lead-to-agent)
        ari.create_bridge.assert_called()

        # Verify the lead channel was added to the bridge
        ari.add_channel_to_bridge.assert_called()

        # Verify an agent call was originated (second originate_call)
        assert ari.originate_call.call_count >= 2  # lead + agent


# ---------------------------------------------------------------------------
# 5. DTMF press-1 simulation
# ---------------------------------------------------------------------------

class TestDTMFPress1Simulation:
    @pytest.mark.asyncio
    async def test_dtmf_callback_dispatched_on_digit_1(self):
        """Simulate ChannelDtmfReceived with digit '1' and verify callback fires."""
        ari = MagicMock(spec=ARIManager)
        ari.register_event_handler = MagicMock()

        handler = DTMFHandler(ari)

        received = []

        async def on_dtmf(digit: str, channel_id: str) -> None:
            received.append((digit, channel_id))

        handler.register_callback("chan-test-001", on_dtmf)

        # Simulate a ChannelDtmfReceived event
        event = {
            "type": "ChannelDtmfReceived",
            "digit": "1",
            "channel": {"id": "chan-test-001"},
        }
        await handler.on_dtmf_received(event)

        assert len(received) == 1
        assert received[0] == ("1", "chan-test-001")

    @pytest.mark.asyncio
    async def test_dtmf_no_callback_for_unregistered_channel(self):
        """DTMF on a channel with no callback should be discarded gracefully."""
        ari = MagicMock(spec=ARIManager)
        ari.register_event_handler = MagicMock()

        handler = DTMFHandler(ari)

        # No callback registered for this channel
        event = {
            "type": "ChannelDtmfReceived",
            "digit": "1",
            "channel": {"id": "chan-unknown"},
        }
        # Should not raise
        await handler.on_dtmf_received(event)


# ---------------------------------------------------------------------------
# 6. Campaign lifecycle — start → pause → stop
# ---------------------------------------------------------------------------

class TestCampaignLifecycle:
    @pytest.mark.asyncio
    async def test_start_pause_stop_transitions(self, db):
        """Campaign should transition: IDLE → RUNNING → PAUSED → STOPPED."""
        dialer = _make_dialer()

        # Initially unknown
        assert dialer.get_campaign_state(99) is None

        await dialer.start_campaign(
            campaign_id=99,
            trunk="main",
            caller_id="+18005551234",
        )
        assert dialer.get_campaign_state(99) == CampaignState.RUNNING

        await dialer.pause_campaign(99)
        assert dialer.get_campaign_state(99) == CampaignState.PAUSED

        await dialer.stop_campaign(99)
        assert dialer.get_campaign_state(99) == CampaignState.STOPPED

    @pytest.mark.asyncio
    async def test_pause_non_running_is_noop(self, db):
        """Pausing a campaign that isn't running should not change state."""
        dialer = _make_dialer()

        await dialer.start_campaign(
            campaign_id=100,
            trunk="main",
            caller_id="+18005551234",
        )
        await dialer.stop_campaign(100)
        assert dialer.get_campaign_state(100) == CampaignState.STOPPED

        # Pausing a stopped campaign should not change state
        await dialer.pause_campaign(100)
        assert dialer.get_campaign_state(100) == CampaignState.STOPPED

    @pytest.mark.asyncio
    async def test_stop_cancels_background_task(self, db):
        """stop_campaign() should cancel the background dialing task."""
        dialer = _make_dialer()

        await dialer.start_campaign(
            campaign_id=101,
            trunk="main",
            caller_id="+18005551234",
        )

        ctx = dialer._campaigns[101]
        assert ctx.task is not None
        assert not ctx.task.done()

        await dialer.stop_campaign(101)
        assert ctx.task.done()


# ---------------------------------------------------------------------------
# 7. Concurrency controls — max_concurrent clamped, semaphore created
# ---------------------------------------------------------------------------

class TestConcurrencyControls:
    @pytest.mark.asyncio
    async def test_max_concurrent_clamped_to_upper_limit(self, db):
        """max_concurrent above 50 should be clamped to 50."""
        dialer = _make_dialer()

        await dialer.start_campaign(
            campaign_id=200,
            trunk="main",
            caller_id="+18005551234",
            max_concurrent=100,
        )

        ctx = dialer._campaigns[200]
        assert ctx.max_concurrent == MAX_CONCURRENT_LIMIT  # 50
        await dialer.stop_campaign(200)

    @pytest.mark.asyncio
    async def test_max_concurrent_clamped_to_lower_limit(self, db):
        """max_concurrent below 1 should be clamped to 1."""
        dialer = _make_dialer()

        await dialer.start_campaign(
            campaign_id=201,
            trunk="main",
            caller_id="+18005551234",
            max_concurrent=0,
        )

        ctx = dialer._campaigns[201]
        assert ctx.max_concurrent == 1
        await dialer.stop_campaign(201)

    @pytest.mark.asyncio
    async def test_max_concurrent_negative_clamped_to_1(self, db):
        """Negative max_concurrent should be clamped to 1."""
        dialer = _make_dialer()

        await dialer.start_campaign(
            campaign_id=202,
            trunk="main",
            caller_id="+18005551234",
            max_concurrent=-5,
        )

        ctx = dialer._campaigns[202]
        assert ctx.max_concurrent == 1
        await dialer.stop_campaign(202)

    @pytest.mark.asyncio
    async def test_semaphore_created_with_clamped_value(self, db):
        """start_campaign() should create an asyncio.Semaphore with the clamped max_concurrent."""
        dialer = _make_dialer()

        await dialer.start_campaign(
            campaign_id=203,
            trunk="main",
            caller_id="+18005551234",
            max_concurrent=25,
        )

        ctx = dialer._campaigns[203]
        assert ctx._semaphore is not None
        assert isinstance(ctx._semaphore, asyncio.Semaphore)
        # The semaphore's internal value should match max_concurrent
        assert ctx._semaphore._value == 25
        await dialer.stop_campaign(203)

    @pytest.mark.asyncio
    async def test_default_max_concurrent(self, db):
        """When max_concurrent is not specified, it should use the default (10)."""
        dialer = _make_dialer()

        await dialer.start_campaign(
            campaign_id=204,
            trunk="main",
            caller_id="+18005551234",
        )

        ctx = dialer._campaigns[204]
        assert ctx.max_concurrent == DEFAULT_MAX_CONCURRENT  # 10
        assert ctx._semaphore is not None
        assert ctx._semaphore._value == DEFAULT_MAX_CONCURRENT
        await dialer.stop_campaign(204)
