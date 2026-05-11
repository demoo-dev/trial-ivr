"""Unit tests for bot.dialer.lead_manager module.

Covers:
- CSV import with valid, invalid, and duplicate phone numbers
- E.164 phone number validation
- Intra-file and cross-campaign deduplication
- get_next_pending_lead ordering and filtering
- update_lead_disposition with timestamp logic
- get_campaign_progress status aggregation

Requirements: 7.1, 7.2, 7.3, 7.4, 7.5
"""

import os

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select

import bot.encryption as encryption_module
from bot.database import Base, init_db, get_session, dispose
from bot.models import Campaign, Lead
from bot.dialer.lead_manager import LeadManager, ImportSummary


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
def manager() -> LeadManager:
    return LeadManager()


# ---------------------------------------------------------------------------
# CSV Import — valid rows
# ---------------------------------------------------------------------------

class TestImportCsvValid:
    @pytest.mark.asyncio
    async def test_import_valid_csv(self, manager, campaign_id):
        csv_content = "phone_number,name\n+12025551234,Alice\n+442071234567,Bob\n"
        result = await manager.import_csv(campaign_id, csv_content)

        assert result.imported == 2
        assert result.rejected == 0
        assert result.duplicates == 0

    @pytest.mark.asyncio
    async def test_import_with_optional_name(self, manager, campaign_id):
        csv_content = "phone_number,name\n+12025551234,\n+442071234567,Bob\n"
        result = await manager.import_csv(campaign_id, csv_content)

        assert result.imported == 2

        # Verify the lead without a name has None
        async with get_session() as session:
            leads = (await session.execute(
                select(Lead).where(Lead.campaign_id == campaign_id).order_by(Lead.id)
            )).scalars().all()
            assert leads[0].name is None
            assert leads[1].name == "Bob"

    @pytest.mark.asyncio
    async def test_import_phone_only_csv(self, manager, campaign_id):
        """CSV with only phone_number column (no name)."""
        csv_content = "phone_number\n+12025551234\n+442071234567\n"
        result = await manager.import_csv(campaign_id, csv_content)

        assert result.imported == 2
        assert result.rejected == 0


# ---------------------------------------------------------------------------
# CSV Import — invalid phone numbers
# ---------------------------------------------------------------------------

class TestImportCsvInvalid:
    @pytest.mark.asyncio
    async def test_reject_non_e164(self, manager, campaign_id):
        csv_content = "phone_number\n12025551234\n555-0123\nabc\n"
        result = await manager.import_csv(campaign_id, csv_content)

        assert result.imported == 0
        assert result.rejected == 3

    @pytest.mark.asyncio
    async def test_reject_plus_zero_start(self, manager, campaign_id):
        """E.164 first digit after + must be 1-9."""
        csv_content = "phone_number\n+02025551234\n"
        result = await manager.import_csv(campaign_id, csv_content)

        assert result.rejected == 1
        assert result.imported == 0

    @pytest.mark.asyncio
    async def test_reject_too_long(self, manager, campaign_id):
        """E.164 max 15 digits after +."""
        csv_content = "phone_number\n+1234567890123456\n"
        result = await manager.import_csv(campaign_id, csv_content)

        assert result.rejected == 1

    @pytest.mark.asyncio
    async def test_mixed_valid_and_invalid(self, manager, campaign_id):
        csv_content = "phone_number,name\n+12025551234,Alice\nbadnumber,Bob\n+442071234567,Carol\n"
        result = await manager.import_csv(campaign_id, csv_content)

        assert result.imported == 2
        assert result.rejected == 1
        assert result.duplicates == 0


# ---------------------------------------------------------------------------
# CSV Import — deduplication
# ---------------------------------------------------------------------------

class TestImportCsvDeduplication:
    @pytest.mark.asyncio
    async def test_intra_file_duplicates(self, manager, campaign_id):
        """Duplicate phone numbers within the same CSV import."""
        csv_content = "phone_number\n+12025551234\n+12025551234\n+12025551234\n"
        result = await manager.import_csv(campaign_id, csv_content)

        assert result.imported == 1
        assert result.duplicates == 2

    @pytest.mark.asyncio
    async def test_cross_import_duplicates(self, manager, campaign_id):
        """Second import should detect duplicates against existing leads."""
        csv1 = "phone_number\n+12025551234\n+442071234567\n"
        await manager.import_csv(campaign_id, csv1)

        csv2 = "phone_number\n+12025551234\n+33123456789\n"
        result = await manager.import_csv(campaign_id, csv2)

        assert result.imported == 1
        assert result.duplicates == 1

    @pytest.mark.asyncio
    async def test_empty_csv(self, manager, campaign_id):
        csv_content = "phone_number\n"
        result = await manager.import_csv(campaign_id, csv_content)

        assert result.imported == 0
        assert result.rejected == 0
        assert result.duplicates == 0


# ---------------------------------------------------------------------------
# get_next_pending_lead
# ---------------------------------------------------------------------------

class TestGetNextPendingLead:
    @pytest.mark.asyncio
    async def test_returns_first_pending(self, manager, campaign_id):
        csv_content = "phone_number\n+12025551234\n+442071234567\n"
        await manager.import_csv(campaign_id, csv_content)

        lead = await manager.get_next_pending_lead(campaign_id)
        assert lead is not None
        assert lead.phone_number == "+12025551234"
        assert lead.status == "pending"

    @pytest.mark.asyncio
    async def test_returns_none_when_empty(self, manager, campaign_id):
        lead = await manager.get_next_pending_lead(campaign_id)
        assert lead is None

    @pytest.mark.asyncio
    async def test_skips_non_pending(self, manager, campaign_id):
        csv_content = "phone_number\n+12025551234\n+442071234567\n"
        await manager.import_csv(campaign_id, csv_content)

        # Mark first lead as dialed
        lead = await manager.get_next_pending_lead(campaign_id)
        await manager.update_lead_disposition(lead.id, "dialed")

        # Next pending should be the second lead
        next_lead = await manager.get_next_pending_lead(campaign_id)
        assert next_lead is not None
        assert next_lead.phone_number == "+442071234567"


# ---------------------------------------------------------------------------
# update_lead_disposition
# ---------------------------------------------------------------------------

class TestUpdateLeadDisposition:
    @pytest.mark.asyncio
    async def test_update_status(self, manager, campaign_id):
        csv_content = "phone_number\n+12025551234\n"
        await manager.import_csv(campaign_id, csv_content)

        lead = await manager.get_next_pending_lead(campaign_id)
        await manager.update_lead_disposition(lead.id, "dialed")

        async with get_session() as session:
            updated = (await session.execute(
                select(Lead).where(Lead.id == lead.id)
            )).scalars().first()
            assert updated.status == "dialed"
            assert updated.dialed_at is not None

    @pytest.mark.asyncio
    async def test_sets_completed_at_for_terminal_status(self, manager, campaign_id):
        csv_content = "phone_number\n+12025551234\n"
        await manager.import_csv(campaign_id, csv_content)

        lead = await manager.get_next_pending_lead(campaign_id)
        await manager.update_lead_disposition(lead.id, "answered", "connected")

        async with get_session() as session:
            updated = (await session.execute(
                select(Lead).where(Lead.id == lead.id)
            )).scalars().first()
            assert updated.status == "answered"
            assert updated.disposition == "connected"
            assert updated.completed_at is not None

    @pytest.mark.asyncio
    async def test_no_op_for_missing_lead(self, manager):
        """Updating a non-existent lead should not raise."""
        await manager.update_lead_disposition(99999, "dialed")

    @pytest.mark.asyncio
    async def test_dialed_at_set_only_once(self, manager, campaign_id):
        csv_content = "phone_number\n+12025551234\n"
        await manager.import_csv(campaign_id, csv_content)

        lead = await manager.get_next_pending_lead(campaign_id)
        await manager.update_lead_disposition(lead.id, "dialed")

        async with get_session() as session:
            updated = (await session.execute(
                select(Lead).where(Lead.id == lead.id)
            )).scalars().first()
            first_dialed_at = updated.dialed_at

        # Update again to dialed — dialed_at should not change
        await manager.update_lead_disposition(lead.id, "dialed")

        async with get_session() as session:
            updated = (await session.execute(
                select(Lead).where(Lead.id == lead.id)
            )).scalars().first()
            assert updated.dialed_at == first_dialed_at


# ---------------------------------------------------------------------------
# get_campaign_progress
# ---------------------------------------------------------------------------

class TestGetCampaignProgress:
    @pytest.mark.asyncio
    async def test_all_pending(self, manager, campaign_id):
        csv_content = "phone_number\n+12025551234\n+442071234567\n+33123456789\n"
        await manager.import_csv(campaign_id, csv_content)

        progress = await manager.get_campaign_progress(campaign_id)
        assert progress == {"pending": 3}

    @pytest.mark.asyncio
    async def test_mixed_statuses(self, manager, campaign_id):
        csv_content = "phone_number\n+12025551234\n+442071234567\n+33123456789\n"
        await manager.import_csv(campaign_id, csv_content)

        # Get leads and update statuses
        lead1 = await manager.get_next_pending_lead(campaign_id)
        await manager.update_lead_disposition(lead1.id, "answered", "connected")

        lead2 = await manager.get_next_pending_lead(campaign_id)
        await manager.update_lead_disposition(lead2.id, "failed", "no-answer")

        progress = await manager.get_campaign_progress(campaign_id)
        assert progress == {"pending": 1, "answered": 1, "failed": 1}

    @pytest.mark.asyncio
    async def test_empty_campaign(self, manager, campaign_id):
        progress = await manager.get_campaign_progress(campaign_id)
        assert progress == {}
