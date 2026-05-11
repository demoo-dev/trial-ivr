"""
Lead list management for Trial Call Center Bot.

Provides the ``LeadManager`` class for importing, querying, and updating
leads within dialing campaigns.  CSV imports validate E.164 phone numbers,
deduplicate within the campaign, and return a summary of the operation.

Extra CSV columns beyond ``phone_number`` and ``name`` are preserved in
the ``custom_data`` JSON field on each Lead, enabling per-lead TTS
placeholder substitution for campaign scripts.

Requirements: 7.1, 7.2, 7.3, 7.4, 7.5
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional

from sqlalchemy import func, select

from ..database import get_session
from ..models import Lead

logger = logging.getLogger(__name__)

# E.164 pattern: '+' followed by 1-15 digits, first digit non-zero
_E164_PATTERN = re.compile(r"^\+[1-9]\d{1,14}$")
_PHONE_COLUMNS = ("phone_number", "phone", "number", "mobile", "cell")


def _extract_phone(row: Dict[str, str]) -> str:
    """Return a phone value from common CSV column names."""
    normalized = {
        (key or "").strip().lower().replace(" ", "_"): value
        for key, value in row.items()
    }
    for column in _PHONE_COLUMNS:
        value = normalized.get(column)
        if value:
            return value.strip()
    return ""


def _normalize_phone(raw_phone: str) -> Optional[str]:
    """Normalize common US phone formats to E.164 for storage."""
    raw_phone = raw_phone.strip()
    if _E164_PATTERN.match(raw_phone):
        return raw_phone

    digits = re.sub(r"\D", "", raw_phone)
    if len(digits) == 10 and digits[0] in "23456789":
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    return None


@dataclass
class ImportSummary:
    """Result of a CSV lead import operation."""

    imported: int
    rejected: int
    duplicates: int


class LeadManager:
    """Manages lead list CRUD operations backed by async DB sessions.

    All public methods acquire their own async session via
    ``database.get_session()`` so callers do not need to manage
    transactions.
    """

    # ------------------------------------------------------------------
    # CSV Import
    # ------------------------------------------------------------------

    async def import_csv(
        self,
        campaign_id: int,
        file_content: str,
    ) -> ImportSummary:
        """Parse a CSV string, validate phone numbers, deduplicate, and
        insert valid leads into the database.

        The CSV must contain a phone column. Supported names are
        ``phone_number``, ``phone``, ``number``, ``mobile``, or ``cell``.
        US 10/11-digit values are normalized to E.164. An optional
        ``name`` column is also recognised. All other columns are stored
        as JSON in the ``custom_data`` field for use as TTS template
        placeholders during campaign dialing.

        Parameters
        ----------
        campaign_id:
            The campaign to associate imported leads with.
        file_content:
            Raw CSV text (including header row).

        Returns
        -------
        ImportSummary
            Counts of imported, rejected (invalid E.164), and duplicate
            rows.
        """
        # Header-less files (one phone per line) are common when users
        # paste a list. Detect them by checking whether the first line
        # contains any recognised column name; if not, prepend a synthetic
        # header so DictReader treats every line as a phone number.
        first_line = file_content.split("\n", 1)[0].lower()
        recognised = {*_PHONE_COLUMNS, "name"}
        if not any(col in first_line for col in recognised):
            file_content = "phone_number\n" + file_content

        reader = csv.DictReader(io.StringIO(file_content))

        imported = 0
        rejected = 0
        duplicates = 0

        # Reserved column names that are handled separately
        _RESERVED = {*_PHONE_COLUMNS, "name"}

        # Track phone numbers seen in *this* import to handle intra-file
        # duplicates as well as existing DB duplicates.
        seen_in_file: set[str] = set()
        leads_to_insert: list[Lead] = []

        for row in reader:
            raw_phone = _extract_phone(row)
            phone_number = _normalize_phone(raw_phone)

            if phone_number is None:
                rejected += 1
                continue

            # Intra-file deduplication
            if phone_number in seen_in_file:
                duplicates += 1
                continue
            seen_in_file.add(phone_number)

            name = (row.get("name") or "").strip() or None

            # Capture all extra columns as custom_data for TTS placeholders
            extra = {
                k.strip(): v.strip()
                for k, v in row.items()
                if k and k.strip().lower() not in _RESERVED and v and v.strip()
            }
            custom_data_json = json.dumps(extra) if extra else None

            leads_to_insert.append(
                Lead(
                    campaign_id=campaign_id,
                    phone_number=phone_number,
                    name=name,
                    custom_data=custom_data_json,
                    status="pending",
                )
            )

        # Deduplicate against existing leads in the same campaign
        if leads_to_insert:
            async with get_session() as session:
                # Fetch existing phone numbers for this campaign
                result = await session.execute(
                    select(Lead.phone_number).where(
                        Lead.campaign_id == campaign_id
                    )
                )
                existing_phones: set[str] = {
                    row[0] for row in result.all() if row[0]
                }

                for lead in leads_to_insert:
                    if lead.phone_number in existing_phones:
                        duplicates += 1
                    else:
                        session.add(lead)
                        existing_phones.add(lead.phone_number)
                        imported += 1

                await session.commit()

        logger.info(
            "CSV import for campaign %d: imported=%d, rejected=%d, duplicates=%d",
            campaign_id,
            imported,
            rejected,
            duplicates,
        )
        return ImportSummary(
            imported=imported,
            rejected=rejected,
            duplicates=duplicates,
        )

    # ------------------------------------------------------------------
    # Lead queries
    # ------------------------------------------------------------------

    async def get_next_pending_lead(
        self,
        campaign_id: int,
    ) -> Optional[Lead]:
        """Fetch the next lead with status ``'pending'`` for a campaign.

        Returns ``None`` when no pending leads remain.
        """
        async with get_session() as session:
            result = await session.execute(
                select(Lead)
                .where(
                    Lead.campaign_id == campaign_id,
                    Lead.status == "pending",
                )
                .order_by(Lead.id)
                .limit(1)
            )
            return result.scalars().first()

    async def get_pending_leads_batch(
        self,
        campaign_id: int,
        batch_size: int = 500,
        offset: int = 0,
    ) -> List[Lead]:
        """Fetch a batch of pending leads for a campaign using pagination.

        Uses the composite index on ``(campaign_id, status)`` for
        efficient queries on large lead lists (100k+).

        Parameters
        ----------
        campaign_id:
            The campaign to fetch leads for.
        batch_size:
            Maximum number of leads to return (default 500).
        offset:
            Number of leads to skip before returning results (default 0).

        Returns
        -------
        list[Lead]
            A list of pending leads ordered by ``id``, up to
            ``batch_size`` entries.

        Requirements: 16.3, 16.4, 24.3, 24.5
        """
        async with get_session() as session:
            result = await session.execute(
                select(Lead)
                .where(
                    Lead.campaign_id == campaign_id,
                    Lead.status == "pending",
                )
                .order_by(Lead.id)
                .limit(batch_size)
                .offset(offset)
            )
            return list(result.scalars().all())

    async def get_callback_queue(
        self,
        campaign_id: int,
    ) -> List[Lead]:
        """Return leads with ``callback_requested`` status for a campaign.

        Results are ordered by ``callback_requested_at`` ascending so
        the oldest callback requests are returned first.  Uses the
        composite index on ``(campaign_id, status)`` for efficient
        filtering.

        Parameters
        ----------
        campaign_id:
            The campaign to fetch callback leads for.

        Returns
        -------
        list[Lead]
            Leads with ``callback_requested`` status, ordered by
            ``callback_requested_at``.

        Requirements: 17.4, 24.5
        """
        async with get_session() as session:
            result = await session.execute(
                select(Lead)
                .where(
                    Lead.campaign_id == campaign_id,
                    Lead.status == "callback_requested",
                )
                .order_by(Lead.callback_requested_at.asc())
            )
            return list(result.scalars().all())

    # ------------------------------------------------------------------
    # Lead disposition updates
    # ------------------------------------------------------------------

    async def update_lead_disposition(
        self,
        lead_id: int,
        status: str,
        disposition: Optional[str] = None,
    ) -> None:
        """Update a lead's status and disposition with timestamps.

        Sets ``dialed_at`` when the status transitions to ``'dialed'``
        and ``completed_at`` for any terminal status (``'answered'``,
        ``'no-response'``, ``'failed'``, ``'completed'``).

        Parameters
        ----------
        lead_id:
            Primary key of the lead to update.
        status:
            New status value.
        disposition:
            Optional detailed disposition string.
        """
        now = datetime.now(timezone.utc)

        async with get_session() as session:
            result = await session.execute(
                select(Lead).where(Lead.id == lead_id)
            )
            lead = result.scalars().first()
            if lead is None:
                logger.warning("update_lead_disposition: lead %d not found", lead_id)
                return

            lead.status = status
            if disposition is not None:
                lead.disposition = disposition

            if status == "dialed" and lead.dialed_at is None:
                lead.dialed_at = now

            if status in ("answered", "no-response", "failed", "completed"):
                lead.completed_at = now

            if status == "callback_requested" and lead.callback_requested_at is None:
                lead.callback_requested_at = now

            await session.commit()

        logger.debug(
            "Lead %d updated: status=%s, disposition=%s",
            lead_id,
            status,
            disposition,
        )

    # ------------------------------------------------------------------
    # Campaign progress
    # ------------------------------------------------------------------

    async def get_campaign_progress(
        self,
        campaign_id: int,
    ) -> Dict[str, int]:
        """Return lead counts grouped by status for a campaign.

        Returns
        -------
        dict
            Mapping of status string to count, e.g.
            ``{"pending": 10, "dialed": 5, "answered": 3}``.
        """
        async with get_session() as session:
            result = await session.execute(
                select(Lead.status, func.count(Lead.id))
                .where(Lead.campaign_id == campaign_id)
                .group_by(Lead.status)
            )
            return {status: count for status, count in result.all()}
