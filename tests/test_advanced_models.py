"""Unit tests for advanced telephony ORM models.

Validates that new tables (IVRBridgeConfigModel, PatchAuditRecord,
TTSAudioFile, TTSCustomTemplate, WhisperTemplate) are created via
Base.metadata.create_all, that default values on enhanced models
(Campaign, CallDetailRecord) are correct, and that the composite
index on Lead exists.

Requirements: 1.1, 1.2, 1.3, 1.4
"""

import pytest
import pytest_asyncio
from sqlalchemy import inspect, select

from bot.database import Base, init_db, get_session, dispose
from bot.models import (
    Campaign,
    CallDetailRecord,
    IVRBridgeConfigModel,
    Lead,
    PatchAuditRecord,
    TTSAudioFile,
    TTSCustomTemplate,
    WhisperTemplate,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture(autouse=True)
async def _setup_and_teardown():
    """Initialise an in-memory SQLite database before each test and tear down after."""
    await init_db("sqlite+aiosqlite:///:memory:")
    yield
    await dispose()


# ---------------------------------------------------------------------------
# New tables created via Base.metadata.create_all (Req 1.1)
# ---------------------------------------------------------------------------
class TestNewTablesCreated:
    """All five new tables must exist after init_db creates the schema."""

    @pytest.mark.asyncio
    async def test_ivr_bridge_configs_table_exists(self):
        async with get_session() as session:
            result = await session.execute(select(IVRBridgeConfigModel))
            assert result.all() == []

    @pytest.mark.asyncio
    async def test_patch_audit_records_table_exists(self):
        async with get_session() as session:
            result = await session.execute(select(PatchAuditRecord))
            assert result.all() == []

    @pytest.mark.asyncio
    async def test_tts_audio_files_table_exists(self):
        async with get_session() as session:
            result = await session.execute(select(TTSAudioFile))
            assert result.all() == []

    @pytest.mark.asyncio
    async def test_tts_custom_templates_table_exists(self):
        async with get_session() as session:
            result = await session.execute(select(TTSCustomTemplate))
            assert result.all() == []

    @pytest.mark.asyncio
    async def test_whisper_templates_table_exists(self):
        async with get_session() as session:
            result = await session.execute(select(WhisperTemplate))
            assert result.all() == []


# ---------------------------------------------------------------------------
# Campaign default values (Req 1.2)
# ---------------------------------------------------------------------------
class TestCampaignDefaults:
    """New columns on Campaign should have the specified defaults."""

    @pytest.mark.asyncio
    async def test_max_concurrent_default(self):
        async with get_session() as session:
            campaign = Campaign(name="test_campaign")
            session.add(campaign)
            await session.commit()

        async with get_session() as session:
            result = await session.execute(select(Campaign))
            campaign = result.scalars().first()
            assert campaign.max_concurrent == 10

    @pytest.mark.asyncio
    async def test_calls_per_second_default(self):
        async with get_session() as session:
            campaign = Campaign(name="test_campaign")
            session.add(campaign)
            await session.commit()

        async with get_session() as session:
            result = await session.execute(select(Campaign))
            campaign = result.scalars().first()
            assert campaign.calls_per_second == 5

    @pytest.mark.asyncio
    async def test_lead_batch_size_default(self):
        async with get_session() as session:
            campaign = Campaign(name="test_campaign")
            session.add(campaign)
            await session.commit()

        async with get_session() as session:
            result = await session.execute(select(Campaign))
            campaign = result.scalars().first()
            assert campaign.lead_batch_size == 500


# ---------------------------------------------------------------------------
# CallDetailRecord default values (Req 1.4)
# ---------------------------------------------------------------------------
class TestCallDetailRecordDefaults:
    """New call_type column should default to 'direct'."""

    @pytest.mark.asyncio
    async def test_call_type_default(self):
        async with get_session() as session:
            cdr = CallDetailRecord(
                call_id="test-call-001",
                agent_telegram_id=123456789,
            )
            session.add(cdr)
            await session.commit()

        async with get_session() as session:
            result = await session.execute(select(CallDetailRecord))
            cdr = result.scalars().first()
            assert cdr.call_type == "direct"


# ---------------------------------------------------------------------------
# Lead composite index (Req 1.3)
# ---------------------------------------------------------------------------
class TestLeadCompositeIndex:
    """The composite index ix_leads_campaign_status must exist on the Lead table."""

    @pytest.mark.asyncio
    async def test_composite_index_exists(self):
        from bot.database import _engine

        async with _engine.connect() as conn:
            indexes = await conn.run_sync(
                lambda sync_conn: inspect(sync_conn).get_indexes("leads")
            )

        index_names = [idx["name"] for idx in indexes]
        assert "ix_leads_campaign_status" in index_names

    @pytest.mark.asyncio
    async def test_composite_index_columns(self):
        from bot.database import _engine

        async with _engine.connect() as conn:
            indexes = await conn.run_sync(
                lambda sync_conn: inspect(sync_conn).get_indexes("leads")
            )

        target = next(
            idx for idx in indexes if idx["name"] == "ix_leads_campaign_status"
        )
        assert target["column_names"] == ["campaign_id", "status"]
