"""Unit tests for CDR display with transfer details and conference participants.

Tests cover:
- Transfer details (type, destination, timestamp, three-party duration) render
  correctly in call history view
- Conference participant list renders from conference_participants_json
- CDRs without transfer/conference data display normally (no regression)
- Edge cases: malformed JSON, empty participants, missing fields

Requirements: 20.4
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.menus.flows.call_history_flow import (
    _display_cdrs,
    _format_conference_participants,
    _format_duration,
    _format_transfer_details,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_cdr(**overrides) -> MagicMock:
    """Build a mock CDR with sensible defaults and optional overrides."""
    cdr = MagicMock()
    cdr.call_id = overrides.get("call_id", "abcdef1234567890")
    cdr.call_start = overrides.get(
        "call_start", datetime(2025, 1, 15, 10, 30, 0, tzinfo=timezone.utc)
    )
    cdr.duration_seconds = overrides.get("duration_seconds", 120)
    cdr.disposition = overrides.get("disposition", "answered")
    cdr.agent_telegram_id = overrides.get("agent_telegram_id", 12345)

    # Transfer fields
    cdr.transfer_type = overrides.get("transfer_type", None)
    cdr.transfer_destination_telegram_id = overrides.get(
        "transfer_destination_telegram_id", None
    )
    cdr.transfer_timestamp = overrides.get("transfer_timestamp", None)
    cdr.three_party_duration_seconds = overrides.get(
        "three_party_duration_seconds", None
    )

    # Conference field
    cdr.conference_participants_json = overrides.get(
        "conference_participants_json", None
    )
    return cdr


# ---------------------------------------------------------------------------
# _format_transfer_details
# ---------------------------------------------------------------------------


class TestFormatTransferDetails:
    def test_no_transfer_returns_empty(self):
        """CDR without transfer_type should produce empty string."""
        cdr = _make_cdr()
        assert _format_transfer_details(cdr) == ""

    def test_warm_transfer_all_fields(self):
        """Warm transfer CDR should show type, destination, time, and 3-party duration."""
        ts = datetime(2025, 1, 15, 10, 35, 0, tzinfo=timezone.utc)
        cdr = _make_cdr(
            transfer_type="warm",
            transfer_destination_telegram_id=67890,
            transfer_timestamp=ts,
            three_party_duration_seconds=45,
        )
        result = _format_transfer_details(cdr)
        assert "Transfer Type: warm" in result
        assert "Transfer Destination: 67890" in result
        assert "Transfer Time: 2025-01-15 10:35:00" in result
        assert "Three-Party Duration: 45s" in result

    def test_blind_transfer_no_three_party(self):
        """Blind transfer should show type/dest/time but NOT three-party duration."""
        ts = datetime(2025, 1, 15, 10, 35, 0, tzinfo=timezone.utc)
        cdr = _make_cdr(
            transfer_type="blind",
            transfer_destination_telegram_id=67890,
            transfer_timestamp=ts,
        )
        result = _format_transfer_details(cdr)
        assert "Transfer Type: blind" in result
        assert "Transfer Destination: 67890" in result
        assert "Three-Party Duration" not in result

    def test_transfer_type_only(self):
        """Transfer with only type set should still render the type line."""
        cdr = _make_cdr(transfer_type="warm")
        result = _format_transfer_details(cdr)
        assert "Transfer Type: warm" in result
        assert "Transfer Destination" not in result


# ---------------------------------------------------------------------------
# _format_conference_participants
# ---------------------------------------------------------------------------


class TestFormatConferenceParticipants:
    def test_no_json_returns_empty(self):
        """CDR without conference_participants_json should produce empty string."""
        cdr = _make_cdr()
        assert _format_conference_participants(cdr) == ""

    def test_valid_participants(self):
        """Valid JSON array should render participant list."""
        participants = [
            {"telegram_id": 111, "joined_at": "2025-01-15 10:31:00"},
            {"telegram_id": 222, "joined_at": "2025-01-15 10:32:00"},
        ]
        cdr = _make_cdr(conference_participants_json=json.dumps(participants))
        result = _format_conference_participants(cdr)
        assert "Conference Participants:" in result
        assert "111" in result
        assert "222" in result
        assert "joined 2025-01-15 10:31:00" in result

    def test_empty_array_returns_empty(self):
        """Empty JSON array should produce empty string."""
        cdr = _make_cdr(conference_participants_json="[]")
        assert _format_conference_participants(cdr) == ""

    def test_malformed_json_returns_empty(self):
        """Malformed JSON should produce empty string (no crash)."""
        cdr = _make_cdr(conference_participants_json="{bad json")
        assert _format_conference_participants(cdr) == ""


# ---------------------------------------------------------------------------
# _display_cdrs — integration with transfer and conference details
# ---------------------------------------------------------------------------


class TestDisplayCdrsWithTransferDetails:
    @pytest.mark.asyncio
    async def test_warm_transfer_details_in_output(self):
        """CDR with warm transfer should include transfer details in displayed text."""
        ts = datetime(2025, 1, 15, 10, 35, 0, tzinfo=timezone.utc)
        cdr = _make_cdr(
            transfer_type="warm",
            transfer_destination_telegram_id=67890,
            transfer_timestamp=ts,
            three_party_duration_seconds=30,
        )
        mock_query = MagicMock()
        mock_query.edit_message_text = AsyncMock()

        await _display_cdrs([cdr], days=7, query_or_message=mock_query, is_query=True)

        mock_query.edit_message_text.assert_awaited_once()
        text = mock_query.edit_message_text.call_args.args[0]
        assert "Transfer Type: warm" in text
        assert "Transfer Destination: 67890" in text
        assert "Three-Party Duration: 30s" in text

    @pytest.mark.asyncio
    async def test_blind_transfer_details_in_output(self):
        """CDR with blind transfer should include transfer details without 3-party duration."""
        ts = datetime(2025, 1, 15, 10, 35, 0, tzinfo=timezone.utc)
        cdr = _make_cdr(
            transfer_type="blind",
            transfer_destination_telegram_id=99999,
            transfer_timestamp=ts,
        )
        mock_query = MagicMock()
        mock_query.edit_message_text = AsyncMock()

        await _display_cdrs([cdr], days=1, query_or_message=mock_query, is_query=True)

        text = mock_query.edit_message_text.call_args.args[0]
        assert "Transfer Type: blind" in text
        assert "Transfer Destination: 99999" in text
        assert "Three-Party Duration" not in text

    @pytest.mark.asyncio
    async def test_conference_participants_in_output(self):
        """CDR with conference participants should include participant list."""
        participants = [
            {"telegram_id": 111, "joined_at": "2025-01-15 10:31:00"},
            {"telegram_id": 222, "joined_at": "2025-01-15 10:32:00"},
        ]
        cdr = _make_cdr(conference_participants_json=json.dumps(participants))
        mock_query = MagicMock()
        mock_query.edit_message_text = AsyncMock()

        await _display_cdrs([cdr], days=7, query_or_message=mock_query, is_query=True)

        text = mock_query.edit_message_text.call_args.args[0]
        assert "Conference Participants:" in text
        assert "111" in text
        assert "222" in text

    @pytest.mark.asyncio
    async def test_plain_cdr_no_transfer_details(self):
        """CDR without transfer or conference data should display normally."""
        cdr = _make_cdr()
        mock_query = MagicMock()
        mock_query.edit_message_text = AsyncMock()

        await _display_cdrs([cdr], days=7, query_or_message=mock_query, is_query=True)

        text = mock_query.edit_message_text.call_args.args[0]
        assert "abcdef12…" in text
        assert "Agent 12345" in text
        assert "Transfer Type" not in text
        assert "Conference Participants" not in text

    @pytest.mark.asyncio
    async def test_empty_cdrs_shows_no_records(self):
        """Empty CDR list should show 'no records' message."""
        mock_query = MagicMock()
        mock_query.edit_message_text = AsyncMock()

        await _display_cdrs([], days=7, query_or_message=mock_query, is_query=True)

        text = mock_query.edit_message_text.call_args.args[0]
        assert "No call records found" in text

    @pytest.mark.asyncio
    async def test_display_via_reply_text(self):
        """When is_query=False, should use reply_text instead of edit_message_text."""
        ts = datetime(2025, 1, 15, 10, 35, 0, tzinfo=timezone.utc)
        cdr = _make_cdr(
            transfer_type="warm",
            transfer_destination_telegram_id=67890,
            transfer_timestamp=ts,
            three_party_duration_seconds=15,
        )
        mock_message = MagicMock()
        mock_message.reply_text = AsyncMock()

        await _display_cdrs([cdr], days=1, query_or_message=mock_message, is_query=False)

        mock_message.reply_text.assert_awaited_once()
        text = mock_message.reply_text.call_args.args[0]
        assert "Transfer Type: warm" in text
        assert "Three-Party Duration: 15s" in text
