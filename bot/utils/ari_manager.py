"""
Enhanced ARI (Asterisk REST Interface) manager with WebSocket event handling,
automatic reconnection, event dispatching, and extended telephony operations.

Provides:
- WebSocket connection to Stasis app for real-time events
  (StasisStart, StasisEnd, ChannelDtmfReceived, PlaybackFinished)
- REST methods: play_media, mute/unmute, start/stop recording, hangup
- Automatic reconnection with exponential backoff (1s → 30s)
- Event dispatcher: register callbacks by event type, dispatch incoming events

Requirements: 4.1, 5.2, 9.3, 9.4, 9.8, 15.1, 18.3
"""

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional

import aiohttp

logger = logging.getLogger(__name__)

# Type alias for event handler callbacks
EventCallback = Callable[[Dict[str, Any]], Awaitable[None]]


class ARIManager:
    """ARI client with WebSocket event streaming and REST operations.

    Parameters
    ----------
    url : str
        Base URL of the ARI server, e.g. ``http://localhost:8088``.
    username : str
        ARI username.
    password : str
        ARI password.
    app_name : str
        Stasis application name (default ``"trial_ccaas"``).
    """

    # Reconnection parameters
    _BACKOFF_BASE: float = 1.0
    _BACKOFF_MAX: float = 30.0
    _BACKOFF_FACTOR: float = 2.0

    def __init__(
        self,
        url: str,
        username: str,
        password: str,
        app_name: str = "trial_ccaas",
    ) -> None:
        self.url = url.rstrip("/")
        self.username = username
        self.password = password
        self.app_name = app_name

        # REST / HTTP session
        self._http_session: Optional[aiohttp.ClientSession] = None

        # WebSocket state
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._ws_task: Optional[asyncio.Task] = None
        self._running: bool = False

        # Event dispatcher: event_type -> list of callbacks
        self._event_handlers: Dict[str, List[EventCallback]] = {}

        # Legacy bridge tracking (kept for backward compatibility)
        self.active_bridges: Dict[str, Any] = {}

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _auth(self) -> aiohttp.BasicAuth:
        return aiohttp.BasicAuth(self.username, self.password)

    async def _ensure_http_session(self) -> aiohttp.ClientSession:
        if self._http_session is None or self._http_session.closed:
            self._http_session = aiohttp.ClientSession()
        return self._http_session

    async def _request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> Optional[Dict[str, Any]]:
        """Send an authenticated REST request to ARI and return the JSON body."""
        session = await self._ensure_http_session()
        url = f"{self.url}{path}"
        try:
            async with session.request(
                method, url, auth=self._auth(), **kwargs
            ) as resp:
                if resp.status >= 400:
                    body = await resp.text()
                    logger.error(
                        "ARI %s %s returned %s: %s", method, path, resp.status, body
                    )
                    return None
                if resp.content_type == "application/json":
                    return await resp.json()
                return {}
        except Exception as exc:
            logger.error("ARI request %s %s failed: %s", method, path, exc)
            return None

    # ------------------------------------------------------------------
    # Connection / lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> bool:
        """Establish the HTTP session and start the WebSocket listener."""
        try:
            await self._ensure_http_session()
            self._running = True
            self._ws_task = asyncio.create_task(self._ws_loop())
            logger.info("ARI manager started (app=%s)", self.app_name)
            return True
        except Exception as exc:
            logger.error("Failed to start ARI manager: %s", exc)
            return False

    async def disconnect(self) -> None:
        """Gracefully shut down the WebSocket and HTTP session."""
        self._running = False
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        if self._ws_task is not None:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
        if self._http_session is not None and not self._http_session.closed:
            await self._http_session.close()
        logger.info("ARI manager disconnected")

    # ------------------------------------------------------------------
    # WebSocket event loop with exponential backoff reconnection
    # ------------------------------------------------------------------

    async def _ws_loop(self) -> None:
        """Connect to the ARI WebSocket and read events in a loop.

        On disconnect, reconnects with exponential backoff (1 s → 30 s).
        """
        backoff = self._BACKOFF_BASE
        ws_url = (
            f"{self.url}/ari/events"
            f"?api_key={self.username}:{self.password}"
            f"&app={self.app_name}"
        )

        while self._running:
            try:
                session = await self._ensure_http_session()
                self._ws = await session.ws_connect(ws_url)
                logger.info("ARI WebSocket connected to %s", self.app_name)
                backoff = self._BACKOFF_BASE  # reset on successful connect

                async for msg in self._ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        try:
                            event = json.loads(msg.data)
                            await self._dispatch_event(event)
                        except json.JSONDecodeError:
                            logger.warning("Non-JSON ARI WS message: %s", msg.data)
                    elif msg.type == aiohttp.WSMsgType.ERROR:
                        logger.error(
                            "ARI WS error: %s", self._ws.exception()
                        )
                        break
                    elif msg.type in (
                        aiohttp.WSMsgType.CLOSE,
                        aiohttp.WSMsgType.CLOSING,
                        aiohttp.WSMsgType.CLOSED,
                    ):
                        break

                logger.warning("ARI WebSocket disconnected")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("ARI WebSocket error: %s", exc)

            if not self._running:
                break

            logger.info("Reconnecting ARI WebSocket in %.1f s …", backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * self._BACKOFF_FACTOR, self._BACKOFF_MAX)

    # ------------------------------------------------------------------
    # Event dispatcher
    # ------------------------------------------------------------------

    def register_event_handler(
        self, event_type: str, callback: EventCallback
    ) -> None:
        """Register a callback for a specific ARI event type.

        Parameters
        ----------
        event_type : str
            ARI event type, e.g. ``"StasisStart"``, ``"ChannelDtmfReceived"``.
        callback : EventCallback
            Async callable receiving the full event dict.
        """
        self._event_handlers.setdefault(event_type, []).append(callback)
        logger.debug("Registered handler for ARI event '%s'", event_type)

    def unregister_event_handler(
        self, event_type: str, callback: EventCallback
    ) -> None:
        """Remove a previously registered callback for an event type."""
        handlers = self._event_handlers.get(event_type, [])
        try:
            handlers.remove(callback)
            logger.debug("Unregistered handler for ARI event '%s'", event_type)
        except ValueError:
            pass

    async def _dispatch_event(self, event: Dict[str, Any]) -> None:
        """Route an incoming ARI event to all registered handlers."""
        event_type = event.get("type", "")
        handlers = self._event_handlers.get(event_type, [])
        if not handlers:
            logger.debug("No handlers for ARI event '%s'", event_type)
            return

        for handler in handlers:
            try:
                await handler(event)
            except Exception as exc:
                logger.error(
                    "Error in handler for ARI event '%s': %s",
                    event_type,
                    exc,
                    exc_info=True,
                )

    # ------------------------------------------------------------------
    # Bridge operations (preserved from original + enhanced)
    # ------------------------------------------------------------------

    async def create_bridge(
        self, bridge_id: str, bridge_type: str = "mixing"
    ) -> Optional[Dict[str, Any]]:
        """Create a mixing bridge for conference."""
        result = await self._request(
            "POST",
            "/ari/bridges",
            params={
                "type": bridge_type,
                "bridgeId": bridge_id,
                "name": f"conf_{bridge_id}",
            },
        )
        if result is not None:
            self.active_bridges[bridge_id] = result
            logger.info("Created bridge %s", bridge_id)
        return result

    async def add_channel_to_bridge(
        self, bridge_id: str, channel_id: str
    ) -> bool:
        """Add a channel to an existing bridge."""
        result = await self._request(
            "POST",
            f"/ari/bridges/{bridge_id}/addChannel",
            params={"channel": channel_id},
        )
        if result is not None:
            logger.info("Added channel %s to bridge %s", channel_id, bridge_id)
            return True
        return False

    async def remove_channel_from_bridge(
        self, bridge_id: str, channel_id: str
    ) -> bool:
        """Remove a channel from a bridge."""
        result = await self._request(
            "POST",
            f"/ari/bridges/{bridge_id}/removeChannel",
            params={"channel": channel_id},
        )
        if result is not None:
            logger.info(
                "Removed channel %s from bridge %s", channel_id, bridge_id
            )
            return True
        return False

    async def destroy_bridge(self, bridge_id: str) -> bool:
        """Destroy a bridge and clean up."""
        result = await self._request("DELETE", f"/ari/bridges/{bridge_id}")
        if result is not None:
            self.active_bridges.pop(bridge_id, None)
            logger.info("Destroyed bridge %s", bridge_id)
            return True
        return False

    # ------------------------------------------------------------------
    # Channel origination (preserved from original)
    # ------------------------------------------------------------------

    async def originate_call(
        self,
        endpoint: str,
        extension: Optional[str] = None,
        context: Optional[str] = None,
        variables: Optional[Dict[str, str]] = None,
        caller_id: Optional[str] = None,
        caller_id_name: Optional[str] = None,
        app_args: Optional[str] = None,
    ) -> Optional[str]:
        """Originate a call through ARI and return the channel ID.
        
        Parameters
        ----------
        endpoint : str
            The endpoint to dial (e.g., "PJSIP/+1234567890@trunk")
        extension : str
            The extension in the context to execute
        context : str
            The dialplan context
        variables : dict, optional
            Channel variables to set
        caller_id : str, optional
            Caller ID number to present
        caller_id_name : str, optional
            Caller ID name to present
        """
        params: Dict[str, Any] = {
            "endpoint": endpoint,
        }

        if extension and context:
            params["extension"] = extension
            params["context"] = context
        else:
            params["app"] = self.app_name
            if app_args:
                params["appArgs"] = app_args
        
        # ARI expects variables as JSON in the request body, not query params
        # Pass as json parameter to aiohttp
        body_data = {}
        if variables:
            body_data["variables"] = variables
        
        if caller_id:
            if caller_id_name:
                params["callerId"] = f'"{caller_id_name}" <{caller_id}>'
            else:
                params["callerId"] = caller_id

        # Send with json body if we have variables
        if body_data:
            result = await self._request("POST", "/ari/channels", params=params, json=body_data)
        else:
            result = await self._request("POST", "/ari/channels", params=params)
            
        if result is not None:
            channel_id = result.get("id", "")
            # Keep receiving events for channels that are originated into
            # dialplan first and enter this Stasis app after answer.
            await self._request(
                "POST",
                f"/ari/applications/{self.app_name}/subscription",
                params={"eventSource": f"channel:{channel_id}"},
            )
            logger.info("Originated call to %s (channel %s)", endpoint, channel_id)
            return channel_id
        return None

    # ------------------------------------------------------------------
    # Playback (Req 5.2, 10.2)
    # ------------------------------------------------------------------

    async def play_media(
        self, channel_id: str, media_uri: str
    ) -> Optional[Dict[str, Any]]:
        """Play a media file on a channel.

        Parameters
        ----------
        channel_id : str
            The ARI channel to play media on.
        media_uri : str
            Media URI, e.g. ``"sound:hello-world"`` or ``"recording:my-rec"``.

        Returns
        -------
        dict or None
            Playback resource on success, ``None`` on failure.
        """
        result = await self._request(
            "POST",
            f"/ari/channels/{channel_id}/play",
            params={"media": media_uri},
        )
        if result is not None:
            logger.info(
                "Playing '%s' on channel %s (playback %s)",
                media_uri,
                channel_id,
                result.get("id", "?"),
            )
        return result

    async def stop_playback(self, playback_id: str) -> bool:
        """Stop an active playback.

        Parameters
        ----------
        playback_id : str
            The playback resource ID to stop.

        Returns
        -------
        bool
            ``True`` on success, ``False`` on failure.
        """
        result = await self._request(
            "DELETE",
            f"/ari/playbacks/{playback_id}",
        )
        if result is not None:
            logger.info("Stopped playback %s", playback_id)
            return True
        return False

    # ------------------------------------------------------------------
    # Mute / Unmute (Req 9.3, 9.4)
    # ------------------------------------------------------------------

    async def mute_channel(
        self, channel_id: str, direction: str = "both"
    ) -> bool:
        """Mute a channel.

        Parameters
        ----------
        channel_id : str
            Channel to mute.
        direction : str
            ``"both"``, ``"in"``, or ``"out"`` (default ``"both"``).
        """
        result = await self._request(
            "POST",
            f"/ari/channels/{channel_id}/mute",
            params={"direction": direction},
        )
        if result is not None:
            logger.info("Muted channel %s (%s)", channel_id, direction)
            return True
        return False

    async def unmute_channel(
        self, channel_id: str, direction: str = "both"
    ) -> bool:
        """Unmute a channel.

        Parameters
        ----------
        channel_id : str
            Channel to unmute.
        direction : str
            ``"both"``, ``"in"``, or ``"out"`` (default ``"both"``).
        """
        result = await self._request(
            "DELETE",
            f"/ari/channels/{channel_id}/mute",
            params={"direction": direction},
        )
        if result is not None:
            logger.info("Unmuted channel %s (%s)", channel_id, direction)
            return True
        return False

    # ------------------------------------------------------------------
    # Recording (Req 15.1)
    # ------------------------------------------------------------------

    async def start_recording(
        self,
        bridge_id: str,
        name: str,
        format: str = "wav",
    ) -> Optional[Dict[str, Any]]:
        """Start recording a bridge.

        Parameters
        ----------
        bridge_id : str
            Bridge to record.
        name : str
            Recording name (unique identifier).
        format : str
            Audio format — ``"wav"`` (default) or ``"mp3"`` if format_mp3 loaded.

        Returns
        -------
        dict or None
            Live recording resource on success, ``None`` on failure.
        """
        result = await self._request(
            "POST",
            f"/ari/bridges/{bridge_id}/record",
            params={
                "name": name,
                "format": format,
                "ifExists": "overwrite",
            },
        )
        if result is not None:
            logger.info(
                "Started recording '%s' on bridge %s (format=%s)",
                name,
                bridge_id,
                format,
            )
        return result

    async def stop_recording(self, recording_name: str) -> bool:
        """Stop a live recording.

        Parameters
        ----------
        recording_name : str
            The name of the recording to stop.
        """
        result = await self._request(
            "POST",
            f"/ari/recordings/live/{recording_name}/stop",
        )
        if result is not None:
            logger.info("Stopped recording '%s'", recording_name)
            return True
        return False

    # ------------------------------------------------------------------
    # Hangup (Req 9.8)
    # ------------------------------------------------------------------

    async def hangup_channel(
        self, channel_id: str, reason: str = "normal"
    ) -> bool:
        """Hang up a channel.

        Parameters
        ----------
        channel_id : str
            Channel to hang up.
        reason : str
            Hangup reason — ``"normal"`` (default), ``"busy"``, or ``"congestion"``.
        """
        result = await self._request(
            "DELETE",
            f"/ari/channels/{channel_id}",
            params={"reason": reason},
        )
        if result is not None:
            logger.info("Hung up channel %s (reason=%s)", channel_id, reason)
            return True
        return False

    # ------------------------------------------------------------------
    # Cleanup (preserved from original)
    # ------------------------------------------------------------------

    async def cleanup(self) -> None:
        """Destroy all active bridges and disconnect."""
        for bridge_id in list(self.active_bridges.keys()):
            await self.destroy_bridge(bridge_id)
        await self.disconnect()
        logger.info("ARI manager cleaned up")
