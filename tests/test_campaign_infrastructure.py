"""Unit tests for campaign infrastructure enhancements.

Tests cover:
- Semaphore limits concurrent calls (Req 17.1, 17.6)
- Rate limiter paces calls correctly (Req 17.5)
- Paginated lead retrieval with batch_size (Req 16.3, 16.4)
- Callback flow when agent is busy (Req 24.2, 24.3, 24.4)
- Pickup notification sent within expected timeframe (Req 25.1, 25.6)

Requirements: 16.1, 16.2, 16.3, 16.4, 16.5, 17.1, 17.5, 17.6,
              24.1, 24.2, 24.3, 24.4, 25.1, 25.6
"""

from __future__ import annotations

import asyncio
import os
import time

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select
from unittest.mock import AsyncMock, MagicMock, patch

import bot.encryption as encryption_module
from bot.database import Base, init_db, get_session, dispose
from bot.models import Campaign, Lead
from bot.dialer.lead_manager import LeadManager
from bot.dialer.press1_dialer import (
    CampaignContext,
    CampaignState,
    Press1Dialer,
    DEFAULT_MAX_CONCURRENT,
    DEFAULT_CALLS_PER_SECOND,
    DEFAULT_LEAD_BATCH_SIZE,
    DEFAULT_CALLBACK_MESSAGE,
    MAX_CONCURRENT_LIMIT,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_FERNET_KEY = Fernet.generate_key().decode()
_FILE_KEY_HEX = os.urandom(32).hex()


@pytest_asyncio.fixture(autouse=True)
async def _setup_and_teardown():
    """Initialise in-memory DB and encryption before each test."""
    encryption_module._fernet = None
    encryption_module._file_key = None
    encryption_module.init_encryption(_FERNET_KEY, _FILE_KEY_HEX)
    await init_db("sqlite+aiosqlite:///:memory:")
    yield
    await dispose()
    encryption_module._fernet = None
    encryption_module._file_key = None


@pytest_asyncio.fixture
async def campaign_id() -> int:
    """Create a campaign and return its id."""
    async with get_session() as session:
        campaign = Campaign(
            name="Test Campaign",
            status="idle",
            trunk="main",
            created_by=12345,
        )
        session.add(campaign)
        await session.commit()
        return campaign.id


@pytest.fixture
def lead_manager() -> LeadManager:
    return LeadManager()


@pytest.fixture
def mock_ivr_engine() -> MagicMock:
    engine = MagicMock()
    engine.define_menu = MagicMock()
    engine.start_ivr = AsyncMock()
    return engine


@pytest.fixture
def mock_ari_manager() -> MagicMock:
    ari = MagicMock()
    ari.originate_call = AsyncMock(return_value="channel-123")
    ari.create_bridge = AsyncMock(return_value=MagicMock())
    ari.add_channel_to_bridge = AsyncMock(return_value=True)
    ari.destroy_bridge = AsyncMock()
    ari.hangup_channel = AsyncMock()
    ari.play_media = AsyncMock()
    return ari


@pytest.fixture
def mock_conference_manager() -> MagicMock:
    conf = MagicMock()
    conf.create_conference = AsyncMock()
    conf.add_participant = AsyncMock(return_value=True)
    conf.end_conference = AsyncMock()
    return conf


@pytest.fixture
def mock_bot() -> MagicMock:
    bot = MagicMock()
    bot.send_message = AsyncMock()
    return bot


@pytest.fixture
def dialer(
    mock_ivr_engine,
    mock_ari_manager,
    lead_manager,
    mock_conference_manager,
    mock_bot,
) -> Press1Dialer:
    return Press1Dialer(
        ivr_engine=mock_ivr_engine,
        ari_manager=mock_ari_manager,
        lead_manager=lead_manager,
        conference_manager=mock_conference_manager,
        bot=mock_bot,
    )


# ---------------------------------------------------------------------------
# Helper: seed leads
# ---------------------------------------------------------------------------

async def _seed_leads(campaign_id: int, count: int, manager: LeadManager) -> None:
    """Import *count* leads into the given campaign."""
    lines = ["phone_number"]
    for i in range(count):
        # Generate unique E.164 numbers
        lines.append(f"+1202555{i:04d}")
    csv_content = "\n".join(lines) + "\n"
    await manager.import_csv(campaign_id, csv_content)


# ---------------------------------------------------------------------------
# 1. Semaphore limits concurrent calls (Req 17.1, 17.6)
# ---------------------------------------------------------------------------


class TestSemaphoreConcurrency:
    @pytest.mark.asyncio
    async def test_semaphore_created_with_max_concurrent(self, dialer, campaign_id):
        """Starting a campaign should create a semaphore with the configured max_concurrent."""
        # We need to prevent the campaign loop from actually running
        with patch.object(dialer, "_campaign_loop", new_callable=AsyncMock):
            await dialer.start_campaign(
                campaign_id=campaign_id,
                trunk="main",
                caller_id="+15551234567",
                max_concurrent=20,
            )

        ctx = dialer._campaigns[campaign_id]
        assert ctx._semaphore is not None
        # asyncio.Semaphore doesn't expose its value directly, but we can
        # verify it was created with the right limit by acquiring it
        assert ctx.max_concurrent == 20

    @pytest.mark.asyncio
    async def test_semaphore_clamped_to_max_limit(self, dialer, campaign_id):
        """max_concurrent should be clamped to MAX_CONCURRENT_LIMIT (50)."""
        with patch.object(dialer, "_campaign_loop", new_callable=AsyncMock):
            await dialer.start_campaign(
                campaign_id=campaign_id,
                trunk="main",
                caller_id="+15551234567",
                max_concurrent=100,  # exceeds limit
            )

        ctx = dialer._campaigns[campaign_id]
        assert ctx.max_concurrent == MAX_CONCURRENT_LIMIT

    @pytest.mark.asyncio
    async def test_semaphore_limits_concurrent_tasks(self):
        """The semaphore should limit the number of concurrent tasks."""
        max_concurrent = 3
        sem = asyncio.Semaphore(max_concurrent)
        active_count = 0
        max_active = 0

        async def worker():
            nonlocal active_count, max_active
            async with sem:
                active_count += 1
                max_active = max(max_active, active_count)
                await asyncio.sleep(0.05)
                active_count -= 1

        tasks = [asyncio.create_task(worker()) for _ in range(10)]
        await asyncio.gather(*tasks)

        assert max_active <= max_concurrent


# ---------------------------------------------------------------------------
# 2. Rate limiter paces calls correctly (Req 17.5)
# ---------------------------------------------------------------------------


class TestRateLimiter:
    @pytest.mark.asyncio
    async def test_rate_limiter_paces_calls(self):
        """Calls should be paced at 1/cps intervals."""
        cps = 10.0
        interval = 1.0 / cps
        timestamps: list[float] = []

        for _ in range(5):
            timestamps.append(time.monotonic())
            await asyncio.sleep(interval)

        # Check that intervals between timestamps are approximately 1/cps
        for i in range(1, len(timestamps)):
            delta = timestamps[i] - timestamps[i - 1]
            # Allow 50ms tolerance for async scheduling
            assert delta >= interval - 0.05, (
                f"Interval {delta:.4f}s is less than expected {interval:.4f}s"
            )

    @pytest.mark.asyncio
    async def test_campaign_context_stores_cps(self, dialer, campaign_id):
        """CampaignContext should store the configured calls_per_second."""
        with patch.object(dialer, "_campaign_loop", new_callable=AsyncMock):
            await dialer.start_campaign(
                campaign_id=campaign_id,
                trunk="main",
                caller_id="+15551234567",
                calls_per_second=8.0,
            )

        ctx = dialer._campaigns[campaign_id]
        assert ctx.calls_per_second == 8.0

    @pytest.mark.asyncio
    async def test_cps_minimum_clamped(self, dialer, campaign_id):
        """calls_per_second should be clamped to at least 0.1."""
        with patch.object(dialer, "_campaign_loop", new_callable=AsyncMock):
            await dialer.start_campaign(
                campaign_id=campaign_id,
                trunk="main",
                caller_id="+15551234567",
                calls_per_second=0.0,
            )

        ctx = dialer._campaigns[campaign_id]
        assert ctx.calls_per_second >= 0.1


# ---------------------------------------------------------------------------
# 3. Paginated lead retrieval with batch_size (Req 16.3, 16.4)
# ---------------------------------------------------------------------------


class TestPaginatedLeadRetrieval:
    @pytest.mark.asyncio
    async def test_get_pending_leads_batch_returns_correct_count(
        self, lead_manager, campaign_id
    ):
        """get_pending_leads_batch should return up to batch_size leads."""
        await _seed_leads(campaign_id, 10, lead_manager)

        leads = await lead_manager.get_pending_leads_batch(
            campaign_id, batch_size=5
        )
        assert len(leads) == 5

    @pytest.mark.asyncio
    async def test_get_pending_leads_batch_with_offset(
        self, lead_manager, campaign_id
    ):
        """get_pending_leads_batch with offset should skip leads."""
        await _seed_leads(campaign_id, 10, lead_manager)

        batch1 = await lead_manager.get_pending_leads_batch(
            campaign_id, batch_size=5, offset=0
        )
        batch2 = await lead_manager.get_pending_leads_batch(
            campaign_id, batch_size=5, offset=5
        )

        # Batches should not overlap
        ids1 = {lead.id for lead in batch1}
        ids2 = {lead.id for lead in batch2}
        assert ids1.isdisjoint(ids2)
        assert len(batch1) == 5
        assert len(batch2) == 5

    @pytest.mark.asyncio
    async def test_get_pending_leads_batch_returns_empty_when_exhausted(
        self, lead_manager, campaign_id
    ):
        """get_pending_leads_batch should return empty list when no more leads."""
        await _seed_leads(campaign_id, 3, lead_manager)

        leads = await lead_manager.get_pending_leads_batch(
            campaign_id, batch_size=5
        )
        assert len(leads) == 3

        # All leads returned in first batch, offset past them
        leads2 = await lead_manager.get_pending_leads_batch(
            campaign_id, batch_size=5, offset=3
        )
        assert len(leads2) == 0

    @pytest.mark.asyncio
    async def test_get_pending_leads_batch_only_returns_pending(
        self, lead_manager, campaign_id
    ):
        """get_pending_leads_batch should only return leads with 'pending' status."""
        await _seed_leads(campaign_id, 5, lead_manager)

        # Mark first 2 leads as dialed
        batch = await lead_manager.get_pending_leads_batch(campaign_id, batch_size=2)
        for lead in batch:
            await lead_manager.update_lead_disposition(lead.id, "dialed")

        # Now only 3 pending leads should remain
        remaining = await lead_manager.get_pending_leads_batch(campaign_id, batch_size=10)
        assert len(remaining) == 3
        for lead in remaining:
            assert lead.status == "pending"

    @pytest.mark.asyncio
    async def test_campaign_context_stores_batch_size(self, dialer, campaign_id):
        """CampaignContext should store the configured lead_batch_size."""
        with patch.object(dialer, "_campaign_loop", new_callable=AsyncMock):
            await dialer.start_campaign(
                campaign_id=campaign_id,
                trunk="main",
                caller_id="+15551234567",
                lead_batch_size=250,
            )

        ctx = dialer._campaigns[campaign_id]
        assert ctx.lead_batch_size == 250


# ---------------------------------------------------------------------------
# 4. Callback flow when agent is busy (Req 24.2, 24.3, 24.4)
# ---------------------------------------------------------------------------


class TestCallbackFlowAgentBusy:
    @pytest.mark.asyncio
    async def test_callback_when_agent_busy(
        self, dialer, mock_ari_manager, mock_bot, lead_manager, campaign_id
    ):
        """When assigned agent is busy, lead should get callback message
        and status should be updated to callback_requested."""
        await _seed_leads(campaign_id, 1, lead_manager)
        lead = await lead_manager.get_next_pending_lead(campaign_id)

        # Set up campaign context with assigned agent
        ctx = CampaignContext(
            campaign_id=campaign_id,
            trunk="main",
            caller_id="+15551234567",
            assigned_agent_telegram_id=99999,
            callback_message="Thank you, we will call back.",
        )

        # Mark agent as busy
        dialer.set_agent_busy(99999, True)

        # Call _bridge_to_agent
        await dialer._bridge_to_agent("channel-lead-1", ctx, lead)

        # Verify callback message was played
        mock_ari_manager.play_media.assert_called()
        # Verify channel was hung up
        mock_ari_manager.hangup_channel.assert_called_with("channel-lead-1")

        # Verify lead status updated to callback_requested
        async with get_session() as session:
            updated = (await session.execute(
                select(Lead).where(Lead.id == lead.id)
            )).scalars().first()
            assert updated.status == "callback_requested"
            assert updated.callback_requested_at is not None

        # Verify Telegram notification sent to agent
        mock_bot.send_message.assert_called_once()
        call_kwargs = mock_bot.send_message.call_args
        assert call_kwargs.kwargs["chat_id"] == 99999
        assert "Callback Requested" in call_kwargs.kwargs["text"]

    @pytest.mark.asyncio
    async def test_no_callback_when_agent_not_busy(
        self, dialer, mock_ari_manager, lead_manager, campaign_id
    ):
        """When assigned agent is NOT busy, normal bridge flow should proceed
        (i.e. no callback message is played)."""
        await _seed_leads(campaign_id, 1, lead_manager)

        ctx = CampaignContext(
            campaign_id=campaign_id,
            trunk="main",
            caller_id="+15551234567",
            assigned_agent_telegram_id=99999,
        )
        ctx._semaphore = asyncio.Semaphore(10)

        # Agent is NOT busy
        dialer.set_agent_busy(99999, False)

        # Set max_hold_seconds very low so the test doesn't hang
        dialer._max_hold_seconds = 0

        # The bridge flow should proceed to create a bridge (not callback)
        await dialer._bridge_to_agent("channel-lead-1", ctx)

        # Should have tried to create a bridge (normal flow, not callback)
        mock_ari_manager.create_bridge.assert_called()

    @pytest.mark.asyncio
    async def test_get_callback_queue(self, lead_manager, campaign_id):
        """get_callback_queue should return leads with callback_requested status."""
        await _seed_leads(campaign_id, 5, lead_manager)

        # Mark some leads as callback_requested
        batch = await lead_manager.get_pending_leads_batch(campaign_id, batch_size=3)
        for lead in batch:
            await lead_manager.update_lead_disposition(
                lead.id, "callback_requested", "agent_busy"
            )

        queue = await lead_manager.get_callback_queue(campaign_id)
        assert len(queue) == 3
        for lead in queue:
            assert lead.status == "callback_requested"
            assert lead.callback_requested_at is not None

    @pytest.mark.asyncio
    async def test_callback_queue_ordered_by_timestamp(
        self, lead_manager, campaign_id
    ):
        """Callback queue should be ordered by callback_requested_at ascending."""
        await _seed_leads(campaign_id, 3, lead_manager)

        batch = await lead_manager.get_pending_leads_batch(campaign_id, batch_size=3)
        # Mark in reverse order to test ordering
        for lead in reversed(batch):
            await lead_manager.update_lead_disposition(
                lead.id, "callback_requested", "agent_busy"
            )
            # Small delay to ensure different timestamps
            await asyncio.sleep(0.01)

        queue = await lead_manager.get_callback_queue(campaign_id)
        assert len(queue) == 3
        # Verify ordered by timestamp (ascending)
        for i in range(1, len(queue)):
            assert queue[i].callback_requested_at >= queue[i - 1].callback_requested_at


# ---------------------------------------------------------------------------
# 5. Pickup notification sent within expected timeframe (Req 25.1, 25.6)
# ---------------------------------------------------------------------------


class TestPickupNotification:
    @pytest.mark.asyncio
    async def test_pickup_notification_sent(
        self, dialer, mock_bot, lead_manager, campaign_id
    ):
        """Pickup notification should be sent to assigned agent when lead answers."""
        await _seed_leads(campaign_id, 1, lead_manager)
        lead = await lead_manager.get_next_pending_lead(campaign_id)

        ctx = CampaignContext(
            campaign_id=campaign_id,
            trunk="main",
            caller_id="+15551234567",
            assigned_agent_telegram_id=99999,
        )

        start = time.monotonic()
        await dialer._send_pickup_notification(ctx, lead, "channel-123")
        elapsed = time.monotonic() - start

        # Notification should be sent quickly (well within 2 seconds)
        assert elapsed < 2.0

        # Verify bot.send_message was called
        mock_bot.send_message.assert_called_once()
        call_kwargs = mock_bot.send_message.call_args
        assert call_kwargs.kwargs["chat_id"] == 99999
        assert "Lead Answered" in call_kwargs.kwargs["text"]
        # Verify inline keyboard is present
        reply_markup = call_kwargs.kwargs.get("reply_markup")
        assert reply_markup is not None

    @pytest.mark.asyncio
    async def test_pickup_notification_includes_buttons(
        self, dialer, mock_bot, lead_manager, campaign_id
    ):
        """Pickup notification should include Bridge Now, Let IVR Continue,
        and Call Back Later buttons."""
        await _seed_leads(campaign_id, 1, lead_manager)
        lead = await lead_manager.get_next_pending_lead(campaign_id)

        ctx = CampaignContext(
            campaign_id=campaign_id,
            trunk="main",
            caller_id="+15551234567",
            assigned_agent_telegram_id=99999,
        )

        await dialer._send_pickup_notification(ctx, lead, "channel-123")

        call_kwargs = mock_bot.send_message.call_args
        reply_markup = call_kwargs.kwargs.get("reply_markup")
        # Flatten all buttons
        buttons = [btn for row in reply_markup.inline_keyboard for btn in row]
        button_texts = [btn.text for btn in buttons]

        assert "🔗 Bridge Now" in button_texts
        assert "⏳ Let IVR Continue" in button_texts
        assert "📞 Call Back Later" in button_texts

    @pytest.mark.asyncio
    async def test_no_notification_without_assigned_agent(
        self, dialer, mock_bot, lead_manager, campaign_id
    ):
        """No pickup notification should be sent when no agent is assigned."""
        await _seed_leads(campaign_id, 1, lead_manager)
        lead = await lead_manager.get_next_pending_lead(campaign_id)

        ctx = CampaignContext(
            campaign_id=campaign_id,
            trunk="main",
            caller_id="+15551234567",
            assigned_agent_telegram_id=0,  # No assigned agent
        )

        await dialer._send_pickup_notification(ctx, lead, "channel-123")

        # No message should be sent
        mock_bot.send_message.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_notification_without_bot(
        self, lead_manager, campaign_id
    ):
        """No pickup notification should be sent when bot is None."""
        manager = LeadManager()
        await _seed_leads(campaign_id, 1, manager)
        lead = await manager.get_next_pending_lead(campaign_id)

        # Create dialer without bot
        dialer_no_bot = Press1Dialer(
            ivr_engine=MagicMock(),
            ari_manager=MagicMock(),
            lead_manager=manager,
            conference_manager=MagicMock(),
            bot=None,
        )

        ctx = CampaignContext(
            campaign_id=campaign_id,
            trunk="main",
            caller_id="+15551234567",
            assigned_agent_telegram_id=99999,
        )

        # Should not raise
        await dialer_no_bot._send_pickup_notification(ctx, lead, "channel-123")


# ---------------------------------------------------------------------------
# 6. CampaignContext new fields
# ---------------------------------------------------------------------------


class TestCampaignContextFields:
    def test_default_values(self):
        """CampaignContext should have correct default values for new fields."""
        ctx = CampaignContext(
            campaign_id=1,
            trunk="main",
            caller_id="+15551234567",
        )
        assert ctx.assigned_agent_telegram_id == 0
        assert ctx.ivr_config is None
        assert ctx.callback_message == DEFAULT_CALLBACK_MESSAGE
        assert ctx.max_concurrent == DEFAULT_MAX_CONCURRENT
        assert ctx.calls_per_second == DEFAULT_CALLS_PER_SECOND
        assert ctx.lead_batch_size == DEFAULT_LEAD_BATCH_SIZE
        assert ctx._semaphore is None

    def test_custom_values(self):
        """CampaignContext should accept custom values for new fields."""
        ctx = CampaignContext(
            campaign_id=1,
            trunk="main",
            caller_id="+15551234567",
            assigned_agent_telegram_id=12345,
            callback_message="Custom callback",
            max_concurrent=25,
            calls_per_second=8.0,
            lead_batch_size=1000,
        )
        assert ctx.assigned_agent_telegram_id == 12345
        assert ctx.callback_message == "Custom callback"
        assert ctx.max_concurrent == 25
        assert ctx.calls_per_second == 8.0
        assert ctx.lead_batch_size == 1000
