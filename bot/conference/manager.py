"""
Conference bridge management with hold music support.

Manages conference bridges via ARI, including creating/destroying bridges,
adding/removing participants, and placing channels on hold with looping
hold music.

Requirements: 10.1, 10.2, 10.4
"""

import logging
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..utils.ari_manager import ARIManager

logger = logging.getLogger(__name__)

# Default hold music options — at least 3 configurable media URIs (Req 10.1)
DEFAULT_HOLD_MUSIC_OPTIONS: Dict[str, str] = {
    "classical": "sound:/var/lib/asterisk/moh/macroform-cold_day",
    "jazz": "sound:/var/lib/asterisk/moh/manolo_camp-morning_coffee",
    "ambient": "sound:/var/lib/asterisk/moh/macroform-the_simplicity",
}


@dataclass
class HoldState:
    """Tracks the hold state for a single channel.

    Attributes
    ----------
    channel_id : str
        The ARI channel that is on hold.
    bridge_id : str
        The bridge the channel was removed from.
    music_uri : str
        The media URI being played as hold music.
    playback_id : str
        The ARI playback resource ID for the current playback.
    """

    channel_id: str
    bridge_id: str
    music_uri: str
    playback_id: str


class Conference:
    def __init__(self, bridge_id: str):
        self.bridge_id = bridge_id
        self.agent_channel: Optional[str] = None
        self.target_channel: Optional[str] = None
        self.status = "initializing"  # initializing, connecting, active, ended
        self.participants: List[str] = []


class ConferenceManager:
    """Manages conference bridges and hold music via ARI.

    Parameters
    ----------
    ari_manager : ARIManager
        The ARI client used for bridge and playback operations.
    hold_music_options : dict[str, str] or None
        Mapping of hold music names to ARI media URIs.  Falls back to
        ``DEFAULT_HOLD_MUSIC_OPTIONS`` when ``None``.
    """

    MAX_PARTICIPANTS: int = 4

    def __init__(
        self,
        ari_manager: ARIManager,
        hold_music_options: Optional[Dict[str, str]] = None,
    ) -> None:
        self.ari = ari_manager
        self.active_conferences: Dict[str, Conference] = {}

        # Hold music configuration (Req 10.1)
        self.hold_music_options: Dict[str, str] = (
            hold_music_options if hold_music_options is not None
            else dict(DEFAULT_HOLD_MUSIC_OPTIONS)
        )

        # channel_id -> HoldState for channels currently on hold
        self._held_channels: Dict[str, HoldState] = {}

        # Register for PlaybackFinished events to loop hold music (Req 10.4)
        self.ari.register_event_handler(
            "PlaybackFinished", self._on_playback_finished
        )

    async def create_conference(self, agent_number: str) -> Optional[Conference]:
        """Create a new conference."""
        try:
            # Generate unique conference ID
            conf_id = str(uuid.uuid4())
            
            # Create bridge through ARI
            bridge = await self.ari.create_bridge(conf_id)
            if not bridge:
                return None
            
            # Create and store conference object
            conference = Conference(conf_id)
            self.active_conferences[conf_id] = conference
            
            logger.info(f"Created conference {conf_id} for agent {agent_number}")
            return conference
        except Exception as e:
            logger.error(f"Failed to create conference: {str(e)}")
            return None

    async def add_participant(self, conf_id: str, channel_id: str, participant_type: str) -> bool:
        """Add a participant to a conference.

        Rejects the addition if the conference already has
        ``MAX_PARTICIPANTS`` participants.
        """
        try:
            conference = self.active_conferences.get(conf_id)
            if not conference:
                logger.error(f"Conference {conf_id} not found")
                return False

            # Enforce participant limit (Req 9.3, 9.4)
            if len(conference.participants) >= self.MAX_PARTICIPANTS:
                logger.warning(
                    "Conference %s already has %d participants (max %d); "
                    "rejecting add for channel %s",
                    conf_id,
                    len(conference.participants),
                    self.MAX_PARTICIPANTS,
                    channel_id,
                )
                return False

            # Add to bridge
            success = await self.ari.add_channel_to_bridge(conf_id, channel_id)
            if not success:
                return False

            # Update conference object
            if participant_type == "agent":
                conference.agent_channel = channel_id
            elif participant_type == "target":
                conference.target_channel = channel_id
            
            conference.participants.append(channel_id)
            
            # Update status if both participants are present
            if conference.agent_channel and conference.target_channel:
                conference.status = "active"
            
            logger.info(f"Added {participant_type} ({channel_id}) to conference {conf_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to add participant: {str(e)}")
            return False

    async def remove_participant(self, conf_id: str, channel_id: str) -> bool:
        """Remove a participant from a conference."""
        try:
            conference = self.active_conferences.get(conf_id)
            if not conference:
                logger.error(f"Conference {conf_id} not found")
                return False

            # Remove from bridge
            success = await self.ari.remove_channel_from_bridge(conf_id, channel_id)
            if not success:
                return False

            # Update conference object
            if channel_id == conference.agent_channel:
                conference.agent_channel = None
            elif channel_id == conference.target_channel:
                conference.target_channel = None
            
            if channel_id in conference.participants:
                conference.participants.remove(channel_id)

            # If no participants left, end conference
            if not conference.participants:
                await self.end_conference(conf_id)
            else:
                conference.status = "connecting"  # Someone left but conference still exists
            
            return True
        except Exception as e:
            logger.error(f"Failed to remove participant: {str(e)}")
            return False

    async def end_conference(self, conf_id: str) -> bool:
        """End a conference and cleanup."""
        try:
            conference = self.active_conferences.get(conf_id)
            if not conference:
                return False

            # Destroy the bridge
            await self.ari.destroy_bridge(conf_id)
            
            # Update status and cleanup
            conference.status = "ended"
            del self.active_conferences[conf_id]
            
            logger.info(f"Ended conference {conf_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to end conference: {str(e)}")
            return False

    def get_conference_status(self, conf_id: str) -> Optional[Dict]:
        """Get current status of a conference."""
        conference = self.active_conferences.get(conf_id)
        if not conference:
            return None
            
        return {
            "id": conference.bridge_id,
            "status": conference.status,
            "participants": len(conference.participants),
            "has_agent": bool(conference.agent_channel),
            "has_target": bool(conference.target_channel)
        }

    def get_participant_list(self, bridge_id: str) -> Optional[List[Dict[str, str]]]:
        """Return a list of participants for a conference bridge.

        Each entry contains the channel ID and its role (``"agent"``,
        ``"target"``, or ``"participant"``).

        Parameters
        ----------
        bridge_id : str
            The conference / bridge identifier.

        Returns
        -------
        list[dict[str, str]] or None
            A list of dicts with ``channel_id`` and ``role`` keys, or
            ``None`` if the conference does not exist.
        """
        conference = self.active_conferences.get(bridge_id)
        if not conference:
            return None

        result: List[Dict[str, str]] = []
        for ch_id in conference.participants:
            if ch_id == conference.agent_channel:
                role = "agent"
            elif ch_id == conference.target_channel:
                role = "target"
            else:
                role = "participant"
            result.append({"channel_id": ch_id, "role": role})
        return result

    async def cleanup_all(self):
        """Cleanup all active conferences."""
        for conf_id in list(self.active_conferences.keys()):
            await self.end_conference(conf_id)

    # ------------------------------------------------------------------
    # Hold music (Req 10.1, 10.2, 10.4)
    # ------------------------------------------------------------------

    def get_hold_music_options(self) -> Dict[str, str]:
        """Return the available hold music options.

        Returns
        -------
        dict[str, str]
            Mapping of display name to ARI media URI.
        """
        return dict(self.hold_music_options)

    async def hold_channel(
        self, channel_id: str, bridge_id: str, music_uri: Optional[str] = None
    ) -> bool:
        """Place a channel on hold with looping hold music.

        The channel is removed from the bridge and hold music is played
        on the channel.  The music loops automatically via the
        ``PlaybackFinished`` event handler until :meth:`resume_channel`
        is called.

        Parameters
        ----------
        channel_id : str
            The ARI channel to place on hold.
        bridge_id : str
            The bridge the channel is currently in.
        music_uri : str or None
            ARI media URI for hold music.  When ``None``, the first
            configured hold music option is used.

        Returns
        -------
        bool
            ``True`` on success, ``False`` on failure.
        """
        try:
            if channel_id in self._held_channels:
                logger.warning(
                    "Channel %s is already on hold", channel_id
                )
                return False

            # Default to the first hold music option
            if music_uri is None:
                music_uri = next(iter(self.hold_music_options.values()))

            # Remove channel from bridge
            removed = await self.ari.remove_channel_from_bridge(
                bridge_id, channel_id
            )
            if not removed:
                logger.error(
                    "Failed to remove channel %s from bridge %s for hold",
                    channel_id,
                    bridge_id,
                )
                return False

            # Play hold music on the channel
            playback = await self.ari.play_media(channel_id, music_uri)
            if playback is None:
                # Playback failed — re-add channel to bridge to avoid orphan
                logger.error(
                    "Failed to play hold music on channel %s; "
                    "re-adding to bridge %s",
                    channel_id,
                    bridge_id,
                )
                await self.ari.add_channel_to_bridge(bridge_id, channel_id)
                return False

            playback_id = playback.get("id", "")

            # Track the hold state
            self._held_channels[channel_id] = HoldState(
                channel_id=channel_id,
                bridge_id=bridge_id,
                music_uri=music_uri,
                playback_id=playback_id,
            )

            logger.info(
                "Channel %s placed on hold (bridge=%s, music=%s, "
                "playback=%s)",
                channel_id,
                bridge_id,
                music_uri,
                playback_id,
            )
            return True

        except Exception as exc:
            logger.error("Failed to hold channel %s: %s", channel_id, exc)
            return False

    async def resume_channel(
        self, channel_id: str, bridge_id: str
    ) -> bool:
        """Take a channel off hold and return it to the bridge.

        Stops the hold music playback and re-adds the channel to the
        specified bridge.

        Parameters
        ----------
        channel_id : str
            The ARI channel to resume.
        bridge_id : str
            The bridge to re-add the channel to.

        Returns
        -------
        bool
            ``True`` on success, ``False`` on failure.
        """
        try:
            hold_state = self._held_channels.pop(channel_id, None)
            if hold_state is None:
                logger.warning(
                    "Channel %s is not on hold", channel_id
                )
                return False

            # Stop the current playback
            if hold_state.playback_id:
                await self.ari.stop_playback(hold_state.playback_id)

            # Re-add channel to bridge
            added = await self.ari.add_channel_to_bridge(
                bridge_id, channel_id
            )
            if not added:
                logger.error(
                    "Failed to re-add channel %s to bridge %s after "
                    "resuming from hold",
                    channel_id,
                    bridge_id,
                )
                return False

            logger.info(
                "Channel %s resumed from hold (bridge=%s)",
                channel_id,
                bridge_id,
            )
            return True

        except Exception as exc:
            logger.error(
                "Failed to resume channel %s: %s", channel_id, exc
            )
            return False

    def is_channel_on_hold(self, channel_id: str) -> bool:
        """Check whether a channel is currently on hold."""
        return channel_id in self._held_channels

    def get_hold_state(self, channel_id: str) -> Optional[HoldState]:
        """Return the hold state for a channel, or ``None``."""
        state = self._held_channels.get(channel_id)
        if state is None:
            return None
        # Return a copy to avoid external mutation
        return HoldState(
            channel_id=state.channel_id,
            bridge_id=state.bridge_id,
            music_uri=state.music_uri,
            playback_id=state.playback_id,
        )

    async def _on_playback_finished(self, event: Dict) -> None:
        """Handle ``PlaybackFinished`` ARI events to loop hold music.

        When a hold-music playback finishes, a new playback is started
        on the same channel with the same media URI so the music loops
        until the channel is resumed (Req 10.4).
        """
        try:
            playback = event.get("playback", {})
            finished_id = playback.get("id", "")
            target_uri = playback.get("target_uri", "")

            # Extract channel_id from target_uri (format: "channel:<id>")
            channel_id = ""
            if target_uri.startswith("channel:"):
                channel_id = target_uri[len("channel:"):]

            # Check if this playback belongs to a held channel
            hold_state = self._held_channels.get(channel_id)
            if hold_state is None or hold_state.playback_id != finished_id:
                return  # Not a hold-music playback — ignore

            # Restart the hold music to loop
            new_playback = await self.ari.play_media(
                channel_id, hold_state.music_uri
            )
            if new_playback is not None:
                hold_state.playback_id = new_playback.get("id", "")
                logger.debug(
                    "Looped hold music on channel %s (new playback %s)",
                    channel_id,
                    hold_state.playback_id,
                )
            else:
                logger.warning(
                    "Failed to loop hold music on channel %s", channel_id
                )
        except Exception as exc:
            logger.error(
                "Error handling PlaybackFinished for hold music: %s", exc
            )