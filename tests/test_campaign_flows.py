"""Unit tests for bot.menus.flows.campaign_flows — Campaign management flows.

Tests cover:
- Campaign Mode restriction for non-admin
- New Campaign flow: valid name → trunk selection → caller ID
- Campaign status display with campaigns list
- Start Campaign with filtered (idle/paused) campaign lists
- Pause Campaign with filtered (running) campaign lists
- Stop Campaign with filtered (running/paused) campaign lists
- Cancel returns to campaigns menu (ConversationHandler.END)

Requirements: 7.5, 8.2, 8.3, 8.4, 8.5
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.ext import ConversationHandler

from bot.menus.flows.campaign_flows import (
    _NC_TRUNK,
    _NC_CID,
    _cflow_cancel,
    _new_campaign_entry,
    _new_campaign_name,
    _new_campaign_trunk,
    _campaign_status_entry,
    _start_campaign_entry,
    _pause_campaign_entry,
    _stop_campaign_entry,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ADMIN_ID = 999
NON_ADMIN_ID = 100


def _make_update_with_callback(data: str, user_id: int = ADMIN_ID) -> MagicMock:
    """Build a mock Update whose .callback_query.data is *data*."""
    update = MagicMock()
    update.effective_user = MagicMock()
    update.effective_user.id = user_id
    update.callback_query = MagicMock()
    update.callback_query.data = data
    update.callback_query.answer = AsyncMock()
    update.callback_query.edit_message_text = AsyncMock()
    update.callback_query.from_user = MagicMock()
    update.callback_query.from_user.id = user_id
    return update


def _make_update_with_message(text: str, user_id: int = ADMIN_ID) -> MagicMock:
    """Build a mock Update whose .message.text is *text*."""
    update = MagicMock()
    update.effective_user = MagicMock()
    update.effective_user.id = user_id
    update.message = MagicMock()
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


def _make_context(**bot_data_overrides) -> MagicMock:
    """Build a minimal mock PTB context."""
    context = MagicMock()
    bot_data = {"SUPER_ADMIN_ID": ADMIN_ID}
    bot_data.update(bot_data_overrides)
    context.bot_data = bot_data
    context.user_data = {}
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()
    return context


def _make_mock_campaign(id_: int, name: str, status: str, trunk: str = "main-trunk",
                        caller_id: str = "+15551234567", ivr_prompt_file: str = "prompt.wav"):
    """Return a MagicMock that behaves like a Campaign row."""
    campaign = MagicMock()
    campaign.id = id_
    campaign.name = name
    campaign.status = status
    campaign.trunk = trunk
    campaign.caller_id = caller_id
    campaign.ivr_prompt_file = ivr_prompt_file
    return campaign


def _mock_session_with_campaigns(campaigns):
    """Return an async context manager mock whose execute().scalars().all() returns *campaigns*."""
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = campaigns

    session = AsyncMock()
    session.execute = AsyncMock(return_value=mock_result)
    session.commit = AsyncMock()
    return session


# ---------------------------------------------------------------------------
# 1. Campaign Mode restriction for non-admin
# ---------------------------------------------------------------------------


class TestNewCampaignRestriction:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_non_admin_gets_restriction(self, mock_get_session):
        """Non-admin user pressing New Campaign should see restriction message and END."""
        update = _make_update_with_callback("campaign:new", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _new_campaign_entry(update, context)

        assert result == ConversationHandler.END
        update.callback_query.answer.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()


# ---------------------------------------------------------------------------
# 2. New Campaign flow with valid inputs
# ---------------------------------------------------------------------------


class TestNewCampaignFlow:
    @pytest.mark.asyncio
    async def test_admin_entry_prompts_for_name(self):
        """Admin pressing New Campaign should prompt for campaign name and return _NC_NAME."""
        update = _make_update_with_callback("campaign:new", user_id=ADMIN_ID)
        context = _make_context()

        from bot.menus.flows.campaign_flows import _NC_NAME
        result = await _new_campaign_entry(update, context)

        assert result == _NC_NAME
        update.callback_query.answer.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "New Campaign" in call_text
        assert "name" in call_text.lower()

    @pytest.mark.asyncio
    async def test_valid_name_advances_to_trunk(self):
        """Valid campaign name should store name and return _NC_TRUNK."""
        update = _make_update_with_message("Test Campaign")
        context = _make_context()

        result = await _new_campaign_name(update, context)

        assert result == _NC_TRUNK
        assert context.user_data["cflow_new"]["name"] == "Test Campaign"
        call_text = update.message.reply_text.call_args.args[0]
        assert "Test Campaign" in call_text
        assert "trunk" in call_text.lower()

    @pytest.mark.asyncio
    async def test_valid_trunk_advances_to_cid(self):
        """Valid trunk selection should store trunk and return _NC_CID."""
        update = _make_update_with_callback("cflow:trunk:main-trunk", user_id=ADMIN_ID)
        context = _make_context()
        context.user_data["cflow_new"] = {"name": "Test Campaign"}

        result = await _new_campaign_trunk(update, context)

        assert result == _NC_CID
        assert context.user_data["cflow_new"]["trunk"] == "main-trunk"
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "caller id" in call_text.lower()


# ---------------------------------------------------------------------------
# 3. Campaign status display
# ---------------------------------------------------------------------------


class TestCampaignStatus:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_status_lists_campaigns(self, mock_get_session):
        """Campaign status entry should list campaigns as buttons."""
        campaigns = [
            _make_mock_campaign(1, "Alpha", "running"),
            _make_mock_campaign(2, "Beta", "idle"),
        ]
        session = _mock_session_with_campaigns(campaigns)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:status", user_id=ADMIN_ID)
        context = _make_context()

        from bot.menus.flows.campaign_flows import _CS_SELECT
        result = await _campaign_status_entry(update, context)

        assert result == _CS_SELECT
        call_kwargs = update.callback_query.edit_message_text.call_args
        call_text = call_kwargs.args[0]
        assert "Campaign Status" in call_text
        # Verify keyboard was passed with campaign buttons
        reply_markup = call_kwargs.kwargs.get("reply_markup") or call_kwargs[1].get("reply_markup")
        buttons_flat = [btn for row in reply_markup.inline_keyboard for btn in row]
        button_labels = [btn.text for btn in buttons_flat]
        assert any("Alpha" in label for label in button_labels)
        assert any("Beta" in label for label in button_labels)

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_status_no_campaigns(self, mock_get_session):
        """Campaign status with no campaigns should show 'No campaigns' and END."""
        session = _mock_session_with_campaigns([])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:status", user_id=ADMIN_ID)
        context = _make_context()

        result = await _campaign_status_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "No campaigns" in call_text


# ---------------------------------------------------------------------------
# 4. Start Campaign with filtered campaign lists
# ---------------------------------------------------------------------------


class TestStartCampaign:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_start_shows_idle_campaigns(self, mock_get_session):
        """Start campaign entry should list idle/paused campaigns."""
        campaigns = [
            _make_mock_campaign(1, "Alpha", "idle"),
        ]
        session = _mock_session_with_campaigns(campaigns)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:start", user_id=ADMIN_ID)
        context = _make_context()

        from bot.menus.flows.campaign_flows import _SC_SELECT
        result = await _start_campaign_entry(update, context)

        assert result == _SC_SELECT
        call_kwargs = update.callback_query.edit_message_text.call_args
        call_text = call_kwargs.args[0]
        assert "Start Campaign" in call_text
        reply_markup = call_kwargs.kwargs.get("reply_markup") or call_kwargs[1].get("reply_markup")
        buttons_flat = [btn for row in reply_markup.inline_keyboard for btn in row]
        button_labels = [btn.text for btn in buttons_flat]
        assert any("Alpha" in label for label in button_labels)

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_start_no_idle_campaigns(self, mock_get_session):
        """Start campaign with no idle/paused campaigns should show message and END."""
        session = _mock_session_with_campaigns([])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:start", user_id=ADMIN_ID)
        context = _make_context()

        result = await _start_campaign_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "No campaigns" in call_text.lower() or "no campaigns" in call_text.lower()


# ---------------------------------------------------------------------------
# 5. Pause and Stop Campaign
# ---------------------------------------------------------------------------


class TestPauseCampaign:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_pause_shows_running_campaigns(self, mock_get_session):
        """Pause campaign entry should list running campaigns."""
        campaigns = [
            _make_mock_campaign(1, "Alpha", "running"),
        ]
        session = _mock_session_with_campaigns(campaigns)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:pause", user_id=ADMIN_ID)
        context = _make_context()

        from bot.menus.flows.campaign_flows import _PC_SELECT
        result = await _pause_campaign_entry(update, context)

        assert result == _PC_SELECT
        call_kwargs = update.callback_query.edit_message_text.call_args
        call_text = call_kwargs.args[0]
        assert "Pause Campaign" in call_text
        reply_markup = call_kwargs.kwargs.get("reply_markup") or call_kwargs[1].get("reply_markup")
        buttons_flat = [btn for row in reply_markup.inline_keyboard for btn in row]
        button_labels = [btn.text for btn in buttons_flat]
        assert any("Alpha" in label for label in button_labels)

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_pause_no_running_campaigns(self, mock_get_session):
        """Pause campaign with no running campaigns should show message and END."""
        session = _mock_session_with_campaigns([])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:pause", user_id=ADMIN_ID)
        context = _make_context()

        result = await _pause_campaign_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "No running" in call_text


class TestStopCampaign:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_stop_shows_running_paused_campaigns(self, mock_get_session):
        """Stop campaign entry should list running/paused campaigns."""
        campaigns = [
            _make_mock_campaign(1, "Alpha", "running"),
            _make_mock_campaign(2, "Beta", "paused"),
        ]
        session = _mock_session_with_campaigns(campaigns)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:stop", user_id=ADMIN_ID)
        context = _make_context()

        from bot.menus.flows.campaign_flows import _STC_SELECT
        result = await _stop_campaign_entry(update, context)

        assert result == _STC_SELECT
        call_kwargs = update.callback_query.edit_message_text.call_args
        call_text = call_kwargs.args[0]
        assert "Stop Campaign" in call_text
        reply_markup = call_kwargs.kwargs.get("reply_markup") or call_kwargs[1].get("reply_markup")
        buttons_flat = [btn for row in reply_markup.inline_keyboard for btn in row]
        button_labels = [btn.text for btn in buttons_flat]
        assert any("Alpha" in label for label in button_labels)
        assert any("Beta" in label for label in button_labels)

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_stop_no_stoppable_campaigns(self, mock_get_session):
        """Stop campaign with no running/paused campaigns should show message and END."""
        session = _mock_session_with_campaigns([])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:stop", user_id=ADMIN_ID)
        context = _make_context()

        result = await _stop_campaign_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "No running" in call_text.lower() or "no running" in call_text.lower()


# ---------------------------------------------------------------------------
# 6. Cancel returns to campaigns menu
# ---------------------------------------------------------------------------


class TestCflowCancel:
    @pytest.mark.asyncio
    async def test_cancel_returns_end(self):
        """Cancel should return ConversationHandler.END and show cancellation message."""
        update = _make_update_with_callback("cflow:cancel", user_id=ADMIN_ID)
        context = _make_context()
        context.user_data["cflow_new"] = {"name": "partial"}
        context.user_data["cflow_import_campaign_id"] = 42

        result = await _cflow_cancel(update, context)

        assert result == ConversationHandler.END
        update.callback_query.answer.assert_awaited_once()
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Cancelled" in call_text or "cancelled" in call_text.lower()
        # Verify state was cleaned up
        assert "cflow_new" not in context.user_data
        assert "cflow_import_campaign_id" not in context.user_data
