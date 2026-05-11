"""Unit tests for bot.tracking.call_tracker — real-time call tracking with CDR persistence.

Tests cover:
- register_call, update_status, get_active_calls, get_call lifecycle
- end_call with CDR persistence (mocked database session)
- Duplicate call_id raises ValueError
- Unknown call_id raises KeyError
- Concurrent access safety via asyncio.Lock
- Query methods return deep copies (not internal references)
- call_type field persists correctly in CDR (Req 3.2)
- Transfer metadata fields persist in CDR (Req 20.1, 20.2, 20.3)
- get_active_call_by_id convenience alias
- conference_participants_json persists in CDR

Requirements: 2.2, 3.2, 4.2, 4.3, 8.2, 14.1, 20.1, 20.2, 20.3
"""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.tracking.call_tracker import ActiveCallRecord, CallTracker


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_record(
    call_id: str = "call-1",
    agent_telegram_id: int = 100,
    agent_phone: str = "+15551000001",
    target_phone: str = "+15559000001",
    trunk: str = "main-trunk",
    caller_id_used: str = "+15551000001",
    status: str = "ringing",
    bridge_id: str = "bridge-1",
    start_time: datetime | None = None,
    call_type: str = "direct",
    transfer_type: str | None = None,
    transfer_destination_telegram_id: int | None = None,
    transfer_timestamp: datetime | None = None,
    three_party_duration_seconds: int | None = None,
    conference_participants_json: str | None = None,
) -> ActiveCallRecord:
    """Build an ActiveCallRecord with sensible defaults."""
    return ActiveCallRecord(
        call_id=call_id,
        agent_telegram_id=agent_telegram_id,
        agent_phone=agent_phone,
        target_phone=target_phone,
        trunk=trunk,
        caller_id_used=caller_id_used,
        status=status,
        start_time=start_time or datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc),
        bridge_id=bridge_id,
        call_type=call_type,
        transfer_type=transfer_type,
        transfer_destination_telegram_id=transfer_destination_telegram_id,
        transfer_timestamp=transfer_timestamp,
        three_party_duration_seconds=three_party_duration_seconds,
        conference_participants_json=conference_participants_json,
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def tracker() -> CallTracker:
    """Create a fresh CallTracker."""
    return CallTracker()


# ---------------------------------------------------------------------------
# ActiveCallRecord dataclass
# ---------------------------------------------------------------------------

class TestActiveCallRecordDataclass:
    def test_fields_stored(self):
        """ActiveCallRecord should store all provided fields."""
        ts = datetime(2025, 6, 15, 10, 30, 0, tzinfo=timezone.utc)
        record = ActiveCallRecord(
            call_id="c1",
            agent_telegram_id=42,
            agent_phone="+1111",
            target_phone="+2222",
            trunk="red-trunk",
            caller_id_used="+1111",
            status="connected",
            start_time=ts,
            bridge_id="br-1",
        )
        assert record.call_id == "c1"
        assert record.agent_telegram_id == 42
        assert record.agent_phone == "+1111"
        assert record.target_phone == "+2222"
        assert record.trunk == "red-trunk"
        assert record.caller_id_used == "+1111"
        assert record.status == "connected"
        assert record.start_time == ts
        assert record.bridge_id == "br-1"

    def test_defaults(self):
        """start_time defaults to utcnow and bridge_id defaults to empty string."""
        record = ActiveCallRecord(
            call_id="c1",
            agent_telegram_id=1,
            agent_phone="+1",
            target_phone="+2",
            trunk="t",
            caller_id_used="+1",
            status="ringing",
        )
        assert isinstance(record.start_time, datetime)
        assert record.bridge_id == ""

    def test_new_field_defaults(self):
        """New fields should have correct defaults (Req 3.2, 20.1, 20.2, 20.3)."""
        record = ActiveCallRecord(
            call_id="c1",
            agent_telegram_id=1,
            agent_phone="+1",
            target_phone="+2",
            trunk="t",
            caller_id_used="+1",
            status="ringing",
        )
        assert record.call_type == "direct"
        assert record.transfer_type is None
        assert record.transfer_destination_telegram_id is None
        assert record.transfer_timestamp is None
        assert record.three_party_duration_seconds is None
        assert record.conference_participants_json is None

    def test_new_fields_stored(self):
        """New fields should store provided values."""
        ts = datetime(2025, 6, 15, 10, 30, 0, tzinfo=timezone.utc)
        record = ActiveCallRecord(
            call_id="c1",
            agent_telegram_id=42,
            agent_phone="+1111",
            target_phone="+2222",
            trunk="red-trunk",
            caller_id_used="+1111",
            status="connected",
            start_time=ts,
            bridge_id="br-1",
            call_type="ivr_bridge",
            transfer_type="warm",
            transfer_destination_telegram_id=99,
            transfer_timestamp=ts,
            three_party_duration_seconds=45,
            conference_participants_json='[{"telegram_id": 99}]',
        )
        assert record.call_type == "ivr_bridge"
        assert record.transfer_type == "warm"
        assert record.transfer_destination_telegram_id == 99
        assert record.transfer_timestamp == ts
        assert record.three_party_duration_seconds == 45
        assert record.conference_participants_json == '[{"telegram_id": 99}]'


# ---------------------------------------------------------------------------
# register_call / get_call
# ---------------------------------------------------------------------------

class TestRegisterAndGetCall:
    @pytest.mark.asyncio
    async def test_register_and_get(self, tracker: CallTracker):
        """Registering a call should make it retrievable via get_call."""
        record = _make_record(call_id="call-42")
        await tracker.register_call(record)

        result = await tracker.get_call("call-42")
        assert result is not None
        assert result.call_id == "call-42"

    @pytest.mark.asyncio
    async def test_get_nonexistent_returns_none(self, tracker: CallTracker):
        """get_call for an unknown call_id should return None."""
        result = await tracker.get_call("nonexistent")
        assert result is None

    @pytest.mark.asyncio
    async def test_duplicate_call_id_raises_value_error(self, tracker: CallTracker):
        """Registering a call with an existing call_id should raise ValueError."""
        await tracker.register_call(_make_record(call_id="dup"))

        with pytest.raises(ValueError, match="already registered"):
            await tracker.register_call(_make_record(call_id="dup"))

    @pytest.mark.asyncio
    async def test_multiple_calls(self, tracker: CallTracker):
        """Multiple calls with different IDs should coexist independently."""
        await tracker.register_call(_make_record(call_id="c1", agent_telegram_id=1))
        await tracker.register_call(_make_record(call_id="c2", agent_telegram_id=2))

        r1 = await tracker.get_call("c1")
        r2 = await tracker.get_call("c2")
        assert r1 is not None and r1.call_id == "c1"
        assert r2 is not None and r2.call_id == "c2"


# ---------------------------------------------------------------------------
# update_status
# ---------------------------------------------------------------------------

class TestUpdateStatus:
    @pytest.mark.asyncio
    async def test_update_status(self, tracker: CallTracker):
        """update_status should change the call's status."""
        await tracker.register_call(_make_record(call_id="c1", status="ringing"))
        await tracker.update_status("c1", "connected")

        result = await tracker.get_call("c1")
        assert result is not None
        assert result.status == "connected"

    @pytest.mark.asyncio
    async def test_update_unknown_call_raises_key_error(self, tracker: CallTracker):
        """update_status for an unknown call_id should raise KeyError."""
        with pytest.raises(KeyError, match="No active call"):
            await tracker.update_status("nonexistent", "connected")

    @pytest.mark.asyncio
    async def test_update_multiple_times(self, tracker: CallTracker):
        """Status can be updated multiple times in sequence."""
        await tracker.register_call(_make_record(call_id="c1", status="ringing"))

        await tracker.update_status("c1", "connected")
        await tracker.update_status("c1", "on-hold")
        await tracker.update_status("c1", "connected")

        result = await tracker.get_call("c1")
        assert result is not None
        assert result.status == "connected"


# ---------------------------------------------------------------------------
# get_active_calls
# ---------------------------------------------------------------------------

class TestGetActiveCalls:
    @pytest.mark.asyncio
    async def test_empty_tracker(self, tracker: CallTracker):
        """get_active_calls on an empty tracker should return an empty list."""
        result = await tracker.get_active_calls()
        assert result == []

    @pytest.mark.asyncio
    async def test_returns_all_active(self, tracker: CallTracker):
        """get_active_calls should return all registered calls."""
        await tracker.register_call(_make_record(call_id="c1"))
        await tracker.register_call(_make_record(call_id="c2"))
        await tracker.register_call(_make_record(call_id="c3"))

        result = await tracker.get_active_calls()
        call_ids = {r.call_id for r in result}
        assert call_ids == {"c1", "c2", "c3"}


# ---------------------------------------------------------------------------
# Copy semantics
# ---------------------------------------------------------------------------

class TestCopySemantics:
    @pytest.mark.asyncio
    async def test_get_call_returns_copy(self, tracker: CallTracker):
        """get_call must return a copy — mutating it should not affect internal state."""
        await tracker.register_call(_make_record(call_id="c1", status="ringing"))

        copy = await tracker.get_call("c1")
        assert copy is not None
        copy.status = "MUTATED"

        original = await tracker.get_call("c1")
        assert original is not None
        assert original.status == "ringing"

    @pytest.mark.asyncio
    async def test_get_active_calls_returns_copies(self, tracker: CallTracker):
        """get_active_calls must return copies — mutating them should not affect internal state."""
        await tracker.register_call(_make_record(call_id="c1", status="ringing"))

        calls = await tracker.get_active_calls()
        calls[0].status = "MUTATED"

        original = await tracker.get_call("c1")
        assert original is not None
        assert original.status == "ringing"


# ---------------------------------------------------------------------------
# end_call with CDR persistence (Requirement 14.1)
# ---------------------------------------------------------------------------

class TestEndCall:
    @pytest.mark.asyncio
    async def test_end_call_removes_from_active(self, tracker: CallTracker):
        """end_call should remove the call from the active registry."""
        await tracker.register_call(_make_record(call_id="c1"))

        # Mock the database session used by end_call
        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await tracker.end_call("c1", "answered")

        result = await tracker.get_call("c1")
        assert result is None

    @pytest.mark.asyncio
    async def test_end_call_persists_cdr(self, tracker: CallTracker):
        """end_call should persist a CallDetailRecord to the database (Req 14.1)."""
        record = _make_record(
            call_id="c1",
            agent_telegram_id=100,
            target_phone="+15559000001",
            trunk="main-trunk",
            caller_id_used="+15551000001",
        )
        await tracker.register_call(record)

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await tracker.end_call("c1", "answered")

        # Verify session.add was called with a CallDetailRecord
        mock_session.add.assert_called_once()
        cdr = mock_session.add.call_args[0][0]

        from bot.models import CallDetailRecord
        assert isinstance(cdr, CallDetailRecord)
        assert cdr.call_id == "c1"
        assert cdr.agent_telegram_id == 100
        assert cdr.target_number == "+15559000001"
        assert cdr.trunk_used == "main-trunk"
        assert cdr.caller_id_used == "+15551000001"
        assert cdr.disposition == "answered"
        assert cdr.duration_seconds >= 0
        assert cdr.call_start is not None
        assert cdr.call_end is not None

        mock_session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_end_call_unknown_raises_key_error(self, tracker: CallTracker):
        """end_call for an unknown call_id should raise KeyError."""
        with pytest.raises(KeyError, match="No active call"):
            await tracker.end_call("nonexistent", "answered")

    @pytest.mark.asyncio
    async def test_end_call_db_error_propagates(self, tracker: CallTracker):
        """If CDR persistence fails, the exception should propagate."""
        await tracker.register_call(_make_record(call_id="c1"))

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock(side_effect=RuntimeError("DB down"))
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            with pytest.raises(RuntimeError, match="DB down"):
                await tracker.end_call("c1", "failed")

        # Call should still be removed from active registry (removed before DB write)
        result = await tracker.get_call("c1")
        assert result is None

    @pytest.mark.asyncio
    async def test_end_call_does_not_affect_other_calls(self, tracker: CallTracker):
        """Ending one call should not affect other active calls."""
        await tracker.register_call(_make_record(call_id="c1"))
        await tracker.register_call(_make_record(call_id="c2"))

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await tracker.end_call("c1", "answered")

        # c2 should still be active
        r2 = await tracker.get_call("c2")
        assert r2 is not None and r2.call_id == "c2"

        # c1 should be gone
        r1 = await tracker.get_call("c1")
        assert r1 is None


# ---------------------------------------------------------------------------
# Concurrent access (Requirement 8.5 / 2.2)
# ---------------------------------------------------------------------------

class TestConcurrency:
    @pytest.mark.asyncio
    async def test_concurrent_register_calls(self, tracker: CallTracker):
        """Concurrent register_call operations for different call_ids should all persist."""
        async def register(call_id: str) -> None:
            await tracker.register_call(
                _make_record(call_id=call_id, agent_telegram_id=int(call_id.split("-")[1]))
            )

        await asyncio.gather(*(register(f"c-{i}") for i in range(100)))

        calls = await tracker.get_active_calls()
        assert len(calls) == 100

    @pytest.mark.asyncio
    async def test_concurrent_register_and_end(self, tracker: CallTracker):
        """Concurrent register and end operations should not corrupt state."""
        # Pre-register calls
        for i in range(50):
            await tracker.register_call(_make_record(call_id=f"c-{i}"))

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        async def end_call(call_id: str) -> None:
            with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
                await tracker.end_call(call_id, "answered")

        # End all 50 calls concurrently
        await asyncio.gather(*(end_call(f"c-{i}") for i in range(50)))

        calls = await tracker.get_active_calls()
        assert len(calls) == 0

    @pytest.mark.asyncio
    async def test_concurrent_update_status(self, tracker: CallTracker):
        """Concurrent status updates on different calls should not interfere."""
        for i in range(20):
            await tracker.register_call(_make_record(call_id=f"c-{i}", status="ringing"))

        async def update(call_id: str) -> None:
            await tracker.update_status(call_id, "connected")
            await asyncio.sleep(0)  # yield to event loop
            await tracker.update_status(call_id, "on-hold")

        await asyncio.gather(*(update(f"c-{i}") for i in range(20)))

        for i in range(20):
            result = await tracker.get_call(f"c-{i}")
            assert result is not None
            assert result.status == "on-hold"


# ---------------------------------------------------------------------------
# get_active_call_by_id convenience alias
# ---------------------------------------------------------------------------

class TestGetActiveCallById:
    @pytest.mark.asyncio
    async def test_alias_returns_same_as_get_call(self, tracker: CallTracker):
        """get_active_call_by_id should return the same result as get_call."""
        await tracker.register_call(_make_record(call_id="c1", agent_telegram_id=42))

        result_alias = await tracker.get_active_call_by_id("c1")
        result_direct = await tracker.get_call("c1")

        assert result_alias is not None
        assert result_direct is not None
        assert result_alias.call_id == result_direct.call_id
        assert result_alias.agent_telegram_id == result_direct.agent_telegram_id

    @pytest.mark.asyncio
    async def test_alias_returns_none_for_unknown(self, tracker: CallTracker):
        """get_active_call_by_id should return None for unknown call_id."""
        result = await tracker.get_active_call_by_id("nonexistent")
        assert result is None


# ---------------------------------------------------------------------------
# CDR persistence of call_type field (Requirement 3.2)
# ---------------------------------------------------------------------------

class TestCallTypeCDRPersistence:
    @pytest.mark.asyncio
    async def test_call_type_direct_persists(self, tracker: CallTracker):
        """end_call should persist call_type='direct' (default) in CDR."""
        record = _make_record(call_id="ct-1", call_type="direct")
        await tracker.register_call(record)

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await tracker.end_call("ct-1", "answered")

        cdr = mock_session.add.call_args[0][0]
        from bot.models import CallDetailRecord
        assert isinstance(cdr, CallDetailRecord)
        assert cdr.call_type == "direct"

    @pytest.mark.asyncio
    async def test_call_type_campaign_persists(self, tracker: CallTracker):
        """end_call should persist call_type='campaign' in CDR."""
        record = _make_record(call_id="ct-2", call_type="campaign")
        await tracker.register_call(record)

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await tracker.end_call("ct-2", "answered")

        cdr = mock_session.add.call_args[0][0]
        assert cdr.call_type == "campaign"

    @pytest.mark.asyncio
    async def test_call_type_ivr_bridge_persists(self, tracker: CallTracker):
        """end_call should persist call_type='ivr_bridge' in CDR (Req 3.2)."""
        record = _make_record(call_id="ct-3", call_type="ivr_bridge")
        await tracker.register_call(record)

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await tracker.end_call("ct-3", "answered")

        cdr = mock_session.add.call_args[0][0]
        assert cdr.call_type == "ivr_bridge"


# ---------------------------------------------------------------------------
# CDR persistence of transfer metadata (Requirements 20.1, 20.2, 20.3)
# ---------------------------------------------------------------------------

class TestTransferMetadataCDRPersistence:
    @pytest.mark.asyncio
    async def test_blind_transfer_fields_persist(self, tracker: CallTracker):
        """end_call should persist blind transfer metadata in CDR (Req 20.1)."""
        transfer_ts = datetime(2025, 7, 1, 14, 30, 0, tzinfo=timezone.utc)
        record = _make_record(
            call_id="tr-1",
            transfer_type="blind",
            transfer_destination_telegram_id=200,
            transfer_timestamp=transfer_ts,
        )
        await tracker.register_call(record)

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await tracker.end_call("tr-1", "transferred")

        cdr = mock_session.add.call_args[0][0]
        from bot.models import CallDetailRecord
        assert isinstance(cdr, CallDetailRecord)
        assert cdr.transfer_type == "blind"
        assert cdr.transfer_destination_telegram_id == 200
        assert cdr.transfer_timestamp == transfer_ts
        assert cdr.three_party_duration_seconds is None

    @pytest.mark.asyncio
    async def test_warm_transfer_fields_persist(self, tracker: CallTracker):
        """end_call should persist warm transfer metadata including three_party_duration (Req 20.2)."""
        transfer_ts = datetime(2025, 7, 1, 14, 30, 0, tzinfo=timezone.utc)
        record = _make_record(
            call_id="tr-2",
            transfer_type="warm",
            transfer_destination_telegram_id=300,
            transfer_timestamp=transfer_ts,
            three_party_duration_seconds=120,
        )
        await tracker.register_call(record)

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await tracker.end_call("tr-2", "transferred")

        cdr = mock_session.add.call_args[0][0]
        assert cdr.transfer_type == "warm"
        assert cdr.transfer_destination_telegram_id == 300
        assert cdr.transfer_timestamp == transfer_ts
        assert cdr.three_party_duration_seconds == 120

    @pytest.mark.asyncio
    async def test_conference_participants_json_persists(self, tracker: CallTracker):
        """end_call should persist conference_participants_json in CDR (Req 20.3)."""
        participants = '[{"telegram_id": 200, "joined_at": "2025-07-01T14:30:00Z"}, {"telegram_id": 300, "joined_at": "2025-07-01T14:31:00Z"}]'
        record = _make_record(
            call_id="tr-3",
            conference_participants_json=participants,
        )
        await tracker.register_call(record)

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await tracker.end_call("tr-3", "answered")

        cdr = mock_session.add.call_args[0][0]
        assert cdr.conference_participants_json == participants

    @pytest.mark.asyncio
    async def test_no_transfer_fields_default_to_none(self, tracker: CallTracker):
        """end_call with no transfer metadata should persist None for all transfer fields."""
        record = _make_record(call_id="tr-4")
        await tracker.register_call(record)

        mock_session = AsyncMock()
        mock_session.add = MagicMock()
        mock_session.commit = AsyncMock()
        mock_session.rollback = AsyncMock()
        mock_session.close = AsyncMock()

        mock_ctx = AsyncMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_session)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch("bot.tracking.call_tracker.get_session", return_value=mock_ctx):
            await tracker.end_call("tr-4", "answered")

        cdr = mock_session.add.call_args[0][0]
        assert cdr.call_type == "direct"
        assert cdr.transfer_type is None
        assert cdr.transfer_destination_telegram_id is None
        assert cdr.transfer_timestamp is None
        assert cdr.three_party_duration_seconds is None
        assert cdr.conference_participants_json is None
