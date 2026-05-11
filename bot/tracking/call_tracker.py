"""Real-time call tracking with CDR persistence.

Maintains an in-memory registry of all active calls, protected by an
``asyncio.Lock`` for concurrent access.  When a call ends the record is
removed from the active registry and a ``CallDetailRecord`` is persisted
to the database.

Requirements: 8.1, 8.2, 8.4, 8.5, 14.1, 18.5
"""

from __future__ import annotations

import asyncio
import copy
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

from ..database import get_session
from ..models import CallDetailRecord

logger = logging.getLogger(__name__)


@dataclass
class ActiveCallRecord:
    """Snapshot of a single active call.

    Attributes
    ----------
    call_id : str
        Unique identifier for the call.
    agent_telegram_id : int
        Telegram user ID of the agent handling the call.
    agent_phone : str
        Agent's phone number / extension.
    target_phone : str
        Dialled destination number.
    trunk : str
        PJSIP trunk used for the outbound leg.
    caller_id_used : str
        Outbound caller ID presented to the target.
    status : str
        Current call status — one of ``"ringing"``, ``"connected"``,
        ``"on-hold"``, ``"ended"``.
    start_time : datetime
        UTC timestamp when the call was initiated.
    bridge_id : str
        ARI mixing bridge ID connecting the participants.
    call_type : str
        Type of call — ``"direct"``, ``"campaign"``, or ``"ivr_bridge"``.
    transfer_type : str or None
        Transfer type if a transfer occurred — ``"warm"`` or ``"blind"``.
    transfer_destination_telegram_id : int or None
        Telegram ID of the transfer destination agent.
    transfer_timestamp : datetime or None
        UTC timestamp when the transfer was initiated.
    three_party_duration_seconds : int or None
        Duration in seconds of the three-party phase during a warm transfer.
    conference_participants_json : str or None
        JSON array of conference participant metadata.
    """

    call_id: str
    agent_telegram_id: int
    agent_phone: str
    target_phone: str
    trunk: str
    caller_id_used: str
    status: str  # ringing | connected | on-hold | ended
    start_time: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    bridge_id: str = ""
    call_type: str = "direct"  # direct | campaign | ivr_bridge
    transfer_type: Optional[str] = None  # warm | blind
    transfer_destination_telegram_id: Optional[int] = None
    transfer_timestamp: Optional[datetime] = None
    three_party_duration_seconds: Optional[int] = None
    conference_participants_json: Optional[str] = None


class CallTracker:
    """Async-safe registry of all active calls with CDR persistence.

    Every active call is stored in ``_active_calls`` keyed by its
    ``call_id``.  Public query methods return *copies* so callers never
    hold a reference to internal mutable state.

    All methods acquire ``_lock`` before touching ``_active_calls`` to
    serialise concurrent reads and writes (Requirement 8.5).
    """

    def __init__(self) -> None:
        self._active_calls: Dict[str, ActiveCallRecord] = {}
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Mutations
    # ------------------------------------------------------------------

    async def register_call(self, record: ActiveCallRecord) -> None:
        """Add a new call to the active registry.

        Parameters
        ----------
        record : ActiveCallRecord
            The call record to register.

        Raises
        ------
        ValueError
            If a call with the same ``call_id`` is already registered.
        """
        async with self._lock:
            if record.call_id in self._active_calls:
                raise ValueError(
                    f"Call {record.call_id} is already registered."
                )
            self._active_calls[record.call_id] = record
            logger.debug(
                "Call registered: call_id=%s agent=%d target=%s status=%s",
                record.call_id,
                record.agent_telegram_id,
                record.target_phone,
                record.status,
            )

    async def update_status(self, call_id: str, status: str) -> None:
        """Update the status of an active call.

        Parameters
        ----------
        call_id : str
            Identifier of the call to update.
        status : str
            New status value (``"ringing"``, ``"connected"``,
            ``"on-hold"``, or ``"ended"``).

        Raises
        ------
        KeyError
            If no active call with the given ``call_id`` exists.
        """
        async with self._lock:
            record = self._active_calls.get(call_id)
            if record is None:
                raise KeyError(f"No active call with id {call_id}")
            record.status = status
            logger.debug(
                "Call status updated: call_id=%s new_status=%s",
                call_id,
                status,
            )

    async def end_call(self, call_id: str, disposition: str) -> None:
        """End a call: remove from registry and persist a CDR.

        The call is removed from the active registry under the lock,
        then a ``CallDetailRecord`` is written to the database outside
        the lock to avoid holding it during I/O.

        Parameters
        ----------
        call_id : str
            Identifier of the call to end.
        disposition : str
            Final call outcome — e.g. ``"answered"``, ``"no-answer"``,
            ``"busy"``, ``"failed"``, ``"transferred"``.

        Raises
        ------
        KeyError
            If no active call with the given ``call_id`` exists.
        """
        # Remove from active registry while holding the lock.
        async with self._lock:
            record = self._active_calls.pop(call_id, None)
            if record is None:
                raise KeyError(f"No active call with id {call_id}")

        # Persist CDR outside the lock so DB I/O doesn't block other
        # callers.
        end_time = datetime.now(timezone.utc)
        duration = int((end_time - record.start_time).total_seconds())

        cdr = CallDetailRecord(
            call_id=record.call_id,
            agent_telegram_id=record.agent_telegram_id,
            target_number=record.target_phone,
            trunk_used=record.trunk,
            caller_id_used=record.caller_id_used,
            call_start=record.start_time,
            call_end=end_time,
            duration_seconds=duration,
            disposition=disposition,
            call_type=record.call_type,
            transfer_type=record.transfer_type,
            transfer_destination_telegram_id=record.transfer_destination_telegram_id,
            transfer_timestamp=record.transfer_timestamp,
            three_party_duration_seconds=record.three_party_duration_seconds,
            conference_participants_json=record.conference_participants_json,
        )

        try:
            async with get_session() as session:
                session.add(cdr)
                await session.commit()
            logger.info(
                "CDR persisted: call_id=%s disposition=%s duration=%ds",
                call_id,
                disposition,
                duration,
            )
        except Exception:
            logger.exception(
                "Failed to persist CDR for call_id=%s", call_id
            )
            raise

    # ------------------------------------------------------------------
    # Queries — always return copies (Requirement 8.1)
    # ------------------------------------------------------------------

    async def get_active_calls(self) -> List[ActiveCallRecord]:
        """Return a list of *copies* of all active call records."""
        async with self._lock:
            return [copy.deepcopy(r) for r in self._active_calls.values()]

    async def get_call(self, call_id: str) -> Optional[ActiveCallRecord]:
        """Return a *copy* of the active call record, or ``None``.

        Parameters
        ----------
        call_id : str
            Identifier of the call to look up.
        """
        async with self._lock:
            record = self._active_calls.get(call_id)
            if record is None:
                return None
            return copy.deepcopy(record)

    async def get_active_call_by_id(
        self, call_id: str
    ) -> Optional[ActiveCallRecord]:
        """Convenience alias for :meth:`get_call`.

        Parameters
        ----------
        call_id : str
            Identifier of the call to look up.
        """
        return await self.get_call(call_id)
