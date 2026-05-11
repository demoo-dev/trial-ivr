"""
Unit tests for LiveControlPanel and callback handler routing.

Covers:
- send_panel sends correct inline keyboard with all 6 buttons
- handle_callback dispatches mute/unmute to ARIManager
- handle_callback dispatches hold → hold music selection → ConferenceManager
- handle_callback dispatches resume to ConferenceManager
- handle_callback dispatches hangup → destroy bridge + hangup channels
- voice_effect and translate reply "Coming Soon"
- Panel message is edited in-place on state changes
- "Call Ended" state disables all buttons
- Callback data format: "action:call_id"

Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7, 9.8, 9.9,
              10.1, 10.2, 10.3, 11.3, 12.3
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from bot.handlers.callbacks import (
    LiveControlPanel,
    handle_callback,
    _build_panel_keyboard,
    _build_hold_music_keyboard,
    _build_ended_keyboard,
    _build_patch_panel_keyboard,
    _panel_states,
    _patch_panel_states,
    get_panel_state,
    clear_panel_state,
    get_patch_panel_state,
    clear_patch_panel_state,
)
from bot.tracking.call_state_manager import CallState


# ── Fixtures ─────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def clear_states():
    """Ensure panel states are clean before each test."""
    _panel_states.clear()
    _patch_panel_states.clear()
    yield
    _panel_states.clear()
    _patch_panel_states.clear()


@pytest.fixture
def mock_bot():
    """Create a mock Telegram Bot."""
    bot = AsyncMock()
    bot.send_message = AsyncMock(return_value=MagicMock(message_id=42))
    bot.edit_message_text = AsyncMock()
    return bot


@pytest.fixture
def mock_ari():
    """Create a mock ARIManager."""
    ari = MagicMock()
    ari.mute_channel = AsyncMock(return_value=True)
    ari.unmute_channel = AsyncMock(return_value=True)
    ari.destroy_bridge = AsyncMock(return_value=True)
    ari.hangup_channel = AsyncMock(return_value=True)
    ari.originate_call = AsyncMock(return_value="new-ch-1")
    return ari


@pytest.fixture
def mock_conference_manager():
    """Create a mock ConferenceManager."""
    cm = MagicMock()
    cm.hold_channel = AsyncMock(return_value=True)
    cm.resume_channel = AsyncMock(return_value=True)
    cm.get_hold_music_options = MagicMock(return_value={
        "classical": "sound:classical-hold",
        "jazz": "sound:jazz-hold",
        "ambient": "sound:ambient-hold",
    })
    return cm


@pytest.fixture
def mock_call_tracker():
    """Create a mock CallTracker."""
    ct = MagicMock()
    ct.end_call = AsyncMock()
    return ct


@pytest.fixture
def mock_call_state():
    """Create a sample CallState."""
    return CallState(
        call_id="call-123",
        status="connected",
        agent_channel_id="agent-ch-1",
        target_channel_id="target-ch-1",
        bridge_id="bridge-1",
    )


@pytest.fixture
def mock_call_state_manager(mock_call_state):
    """Create a mock CallStateManager that returns the sample state."""
    csm = MagicMock()
    csm.get_state = AsyncMock(return_value=mock_call_state)
    return csm


def _make_update(callback_data: str, user_id: int = 12345):
    """Build a mock Update with a callback query."""
    query = AsyncMock()
    query.data = callback_data
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()

    user = MagicMock()
    user.id = user_id

    update = MagicMock()
    update.callback_query = query
    update.effective_user = user
    return update


def _make_context(
    ari_manager=None,
    conference_manager=None,
    call_tracker=None,
    call_state_manager=None,
):
    """Build a mock context with bot_data."""
    context = MagicMock()
    context.bot_data = {
        "ari_manager": ari_manager,
        "conference_manager": conference_manager,
        "call_tracker": call_tracker,
        "call_state_manager": call_state_manager,
    }
    return context


# ── Keyboard builder tests ───────────────────────────────────────────


class TestBuildPanelKeyboard:
    """Test the inline keyboard builder for active calls."""

    def test_default_state_has_mute_and_hold(self):
        kb = _build_panel_keyboard("call-1")
        buttons = kb.inline_keyboard
        # Rows: Mute/Hold, Transfer/Hangup, Warm/Blind/Add, VoiceEffect/Translate
        assert len(buttons) == 4

        # Row 1: Mute, Hold
        assert "Mute" in buttons[0][0].text
        assert "mute:call-1" == buttons[0][0].callback_data
        assert "Hold" in buttons[0][1].text
        assert "hold:call-1" == buttons[0][1].callback_data

    def test_muted_state_shows_unmute(self):
        kb = _build_panel_keyboard("call-1", muted=True)
        assert "Unmute" in kb.inline_keyboard[0][0].text
        assert "unmute:call-1" == kb.inline_keyboard[0][0].callback_data

    def test_held_state_shows_resume(self):
        kb = _build_panel_keyboard("call-1", held=True)
        assert "Resume" in kb.inline_keyboard[0][1].text
        assert "resume:call-1" == kb.inline_keyboard[0][1].callback_data

    def test_transfer_and_hangup_buttons(self):
        kb = _build_panel_keyboard("call-1")
        row2 = kb.inline_keyboard[1]
        assert "Transfer" in row2[0].text
        assert "transfer:call-1" == row2[0].callback_data
        assert "Hang Up" in row2[1].text
        assert "hangup:call-1" == row2[1].callback_data

    def test_voice_effect_and_translate_buttons(self):
        kb = _build_panel_keyboard("call-1")
        # Voice Effect and Translate are now the last row
        last_row = kb.inline_keyboard[-1]
        assert "Voice Effect" in last_row[0].text
        assert "voice_effect:call-1" == last_row[0].callback_data
        assert "Translate" in last_row[1].text
        assert "translate:call-1" == last_row[1].callback_data

    def test_callback_data_format(self):
        """All callback data follows 'action:call_id' format."""
        kb = _build_panel_keyboard("abc123")
        for row in kb.inline_keyboard:
            for btn in row:
                parts = btn.callback_data.split(":")
                assert len(parts) >= 2
                assert parts[1] == "abc123"

    def test_warm_blind_add_party_buttons_present(self):
        """Keyboard includes Warm Transfer, Blind Transfer, and Add Party buttons (Req 10.1)."""
        kb = _build_panel_keyboard("call-1")
        all_texts = [btn.text for row in kb.inline_keyboard for btn in row]
        all_data = [btn.callback_data for row in kb.inline_keyboard for btn in row]
        assert any("Warm Transfer" in t for t in all_texts)
        assert any("Blind Transfer" in t for t in all_texts)
        assert any("Add Party" in t for t in all_texts)
        assert "warm_transfer:call-1" in all_data
        assert "blind_transfer:call-1" in all_data
        assert "add_party:call-1" in all_data

    def test_warm_transfer_in_progress_shows_complete_cancel(self):
        """During warm transfer, Complete/Cancel buttons replace transfer buttons (Req 10.5)."""
        kb = _build_panel_keyboard("call-1", warm_transfer_in_progress=True)
        all_texts = [btn.text for row in kb.inline_keyboard for btn in row]
        all_data = [btn.callback_data for row in kb.inline_keyboard for btn in row]
        assert any("Complete Transfer" in t for t in all_texts)
        assert any("Cancel Transfer" in t for t in all_texts)
        assert "complete_transfer:call-1" in all_data
        assert "cancel_transfer:call-1" in all_data
        # Warm/Blind/Add should NOT be present
        assert "warm_transfer:call-1" not in all_data
        assert "blind_transfer:call-1" not in all_data
        assert "add_party:call-1" not in all_data

    def test_participant_count_display(self):
        """Participant count is shown when > 0 (Req 9.5)."""
        kb = _build_panel_keyboard("call-1", participant_count=3)
        all_texts = [btn.text for row in kb.inline_keyboard for btn in row]
        assert any("Participants: 3" in t for t in all_texts)

    def test_no_participant_count_when_zero(self):
        """No participant count row when count is 0."""
        kb = _build_panel_keyboard("call-1", participant_count=0)
        all_texts = [btn.text for row in kb.inline_keyboard for btn in row]
        assert not any("Participants" in t for t in all_texts)

    def test_remove_party_buttons_for_participants(self):
        """Remove Party buttons appear for each participant channel (Req 9.5)."""
        kb = _build_panel_keyboard("call-1", participants=["ch-1", "ch-2"])
        all_data = [btn.callback_data for row in kb.inline_keyboard for btn in row]
        assert "remove_party:call-1:ch-1" in all_data
        assert "remove_party:call-1:ch-2" in all_data


class TestBuildEndedKeyboard:
    """Test the disabled keyboard for ended calls."""

    def test_all_buttons_use_noop(self):
        kb = _build_ended_keyboard("call-1")
        for row in kb.inline_keyboard:
            for btn in row:
                assert btn.callback_data == "noop:call-1"

    def test_has_three_rows(self):
        kb = _build_ended_keyboard("call-1")
        assert len(kb.inline_keyboard) == 3


class TestBuildHoldMusicKeyboard:
    """Test the hold music selection keyboard."""

    def test_has_options_plus_cancel(self):
        options = {"classical": "sound:classical", "jazz": "sound:jazz"}
        kb = _build_hold_music_keyboard("call-1", options)
        # 2 music options + 1 cancel
        assert len(kb.inline_keyboard) == 3

    def test_callback_data_includes_music_name(self):
        options = {"classical": "sound:classical"}
        kb = _build_hold_music_keyboard("call-1", options)
        btn = kb.inline_keyboard[0][0]
        assert btn.callback_data == "hold_music:call-1:classical"

    def test_cancel_button(self):
        options = {"classical": "sound:classical"}
        kb = _build_hold_music_keyboard("call-1", options)
        cancel_btn = kb.inline_keyboard[-1][0]
        assert "Cancel" in cancel_btn.text
        assert cancel_btn.callback_data == "hold_cancel:call-1"


# ── LiveControlPanel tests ───────────────────────────────────────────


class TestSendPanel:
    """Test LiveControlPanel.send_panel (Req 9.1)."""

    @pytest.mark.asyncio
    async def test_sends_message_with_keyboard(self, mock_bot):
        msg = await LiveControlPanel.send_panel(12345, "call-1", mock_bot)

        mock_bot.send_message.assert_awaited_once()
        call_kwargs = mock_bot.send_message.call_args
        assert call_kwargs.kwargs["chat_id"] == 12345
        assert "Live Call Control" in call_kwargs.kwargs["text"]
        assert call_kwargs.kwargs["reply_markup"] is not None

    @pytest.mark.asyncio
    async def test_initializes_panel_state(self, mock_bot):
        await LiveControlPanel.send_panel(12345, "call-1", mock_bot)

        state = get_panel_state("call-1")
        assert state is not None
        assert state["muted"] is False
        assert state["held"] is False


class TestEndPanel:
    """Test LiveControlPanel.end_panel (Req 9.9)."""

    @pytest.mark.asyncio
    async def test_edits_message_to_ended(self, mock_bot):
        _panel_states["call-1"] = {"muted": False, "held": False}

        await LiveControlPanel.end_panel(12345, "call-1", mock_bot, message_id=42)

        mock_bot.edit_message_text.assert_awaited_once()
        call_kwargs = mock_bot.edit_message_text.call_args
        assert "Call Ended" in call_kwargs.kwargs["text"]

    @pytest.mark.asyncio
    async def test_clears_panel_state(self, mock_bot):
        _panel_states["call-1"] = {"muted": True, "held": True}

        await LiveControlPanel.end_panel(12345, "call-1", mock_bot, message_id=42)

        assert get_panel_state("call-1") is None


# ── Callback dispatcher tests ────────────────────────────────────────


class TestHandleCallbackMute:
    """Test mute/unmute callback routing (Req 9.3, 9.4)."""

    @pytest.mark.asyncio
    async def test_mute_calls_ari_mute(self, mock_ari, mock_call_state_manager):
        update = _make_update("mute:call-123")
        context = _make_context(
            ari_manager=mock_ari,
            call_state_manager=mock_call_state_manager,
        )

        await handle_callback(update, context)

        mock_ari.mute_channel.assert_awaited_once_with("agent-ch-1")

    @pytest.mark.asyncio
    async def test_mute_updates_panel_state(self, mock_ari, mock_call_state_manager):
        _panel_states["call-123"] = {"muted": False, "held": False}
        update = _make_update("mute:call-123")
        context = _make_context(
            ari_manager=mock_ari,
            call_state_manager=mock_call_state_manager,
        )

        await handle_callback(update, context)

        assert _panel_states["call-123"]["muted"] is True

    @pytest.mark.asyncio
    async def test_mute_edits_message(self, mock_ari, mock_call_state_manager):
        _panel_states["call-123"] = {"muted": False, "held": False}
        update = _make_update("mute:call-123")
        context = _make_context(
            ari_manager=mock_ari,
            call_state_manager=mock_call_state_manager,
        )

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_unmute_calls_ari_unmute(self, mock_ari, mock_call_state_manager):
        _panel_states["call-123"] = {"muted": True, "held": False}
        update = _make_update("unmute:call-123")
        context = _make_context(
            ari_manager=mock_ari,
            call_state_manager=mock_call_state_manager,
        )

        await handle_callback(update, context)

        mock_ari.unmute_channel.assert_awaited_once_with("agent-ch-1")
        assert _panel_states["call-123"]["muted"] is False


class TestHandleCallbackHold:
    """Test hold/resume callback routing (Req 9.5, 9.6, 10.1, 10.2)."""

    @pytest.mark.asyncio
    @patch("bot.handlers.callbacks.get_session")
    async def test_hold_shows_music_selection(
        self, mock_get_session, mock_conference_manager, mock_call_state_manager,
    ):
        """When no default hold music, show selection keyboard."""
        # Mock the DB session to return no default music
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute = AsyncMock(return_value=mock_result)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update("hold:call-123")
        context = _make_context(
            conference_manager=mock_conference_manager,
            call_state_manager=mock_call_state_manager,
        )

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()
        call_kwargs = query.edit_message_text.call_args
        assert "Select hold music" in call_kwargs.kwargs["text"]

    @pytest.mark.asyncio
    async def test_hold_music_selection_calls_conference_hold(
        self, mock_conference_manager, mock_call_state_manager,
    ):
        update = _make_update("hold_music:call-123:jazz")
        context = _make_context(
            conference_manager=mock_conference_manager,
            call_state_manager=mock_call_state_manager,
        )

        await handle_callback(update, context)

        mock_conference_manager.hold_channel.assert_awaited_once_with(
            "target-ch-1", "bridge-1", "sound:jazz-hold",
        )

    @pytest.mark.asyncio
    async def test_hold_music_selection_updates_state(
        self, mock_conference_manager, mock_call_state_manager,
    ):
        _panel_states["call-123"] = {"muted": False, "held": False}
        update = _make_update("hold_music:call-123:jazz")
        context = _make_context(
            conference_manager=mock_conference_manager,
            call_state_manager=mock_call_state_manager,
        )

        await handle_callback(update, context)

        assert _panel_states["call-123"]["held"] is True

    @pytest.mark.asyncio
    async def test_resume_calls_conference_resume(
        self, mock_conference_manager, mock_call_state_manager,
    ):
        _panel_states["call-123"] = {"muted": False, "held": True}
        update = _make_update("resume:call-123")
        context = _make_context(
            conference_manager=mock_conference_manager,
            call_state_manager=mock_call_state_manager,
        )

        await handle_callback(update, context)

        mock_conference_manager.resume_channel.assert_awaited_once_with(
            "target-ch-1", "bridge-1",
        )
        assert _panel_states["call-123"]["held"] is False


class TestHandleCallbackHangup:
    """Test hangup callback routing (Req 9.8, 9.9)."""

    @pytest.mark.asyncio
    async def test_hangup_destroys_bridge_and_channels(
        self, mock_ari, mock_call_state_manager, mock_call_tracker,
    ):
        update = _make_update("hangup:call-123")
        context = _make_context(
            ari_manager=mock_ari,
            call_state_manager=mock_call_state_manager,
            call_tracker=mock_call_tracker,
        )

        await handle_callback(update, context)

        mock_ari.destroy_bridge.assert_awaited_once_with("bridge-1")
        mock_ari.hangup_channel.assert_any_await("agent-ch-1")
        mock_ari.hangup_channel.assert_any_await("target-ch-1")

    @pytest.mark.asyncio
    async def test_hangup_ends_call_in_tracker(
        self, mock_ari, mock_call_state_manager, mock_call_tracker,
    ):
        update = _make_update("hangup:call-123")
        context = _make_context(
            ari_manager=mock_ari,
            call_state_manager=mock_call_state_manager,
            call_tracker=mock_call_tracker,
        )

        await handle_callback(update, context)

        mock_call_tracker.end_call.assert_awaited_once_with("call-123", "answered")

    @pytest.mark.asyncio
    async def test_hangup_shows_call_ended(
        self, mock_ari, mock_call_state_manager, mock_call_tracker,
    ):
        _panel_states["call-123"] = {"muted": False, "held": False}
        update = _make_update("hangup:call-123")
        context = _make_context(
            ari_manager=mock_ari,
            call_state_manager=mock_call_state_manager,
            call_tracker=mock_call_tracker,
        )

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()
        call_kwargs = query.edit_message_text.call_args
        assert "Call Ended" in call_kwargs.kwargs["text"]
        assert get_panel_state("call-123") is None


class TestHandleCallbackScaffolds:
    """Test voice_effect and translate scaffolds (Req 11.3, 12.3)."""

    @pytest.mark.asyncio
    async def test_voice_effect_shows_coming_soon(self):
        update = _make_update("voice_effect:call-123")
        context = _make_context()

        await handle_callback(update, context)

        query = update.callback_query
        # answer() is called twice: once at the top of handle_callback, once in the handler
        calls = query.answer.call_args_list
        # The second call should have "Coming Soon"
        assert any("Coming Soon" in str(c) for c in calls)

    @pytest.mark.asyncio
    async def test_translate_shows_coming_soon(self):
        update = _make_update("translate:call-123")
        context = _make_context()

        await handle_callback(update, context)

        query = update.callback_query
        calls = query.answer.call_args_list
        assert any("Coming Soon" in str(c) for c in calls)


class TestHandleCallbackNoop:
    """Test noop callback for disabled buttons."""

    @pytest.mark.asyncio
    async def test_noop_does_nothing(self):
        update = _make_update("noop:call-123")
        context = _make_context()

        await handle_callback(update, context)

        query = update.callback_query
        # Only the initial answer() call, no edit
        query.edit_message_text.assert_not_awaited()


class TestHandleCallbackTransfer:
    """Test transfer callback (Req 9.7)."""

    @pytest.mark.asyncio
    async def test_transfer_shows_prompt(self, mock_ari, mock_call_state_manager):
        update = _make_update("transfer:call-123")
        context = _make_context(
            ari_manager=mock_ari,
            call_state_manager=mock_call_state_manager,
        )

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()
        call_kwargs = query.edit_message_text.call_args
        assert "destination phone number" in call_kwargs.kwargs["text"]

    @pytest.mark.asyncio
    async def test_transfer_sets_pending_state(self, mock_ari, mock_call_state_manager):
        update = _make_update("transfer:call-123")
        context = _make_context(
            ari_manager=mock_ari,
            call_state_manager=mock_call_state_manager,
        )

        await handle_callback(update, context)

        state = get_panel_state("call-123")
        assert state is not None
        assert state.get("transfer_pending") is True


class TestHandleCallbackWarmTransfer:
    """Test warm transfer callback routing (Req 10.2)."""

    @pytest.fixture
    def mock_transfer_manager(self):
        tm = MagicMock()
        tm.complete_warm_transfer = AsyncMock(return_value=True)
        tm.cancel_warm_transfer = AsyncMock(return_value=True)
        tm.remove_party = AsyncMock(return_value=True)
        tm._active_transfers = {}
        return tm

    @pytest.mark.asyncio
    async def test_warm_transfer_shows_prompt(self, mock_transfer_manager, mock_call_state_manager):
        update = _make_update("warm_transfer:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = mock_transfer_manager

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()
        call_kwargs = query.edit_message_text.call_args
        assert "Warm Transfer" in call_kwargs.kwargs["text"]

    @pytest.mark.asyncio
    async def test_warm_transfer_sets_pending_state(self, mock_transfer_manager, mock_call_state_manager):
        update = _make_update("warm_transfer:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = mock_transfer_manager

        await handle_callback(update, context)

        state = get_panel_state("call-123")
        assert state is not None
        assert state.get("warm_transfer_pending") is True

    @pytest.mark.asyncio
    async def test_warm_transfer_unavailable_without_manager(self, mock_call_state_manager):
        update = _make_update("warm_transfer:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)

        await handle_callback(update, context)

        query = update.callback_query
        calls = query.answer.call_args_list
        assert any("unavailable" in str(c) for c in calls)


class TestHandleCallbackBlindTransfer:
    """Test blind transfer callback routing (Req 10.3)."""

    @pytest.fixture
    def mock_transfer_manager(self):
        tm = MagicMock()
        tm._active_transfers = {}
        return tm

    @pytest.mark.asyncio
    async def test_blind_transfer_shows_prompt(self, mock_transfer_manager, mock_call_state_manager):
        update = _make_update("blind_transfer:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = mock_transfer_manager

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()
        call_kwargs = query.edit_message_text.call_args
        assert "Blind Transfer" in call_kwargs.kwargs["text"]

    @pytest.mark.asyncio
    async def test_blind_transfer_sets_pending_state(self, mock_transfer_manager, mock_call_state_manager):
        update = _make_update("blind_transfer:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = mock_transfer_manager

        await handle_callback(update, context)

        state = get_panel_state("call-123")
        assert state is not None
        assert state.get("blind_transfer_pending") is True


class TestHandleCallbackAddParty:
    """Test add party callback routing (Req 10.4)."""

    @pytest.fixture
    def mock_transfer_manager(self):
        tm = MagicMock()
        tm._active_transfers = {}
        return tm

    @pytest.mark.asyncio
    async def test_add_party_shows_prompt(self, mock_transfer_manager, mock_call_state_manager):
        update = _make_update("add_party:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = mock_transfer_manager

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()
        call_kwargs = query.edit_message_text.call_args
        assert "Add Party" in call_kwargs.kwargs["text"]


class TestHandleCallbackCompleteTransfer:
    """Test complete transfer callback routing (Req 10.5)."""

    @pytest.fixture
    def mock_transfer_manager(self):
        from bot.telephony.transfer_manager import TransferContext, TransferType
        tm = MagicMock()
        tm.complete_warm_transfer = AsyncMock(return_value=True)
        ctx = TransferContext(
            transfer_id="tx-1",
            transfer_type=TransferType.WARM,
            call_id="call-123",
            bridge_id="bridge-1",
            originator_telegram_id=12345,
            destination_telegram_id=67890,
        )
        tm._active_transfers = {"tx-1": ctx}
        return tm

    @pytest.mark.asyncio
    async def test_complete_transfer_calls_manager(self, mock_transfer_manager, mock_call_state_manager):
        update = _make_update("complete_transfer:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = mock_transfer_manager

        await handle_callback(update, context)

        mock_transfer_manager.complete_warm_transfer.assert_awaited_once_with("tx-1")

    @pytest.mark.asyncio
    async def test_complete_transfer_shows_completed_message(self, mock_transfer_manager, mock_call_state_manager):
        update = _make_update("complete_transfer:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = mock_transfer_manager

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()
        call_kwargs = query.edit_message_text.call_args
        assert "Transfer Completed" in call_kwargs.kwargs["text"]

    @pytest.mark.asyncio
    async def test_complete_transfer_no_active_transfer(self, mock_call_state_manager):
        tm = MagicMock()
        tm._active_transfers = {}
        update = _make_update("complete_transfer:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = tm

        await handle_callback(update, context)

        query = update.callback_query
        calls = query.answer.call_args_list
        assert any("No active transfer" in str(c) for c in calls)


class TestHandleCallbackCancelTransfer:
    """Test cancel transfer callback routing (Req 10.6)."""

    @pytest.fixture
    def mock_transfer_manager(self):
        from bot.telephony.transfer_manager import TransferContext, TransferType
        tm = MagicMock()
        tm.cancel_warm_transfer = AsyncMock(return_value=True)
        ctx = TransferContext(
            transfer_id="tx-1",
            transfer_type=TransferType.WARM,
            call_id="call-123",
            bridge_id="bridge-1",
            originator_telegram_id=12345,
            destination_telegram_id=67890,
        )
        tm._active_transfers = {"tx-1": ctx}
        return tm

    @pytest.mark.asyncio
    async def test_cancel_transfer_calls_manager(self, mock_transfer_manager, mock_call_state_manager):
        _panel_states["call-123"] = {"muted": False, "held": False}
        update = _make_update("cancel_transfer:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = mock_transfer_manager

        await handle_callback(update, context)

        mock_transfer_manager.cancel_warm_transfer.assert_awaited_once_with("tx-1")

    @pytest.mark.asyncio
    async def test_cancel_transfer_restores_panel(self, mock_transfer_manager, mock_call_state_manager):
        _panel_states["call-123"] = {"muted": False, "held": False}
        update = _make_update("cancel_transfer:call-123")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = mock_transfer_manager

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()


class TestHandleCallbackRemoveParty:
    """Test remove party callback routing (Req 9.5, 9.6)."""

    @pytest.fixture
    def mock_transfer_manager(self):
        tm = MagicMock()
        tm.remove_party = AsyncMock(return_value=True)
        tm._active_transfers = {}
        return tm

    @pytest.mark.asyncio
    async def test_remove_party_calls_manager(self, mock_transfer_manager, mock_call_state_manager):
        _panel_states["call-123"] = {"muted": False, "held": False}
        update = _make_update("remove_party:call-123:ch-99")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = mock_transfer_manager

        await handle_callback(update, context)

        mock_transfer_manager.remove_party.assert_awaited_once_with("call-123", "ch-99")

    @pytest.mark.asyncio
    async def test_remove_party_failure_shows_alert(self, mock_call_state_manager):
        tm = MagicMock()
        tm.remove_party = AsyncMock(return_value=False)
        tm._active_transfers = {}
        update = _make_update("remove_party:call-123:ch-99")
        context = _make_context(call_state_manager=mock_call_state_manager)
        context.bot_data["transfer_manager"] = tm

        await handle_callback(update, context)

        query = update.callback_query
        calls = query.answer.call_args_list
        assert any("Failed to remove" in str(c) for c in calls)


class TestPanelStateHelpers:
    """Test get_panel_state and clear_panel_state."""

    def test_get_returns_none_for_unknown(self):
        assert get_panel_state("unknown") is None

    def test_get_returns_state(self):
        _panel_states["call-1"] = {"muted": True, "held": False}
        assert get_panel_state("call-1") == {"muted": True, "held": False}

    def test_clear_removes_state(self):
        _panel_states["call-1"] = {"muted": True, "held": False}
        clear_panel_state("call-1")
        assert get_panel_state("call-1") is None

    def test_clear_noop_for_unknown(self):
        clear_panel_state("unknown")  # should not raise


# ── Patch Session Panel tests (Req 5.1) ──────────────────────────────


class TestBuildPatchPanelKeyboard:
    """Test the inline keyboard builder for patch session panels."""

    def test_listen_only_mode_shows_switch_to_full(self):
        kb = _build_patch_panel_keyboard("sess-1", mode="listen_only")
        buttons = kb.inline_keyboard
        assert len(buttons) == 3  # 3 rows: switch, mute, leave
        assert "Full Participation" in buttons[0][0].text
        assert buttons[0][0].callback_data == "patch_switch:sess-1:full_participation"

    def test_full_participation_mode_shows_switch_to_listen(self):
        kb = _build_patch_panel_keyboard("sess-1", mode="full_participation")
        assert "Listen Only" in kb.inline_keyboard[0][0].text
        assert kb.inline_keyboard[0][0].callback_data == "patch_switch:sess-1:listen_only"

    def test_mute_button_default_state(self):
        kb = _build_patch_panel_keyboard("sess-1")
        mute_btn = kb.inline_keyboard[1][0]
        assert "Mute" in mute_btn.text
        assert mute_btn.callback_data == "patch_mute:sess-1"

    def test_muted_state_shows_unmute(self):
        kb = _build_patch_panel_keyboard("sess-1", muted=True)
        mute_btn = kb.inline_keyboard[1][0]
        assert "Unmute" in mute_btn.text

    def test_leave_button(self):
        kb = _build_patch_panel_keyboard("sess-1")
        leave_btn = kb.inline_keyboard[2][0]
        assert "Leave Call" in leave_btn.text
        assert leave_btn.callback_data == "patch_leave:sess-1"

    def test_callback_data_format(self):
        """All callback data follows 'action:session_id' or 'action:session_id:extra' format."""
        kb = _build_patch_panel_keyboard("abc123")
        for row in kb.inline_keyboard:
            for btn in row:
                parts = btn.callback_data.split(":")
                assert len(parts) >= 2
                assert parts[1] == "abc123"


class TestHandleCallbackPatchSwitch:
    """Test patch_switch callback routing (Req 5.1, 5.2, 5.3)."""

    @pytest.fixture
    def mock_call_patcher(self):
        patcher = MagicMock()
        patcher.switch_mode = AsyncMock(return_value=True)
        return patcher

    @pytest.mark.asyncio
    async def test_patch_switch_calls_switch_mode(self, mock_call_patcher):
        update = _make_update("patch_switch:sess-1:full_participation")
        context = _make_context()
        context.bot_data["call_patcher"] = mock_call_patcher

        await handle_callback(update, context)

        from bot.telephony.call_patcher import PatchMode
        mock_call_patcher.switch_mode.assert_awaited_once_with(
            "sess-1", PatchMode.FULL_PARTICIPATION
        )

    @pytest.mark.asyncio
    async def test_patch_switch_updates_panel_state(self, mock_call_patcher):
        _patch_panel_states["sess-1"] = {"muted": False, "mode": "listen_only"}
        update = _make_update("patch_switch:sess-1:full_participation")
        context = _make_context()
        context.bot_data["call_patcher"] = mock_call_patcher

        await handle_callback(update, context)

        assert _patch_panel_states["sess-1"]["mode"] == "full_participation"

    @pytest.mark.asyncio
    async def test_patch_switch_edits_message(self, mock_call_patcher):
        _patch_panel_states["sess-1"] = {"muted": False, "mode": "listen_only"}
        update = _make_update("patch_switch:sess-1:full_participation")
        context = _make_context()
        context.bot_data["call_patcher"] = mock_call_patcher

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_patch_switch_failure_shows_alert(self):
        mock_patcher = MagicMock()
        mock_patcher.switch_mode = AsyncMock(return_value=False)

        update = _make_update("patch_switch:sess-1:full_participation")
        context = _make_context()
        context.bot_data["call_patcher"] = mock_patcher

        await handle_callback(update, context)

        query = update.callback_query
        calls = query.answer.call_args_list
        assert any("Failed to switch mode" in str(c) for c in calls)

    @pytest.mark.asyncio
    async def test_patch_switch_no_patcher_shows_unavailable(self):
        update = _make_update("patch_switch:sess-1:full_participation")
        context = _make_context()

        await handle_callback(update, context)

        query = update.callback_query
        calls = query.answer.call_args_list
        assert any("unavailable" in str(c) for c in calls)


class TestHandleCallbackPatchMute:
    """Test patch_mute callback routing (Req 5.1)."""

    @pytest.fixture
    def mock_call_patcher_with_session(self):
        from bot.telephony.call_patcher import PatchSession, PatchMode
        patcher = MagicMock()
        session = PatchSession(
            session_id="sess-1",
            patcher_telegram_id=12345,
            patcher_channel_id="patcher-ch-1",
            target_call_id="call-1",
            target_bridge_id="bridge-1",
            mode=PatchMode.LISTEN_ONLY,
        )
        patcher._sessions = {"sess-1": session}
        patcher._ari = MagicMock()
        patcher._ari.mute_channel = AsyncMock(return_value=True)
        patcher._ari.unmute_channel = AsyncMock(return_value=True)
        return patcher

    @pytest.mark.asyncio
    async def test_patch_mute_toggles_to_muted(self, mock_call_patcher_with_session):
        _patch_panel_states["sess-1"] = {"muted": False, "mode": "listen_only"}
        update = _make_update("patch_mute:sess-1")
        context = _make_context()
        context.bot_data["call_patcher"] = mock_call_patcher_with_session

        await handle_callback(update, context)

        mock_call_patcher_with_session._ari.mute_channel.assert_awaited_once_with("patcher-ch-1")
        assert _patch_panel_states["sess-1"]["muted"] is True

    @pytest.mark.asyncio
    async def test_patch_mute_toggles_to_unmuted(self, mock_call_patcher_with_session):
        _patch_panel_states["sess-1"] = {"muted": True, "mode": "listen_only"}
        update = _make_update("patch_mute:sess-1")
        context = _make_context()
        context.bot_data["call_patcher"] = mock_call_patcher_with_session

        await handle_callback(update, context)

        mock_call_patcher_with_session._ari.unmute_channel.assert_awaited_once_with("patcher-ch-1")
        assert _patch_panel_states["sess-1"]["muted"] is False

    @pytest.mark.asyncio
    async def test_patch_mute_session_not_found(self):
        patcher = MagicMock()
        patcher._sessions = {}
        update = _make_update("patch_mute:unknown-sess")
        context = _make_context()
        context.bot_data["call_patcher"] = patcher

        await handle_callback(update, context)

        query = update.callback_query
        calls = query.answer.call_args_list
        assert any("not found" in str(c) for c in calls)


class TestHandleCallbackPatchLeave:
    """Test patch_leave callback routing (Req 5.1, 5.4)."""

    @pytest.fixture
    def mock_call_patcher(self):
        patcher = MagicMock()
        patcher.leave_call = AsyncMock(return_value=True)
        return patcher

    @pytest.mark.asyncio
    async def test_patch_leave_calls_leave_call(self, mock_call_patcher):
        update = _make_update("patch_leave:sess-1")
        context = _make_context()
        context.bot_data["call_patcher"] = mock_call_patcher

        await handle_callback(update, context)

        mock_call_patcher.leave_call.assert_awaited_once_with("sess-1")

    @pytest.mark.asyncio
    async def test_patch_leave_clears_state(self, mock_call_patcher):
        _patch_panel_states["sess-1"] = {"muted": False, "mode": "listen_only"}
        update = _make_update("patch_leave:sess-1")
        context = _make_context()
        context.bot_data["call_patcher"] = mock_call_patcher

        await handle_callback(update, context)

        assert get_patch_panel_state("sess-1") is None

    @pytest.mark.asyncio
    async def test_patch_leave_shows_left_message(self, mock_call_patcher):
        update = _make_update("patch_leave:sess-1")
        context = _make_context()
        context.bot_data["call_patcher"] = mock_call_patcher

        await handle_callback(update, context)

        query = update.callback_query
        query.edit_message_text.assert_awaited_once()
        call_kwargs = query.edit_message_text.call_args
        assert "Left Call" in call_kwargs.kwargs["text"]

    @pytest.mark.asyncio
    async def test_patch_leave_failure_shows_alert(self):
        patcher = MagicMock()
        patcher.leave_call = AsyncMock(return_value=False)

        update = _make_update("patch_leave:sess-1")
        context = _make_context()
        context.bot_data["call_patcher"] = patcher

        await handle_callback(update, context)

        query = update.callback_query
        calls = query.answer.call_args_list
        assert any("Failed to leave" in str(c) for c in calls)


class TestPatchPanelStateHelpers:
    """Test get_patch_panel_state and clear_patch_panel_state."""

    def test_get_returns_none_for_unknown(self):
        assert get_patch_panel_state("unknown") is None

    def test_get_returns_state(self):
        _patch_panel_states["sess-1"] = {"muted": True, "mode": "full_participation"}
        assert get_patch_panel_state("sess-1") == {"muted": True, "mode": "full_participation"}

    def test_clear_removes_state(self):
        _patch_panel_states["sess-1"] = {"muted": True, "mode": "listen_only"}
        clear_patch_panel_state("sess-1")
        assert get_patch_panel_state("sess-1") is None

    def test_clear_noop_for_unknown(self):
        clear_patch_panel_state("unknown")  # should not raise
