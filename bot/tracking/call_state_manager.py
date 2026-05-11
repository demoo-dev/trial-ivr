"""Per-agent call state management with async-safe concurrency controls.

Maintains a dictionary of ``CallState`` objects keyed by agent
``telegram_id``.  All reads and mutations are serialised through an
``asyncio.Lock`` to prevent race conditions when multiple agents
operate concurrently.

Requirements: 2.1, 2.2, 2.3, 2.4
"""

from __future__ import annotations

import asyncio
import copy
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Optional

logger = logging.getLogger(__name__)


@dataclass
class CallState:
    """Snapshot of an agent's active call.

    Attributes
    ----------
    call_id : str
        Unique identifier for the call (e.g. from the Conference Bridge).
    status : str
        Current call status — one of ``"ringing"``, ``"connected"``,
        ``"on-hold"``, ``"ended"``.
    agent_channel_id : str
        ARI channel ID for the agent leg.
    target_channel_id : str
        ARI channel ID for the target/lead leg.
    bridge_id : str
        ARI mixing bridge ID connecting the participants.
    start_time : datetime
        Timestamp when the call was initiated.
    trunk : str
        PJSIP trunk used for the outbound leg.
    """

    call_id: str
    status: str
    agent_channel_id: str
    target_channel_id: str
    bridge_id: str
    start_time: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    trunk: str = ""


class CallStateManager:
    """Async-safe per-agent call state tracker.

    Every agent's active call is stored in an internal dictionary keyed
    by their Telegram user ID.  Public accessors return *copies* so that
    callers never hold a reference to the internal mutable state.

    All methods acquire ``_lock`` before touching ``_states`` to
    serialise concurrent mutations (Requirement 2.2).
    """

    def __init__(self) -> None:
        self._states: Dict[int, CallState] = {}
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Mutations
    # ------------------------------------------------------------------

    async def set_state(self, telegram_id: int, state: CallState) -> None:
        """Store or replace the call state for an agent.

        Parameters
        ----------
        telegram_id : int
            The agent's Telegram user ID (Requirement 2.1).
        state : CallState
            The call state to record.
        """
        async with self._lock:
            self._states[telegram_id] = state
            logger.debug(
                "Call state set for agent %d — call_id=%s status=%s",
                telegram_id,
                state.call_id,
                state.status,
            )

    async def remove_state(self, telegram_id: int) -> None:
        """Remove the call state for an agent without affecting others.

        If no state exists for the given ``telegram_id`` the call is a
        no-op (Requirement 2.3).

        Parameters
        ----------
        telegram_id : int
            The agent's Telegram user ID.
        """
        async with self._lock:
            removed = self._states.pop(telegram_id, None)
            if removed is not None:
                logger.debug(
                    "Call state removed for agent %d (call_id=%s)",
                    telegram_id,
                    removed.call_id,
                )
            else:
                logger.debug(
                    "No call state to remove for agent %d", telegram_id
                )

    # ------------------------------------------------------------------
    # Queries — always return copies (Requirement 2.4)
    # ------------------------------------------------------------------

    async def get_state(self, telegram_id: int) -> Optional[CallState]:
        """Return a *copy* of the call state for a specific agent.

        Returns ``None`` if the agent has no active call.

        Parameters
        ----------
        telegram_id : int
            The agent's Telegram user ID.
        """
        async with self._lock:
            state = self._states.get(telegram_id)
            if state is None:
                return None
            return copy.deepcopy(state)

    async def get_all_states(self) -> Dict[int, CallState]:
        """Return a *copy* of the entire call-state dictionary.

        The returned dictionary and all ``CallState`` values are deep
        copies, so callers can freely mutate them without affecting the
        internal registry.
        """
        async with self._lock:
            return copy.deepcopy(self._states)
