"""
Unit tests for ConferenceManager hold music support and enhanced conference features.

Covers:
- hold_channel: removes channel from bridge, plays hold music, tracks state
- resume_channel: stops playback, re-adds channel to bridge, clears state
- Hold music looping via PlaybackFinished event handler
- Configurable hold music options (at least 3 defaults)
- Edge cases: double hold, resume without hold, playback failure rollback
- MAX_PARTICIPANTS enforcement in add_participant (Req 9.3, 9.4)
- get_participant_list returns channel IDs and metadata (Req 9.3)

Requirements: 9.3, 9.4, 10.1, 10.2, 10.4
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from bot.conference.manager import (
    ConferenceManager,
    Conference,
    HoldState,
    DEFAULT_HOLD_MUSIC_OPTIONS,
)


@pytest.fixture
def mock_ari():
    """Create a mock ARIManager with all required methods."""
    ari = MagicMock()
    ari.register_event_handler = MagicMock()
    ari.remove_channel_from_bridge = AsyncMock(return_value=True)
    ari.add_channel_to_bridge = AsyncMock(return_value=True)
    ari.play_media = AsyncMock(return_value={"id": "playback-1"})
    ari.stop_playback = AsyncMock(return_value=True)
    ari.create_bridge = AsyncMock(return_value={"id": "bridge-1"})
    ari.destroy_bridge = AsyncMock(return_value=True)
    return ari


@pytest.fixture
def manager(mock_ari):
    """Create a ConferenceManager with a mocked ARI."""
    return ConferenceManager(mock_ari)


class TestDefaultHoldMusicOptions:
    """Verify at least 3 hold music options are provided by default (Req 10.1)."""

    def test_at_least_three_options(self, manager):
        options = manager.get_hold_music_options()
        assert len(options) >= 3

    def test_default_options_match_module_constant(self, manager):
        options = manager.get_hold_music_options()
        assert options == DEFAULT_HOLD_MUSIC_OPTIONS

    def test_custom_options_override_defaults(self, mock_ari):
        custom = {"rock": "sound:rock-hold", "pop": "sound:pop-hold", "lo-fi": "sound:lofi-hold"}
        mgr = ConferenceManager(mock_ari, hold_music_options=custom)
        assert mgr.get_hold_music_options() == custom

    def test_get_hold_music_options_returns_copy(self, manager):
        """Mutating the returned dict should not affect internal state."""
        options = manager.get_hold_music_options()
        options["extra"] = "sound:extra"
        assert "extra" not in manager.hold_music_options


class TestHoldChannel:
    """Test hold_channel: remove from bridge, play music, track state (Req 10.2)."""

    @pytest.mark.asyncio
    async def test_hold_removes_from_bridge_and_plays_music(self, manager, mock_ari):
        result = await manager.hold_channel("ch-1", "bridge-1", "sound:jazz-hold")

        assert result is True
        mock_ari.remove_channel_from_bridge.assert_awaited_once_with("bridge-1", "ch-1")
        mock_ari.play_media.assert_awaited_once_with("ch-1", "sound:jazz-hold")

    @pytest.mark.asyncio
    async def test_hold_tracks_state(self, manager):
        await manager.hold_channel("ch-1", "bridge-1", "sound:jazz-hold")

        assert manager.is_channel_on_hold("ch-1")
        state = manager.get_hold_state("ch-1")
        assert state is not None
        assert state.channel_id == "ch-1"
        assert state.bridge_id == "bridge-1"
        assert state.music_uri == "sound:jazz-hold"
        assert state.playback_id == "playback-1"

    @pytest.mark.asyncio
    async def test_hold_uses_default_music_when_none(self, manager, mock_ari):
        await manager.hold_channel("ch-1", "bridge-1")

        first_uri = next(iter(DEFAULT_HOLD_MUSIC_OPTIONS.values()))
        mock_ari.play_media.assert_awaited_once_with("ch-1", first_uri)

    @pytest.mark.asyncio
    async def test_hold_already_held_returns_false(self, manager):
        await manager.hold_channel("ch-1", "bridge-1")
        result = await manager.hold_channel("ch-1", "bridge-1")

        assert result is False

    @pytest.mark.asyncio
    async def test_hold_fails_if_bridge_remove_fails(self, manager, mock_ari):
        mock_ari.remove_channel_from_bridge = AsyncMock(return_value=False)

        result = await manager.hold_channel("ch-1", "bridge-1")

        assert result is False
        assert not manager.is_channel_on_hold("ch-1")
        mock_ari.play_media.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_hold_rolls_back_if_playback_fails(self, manager, mock_ari):
        """If play_media fails, channel should be re-added to bridge."""
        mock_ari.play_media = AsyncMock(return_value=None)

        result = await manager.hold_channel("ch-1", "bridge-1")

        assert result is False
        assert not manager.is_channel_on_hold("ch-1")
        mock_ari.add_channel_to_bridge.assert_awaited_once_with("bridge-1", "ch-1")


class TestResumeChannel:
    """Test resume_channel: stop playback, re-add to bridge, clear state."""

    @pytest.mark.asyncio
    async def test_resume_stops_playback_and_readds(self, manager, mock_ari):
        await manager.hold_channel("ch-1", "bridge-1", "sound:jazz-hold")
        mock_ari.add_channel_to_bridge.reset_mock()

        result = await manager.resume_channel("ch-1", "bridge-1")

        assert result is True
        mock_ari.stop_playback.assert_awaited_once_with("playback-1")
        mock_ari.add_channel_to_bridge.assert_awaited_once_with("bridge-1", "ch-1")

    @pytest.mark.asyncio
    async def test_resume_clears_hold_state(self, manager):
        await manager.hold_channel("ch-1", "bridge-1")

        await manager.resume_channel("ch-1", "bridge-1")

        assert not manager.is_channel_on_hold("ch-1")
        assert manager.get_hold_state("ch-1") is None

    @pytest.mark.asyncio
    async def test_resume_not_held_returns_false(self, manager):
        result = await manager.resume_channel("ch-1", "bridge-1")
        assert result is False

    @pytest.mark.asyncio
    async def test_resume_fails_if_add_to_bridge_fails(self, manager, mock_ari):
        await manager.hold_channel("ch-1", "bridge-1")
        mock_ari.add_channel_to_bridge = AsyncMock(return_value=False)

        result = await manager.resume_channel("ch-1", "bridge-1")

        assert result is False
        # State should still be cleared (popped) even on failure
        assert not manager.is_channel_on_hold("ch-1")


class TestHoldMusicLooping:
    """Test that hold music loops via PlaybackFinished events (Req 10.4)."""

    @pytest.mark.asyncio
    async def test_playback_finished_restarts_music(self, manager, mock_ari):
        await manager.hold_channel("ch-1", "bridge-1", "sound:jazz-hold")
        mock_ari.play_media.reset_mock()
        mock_ari.play_media.return_value = {"id": "playback-2"}

        # Simulate PlaybackFinished event
        event = {
            "type": "PlaybackFinished",
            "playback": {
                "id": "playback-1",
                "target_uri": "channel:ch-1",
            },
        }
        await manager._on_playback_finished(event)

        mock_ari.play_media.assert_awaited_once_with("ch-1", "sound:jazz-hold")
        # Verify playback_id was updated
        state = manager.get_hold_state("ch-1")
        assert state.playback_id == "playback-2"

    @pytest.mark.asyncio
    async def test_playback_finished_ignores_non_hold_playback(self, manager, mock_ari):
        """PlaybackFinished for a non-held channel should be ignored."""
        event = {
            "type": "PlaybackFinished",
            "playback": {
                "id": "some-other-playback",
                "target_uri": "channel:ch-99",
            },
        }
        mock_ari.play_media.reset_mock()
        await manager._on_playback_finished(event)

        mock_ari.play_media.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_playback_finished_ignores_stale_playback_id(self, manager, mock_ari):
        """If the playback_id doesn't match, the event should be ignored."""
        await manager.hold_channel("ch-1", "bridge-1")
        mock_ari.play_media.reset_mock()

        event = {
            "type": "PlaybackFinished",
            "playback": {
                "id": "wrong-playback-id",
                "target_uri": "channel:ch-1",
            },
        }
        await manager._on_playback_finished(event)

        mock_ari.play_media.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_playback_finished_after_resume_does_not_restart(self, manager, mock_ari):
        """After resume, PlaybackFinished should not restart music."""
        await manager.hold_channel("ch-1", "bridge-1")
        await manager.resume_channel("ch-1", "bridge-1")
        mock_ari.play_media.reset_mock()

        event = {
            "type": "PlaybackFinished",
            "playback": {
                "id": "playback-1",
                "target_uri": "channel:ch-1",
            },
        }
        await manager._on_playback_finished(event)

        mock_ari.play_media.assert_not_awaited()


class TestGetHoldState:
    """Test get_hold_state returns a copy."""

    @pytest.mark.asyncio
    async def test_returns_copy(self, manager):
        await manager.hold_channel("ch-1", "bridge-1", "sound:jazz-hold")

        state = manager.get_hold_state("ch-1")
        state.music_uri = "mutated"

        internal = manager.get_hold_state("ch-1")
        assert internal.music_uri == "sound:jazz-hold"

    def test_returns_none_for_unknown_channel(self, manager):
        assert manager.get_hold_state("unknown") is None


class TestEventHandlerRegistration:
    """Verify ConferenceManager registers for PlaybackFinished on init."""

    def test_registers_playback_finished_handler(self, mock_ari):
        mgr = ConferenceManager(mock_ari)
        mock_ari.register_event_handler.assert_called_once_with(
            "PlaybackFinished", mgr._on_playback_finished
        )


class TestMaxParticipants:
    """Verify MAX_PARTICIPANTS = 4 is enforced in add_participant (Req 9.3, 9.4)."""

    def test_max_participants_constant(self, manager):
        assert manager.MAX_PARTICIPANTS == 4

    @pytest.mark.asyncio
    async def test_add_participant_rejects_5th(self, manager, mock_ari):
        """Adding a 5th participant should be rejected."""
        # Create a conference
        conf = await manager.create_conference("agent-1")
        assert conf is not None
        conf_id = conf.bridge_id

        # Add 4 participants successfully
        for i in range(4):
            result = await manager.add_participant(conf_id, f"ch-{i}", "participant")
            assert result is True, f"Participant {i} should be accepted"

        assert len(manager.active_conferences[conf_id].participants) == 4

        # 5th participant should be rejected
        result = await manager.add_participant(conf_id, "ch-4", "participant")
        assert result is False
        assert len(manager.active_conferences[conf_id].participants) == 4
        # ARI should NOT have been called for the rejected participant
        assert mock_ari.add_channel_to_bridge.await_count == 4

    @pytest.mark.asyncio
    async def test_add_participant_allows_up_to_max(self, manager, mock_ari):
        """Exactly MAX_PARTICIPANTS should be allowed."""
        conf = await manager.create_conference("agent-1")
        conf_id = conf.bridge_id

        for i in range(4):
            result = await manager.add_participant(conf_id, f"ch-{i}", "participant")
            assert result is True

        assert len(manager.active_conferences[conf_id].participants) == 4

    @pytest.mark.asyncio
    async def test_add_after_remove_allows_new_participant(self, manager, mock_ari):
        """After removing a participant, a new one should be accepted."""
        conf = await manager.create_conference("agent-1")
        conf_id = conf.bridge_id

        # Fill to max
        for i in range(4):
            await manager.add_participant(conf_id, f"ch-{i}", "participant")

        # Remove one
        await manager.remove_participant(conf_id, "ch-0")
        assert len(manager.active_conferences[conf_id].participants) == 3

        # Now adding should succeed
        result = await manager.add_participant(conf_id, "ch-new", "participant")
        assert result is True
        assert len(manager.active_conferences[conf_id].participants) == 4


class TestGetParticipantList:
    """Verify get_participant_list returns correct channel IDs and metadata (Req 9.3)."""

    @pytest.mark.asyncio
    async def test_returns_none_for_unknown_bridge(self, manager):
        result = manager.get_participant_list("nonexistent")
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_empty_list_for_new_conference(self, manager, mock_ari):
        conf = await manager.create_conference("agent-1")
        result = manager.get_participant_list(conf.bridge_id)
        assert result == []

    @pytest.mark.asyncio
    async def test_returns_agent_and_target_roles(self, manager, mock_ari):
        conf = await manager.create_conference("agent-1")
        conf_id = conf.bridge_id

        await manager.add_participant(conf_id, "ch-agent", "agent")
        await manager.add_participant(conf_id, "ch-target", "target")

        result = manager.get_participant_list(conf_id)
        assert len(result) == 2

        agent_entry = next(e for e in result if e["channel_id"] == "ch-agent")
        target_entry = next(e for e in result if e["channel_id"] == "ch-target")

        assert agent_entry["role"] == "agent"
        assert target_entry["role"] == "target"

    @pytest.mark.asyncio
    async def test_returns_participant_role_for_extra_parties(self, manager, mock_ari):
        conf = await manager.create_conference("agent-1")
        conf_id = conf.bridge_id

        await manager.add_participant(conf_id, "ch-agent", "agent")
        await manager.add_participant(conf_id, "ch-target", "target")
        await manager.add_participant(conf_id, "ch-extra", "participant")

        result = manager.get_participant_list(conf_id)
        assert len(result) == 3

        extra_entry = next(e for e in result if e["channel_id"] == "ch-extra")
        assert extra_entry["role"] == "participant"

    @pytest.mark.asyncio
    async def test_participant_list_updates_after_remove(self, manager, mock_ari):
        conf = await manager.create_conference("agent-1")
        conf_id = conf.bridge_id

        await manager.add_participant(conf_id, "ch-agent", "agent")
        await manager.add_participant(conf_id, "ch-target", "target")

        await manager.remove_participant(conf_id, "ch-target")

        result = manager.get_participant_list(conf_id)
        assert len(result) == 1
        assert result[0]["channel_id"] == "ch-agent"
        assert result[0]["role"] == "agent"
