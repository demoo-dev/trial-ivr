"""DTMF capture and dispatch for ARI ChannelDtmfReceived events.

Listens for ``ChannelDtmfReceived`` events on the ARI WebSocket, validates
the digit, and dispatches to a registered per-channel callback within a
500 ms timeout.

Requirements: 4.1, 4.2, 4.3, 4.4
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from bot.utils.ari_manager import ARIManager

logger = logging.getLogger(__name__)

# Valid DTMF digits per Requirement 4.4
VALID_DTMF_DIGITS = frozenset("0123456789*#")

# Maximum time (seconds) allowed for a callback to complete (Req 4.2)
CALLBACK_TIMEOUT: float = 0.5

# Type alias: callback receives (digit, channel_id)
DTMFCallback = Callable[[str, str], Awaitable[None]]


class DTMFHandler:
    """Capture DTMF events from ARI and dispatch to per-channel callbacks.

    Parameters
    ----------
    ari_manager : ARIManager
        The ARI manager whose event dispatcher we register with.
    """

    def __init__(self, ari_manager: ARIManager) -> None:
        self._ari = ari_manager
        self._callbacks: Dict[str, DTMFCallback] = {}

        # Register ourselves for ChannelDtmfReceived events
        self._ari.register_event_handler(
            "ChannelDtmfReceived", self.on_dtmf_received
        )
        logger.info("DTMFHandler registered for ChannelDtmfReceived events")

    # ------------------------------------------------------------------
    # Callback management
    # ------------------------------------------------------------------

    def register_callback(
        self, channel_id: str, callback: DTMFCallback
    ) -> None:
        """Register a DTMF callback for a specific channel.

        Parameters
        ----------
        channel_id : str
            The ARI channel identifier to listen on.
        callback : DTMFCallback
            Async callable receiving ``(digit, channel_id)``.
        """
        self._callbacks[channel_id] = callback
        logger.debug("DTMF callback registered for channel %s", channel_id)

    def unregister_callback(self, channel_id: str) -> None:
        """Remove the DTMF callback for a channel.

        Parameters
        ----------
        channel_id : str
            The ARI channel identifier to stop listening on.
        """
        removed = self._callbacks.pop(channel_id, None)
        if removed is not None:
            logger.debug("DTMF callback unregistered for channel %s", channel_id)
        else:
            logger.debug(
                "No DTMF callback to unregister for channel %s", channel_id
            )

    # ------------------------------------------------------------------
    # Event handler
    # ------------------------------------------------------------------

    async def on_dtmf_received(self, event: Dict[str, Any]) -> None:
        """Handle an ARI ``ChannelDtmfReceived`` event.

        Extracts the digit and channel ID, validates the digit, and
        dispatches to the registered callback within a 500 ms timeout.

        Parameters
        ----------
        event : dict
            The raw ARI event payload.  Expected keys:
            ``digit`` (str) and ``channel.id`` (str).
        """
        # Extract digit
        digit: Optional[str] = event.get("digit")

        # Extract channel_id from nested channel object
        channel_data = event.get("channel", {})
        channel_id: Optional[str] = (
            channel_data.get("id") if isinstance(channel_data, dict) else None
        )

        if digit is None or channel_id is None:
            logger.warning(
                "Malformed ChannelDtmfReceived event (missing digit or channel): %s",
                event,
            )
            return

        # Validate digit (Req 4.4)
        if digit not in VALID_DTMF_DIGITS:
            logger.warning(
                "Invalid DTMF digit '%s' on channel %s — discarding",
                digit,
                channel_id,
            )
            return

        # Look up callback (Req 4.3)
        callback = self._callbacks.get(channel_id)
        if callback is None:
            logger.info(
                "DTMF digit '%s' on channel %s — no callback registered, discarding",
                digit,
                channel_id,
            )
            return

        # Dispatch with 500 ms timeout (Req 4.2)
        try:
            await asyncio.wait_for(
                callback(digit, channel_id), timeout=CALLBACK_TIMEOUT
            )
            logger.debug(
                "DTMF digit '%s' dispatched for channel %s", digit, channel_id
            )
        except asyncio.TimeoutError:
            logger.warning(
                "DTMF callback for channel %s timed out after %.1f s — discarding digit '%s'",
                channel_id,
                CALLBACK_TIMEOUT,
                digit,
            )
        except Exception as exc:
            logger.error(
                "DTMF callback error for channel %s, digit '%s': %s",
                channel_id,
                digit,
                exc,
                exc_info=True,
            )
