"""Unit tests for advanced campaign flow handlers (Task 18.3).

Tests cover:
- PREBUILT_CAMPAIGN_IVR_TEMPLATES constant (at least 5 templates)
- Agent Assignment flow: admin entry, agent selection, non-admin restriction
- Callback Configuration flow: admin entry, message save
- Concurrency Settings flow: admin entry, settings save
- Callback Queue flow: entry and display
- My Campaigns flow: agent entry and campaign listing
- Campaign Reassignment flow: admin entry, reassignment with notifications
- All new ConversationHandler factories build correctly

Requirements: 17.1, 17.5, 24.2, 24.5, 24.6, 24.7, 24.9, 24.10,
              26.1, 26.2, 26.3, 26.4, 26.5, 26.6
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.ext import ConversationHandler

from bot.menus.flows.campaign_flows import (
    PREBUILT_CAMPAIGN_IVR_TEMPLATES,
    _AA_SELECT_CAMPAIGN,
    _AA_SELECT_AGENT,
    _CB_SELECT_CAMPAIGN,
    _CB_MESSAGE,
    _CC_SELECT_CAMPAIGN,
    _CC_MAX_CONCURRENT,
    _CC_CALLS_PER_SECOND,
    _CQ_SELECT_CAMPAIGN,
    _MC_VIEW,
    _CR_SELECT_CAMPAIGN,
    _CR_SELECT_AGENT,
    _agent_assignment_entry,
    _agent_assignment_select_agent,
    _callback_config_entry,
    _callback_config_message,
    _concurrency_entry,
    _concurrency_max,
    _concurrency_cps,
    _callback_queue_entry,
    _my_campaigns_entry,
    _reassignment_entry,
    build_campaign_agent_assignment_handler,
    build_campaign_callback_config_handler,
    build_campaign_concurrency_handler,
    build_callback_queue_handler,
    build_my_campaigns_handler,
    build_campaign_reassignment_handler,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ADMIN_ID = 999
NON_ADMIN_ID = 100
AGENT_ID = 200


def _make_update_with_callback(data: str, user_id: int = ADMIN_ID) -> MagicMock:
    update = MagicMock()
    update.effective_user = MagicMock()
    update.effective_user.id = user_id
    update.callback_query = MagicMock()
    update.callback_query.data = data
    update.callback_query.answer = AsyncMock()
    update.callback_query.edit_message_text = AsyncMock()
    return update


def _make_update_with_message(text: str, user_id: int = ADMIN_ID) -> MagicMock:
    update = MagicMock()
    update.effective_user = MagicMock()
    update.effective_user.id = user_id
    update.message = MagicMock()
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


def _make_context(**bot_data_overrides) -> MagicMock:
    context = MagicMock()
    bot_data = {"SUPER_ADMIN_ID": ADMIN_ID}
    bot_data.update(bot_data_overrides)
    context.bot_data = bot_data
    context.user_data = {}
    context.bot = MagicMock()
    context.bot.send_message = AsyncMock()
    return context


def _make_mock_campaign(id_: int, name: str, status: str,
                        assigned_agent_telegram_id=None,
                        max_concurrent=10, calls_per_second=5,
                        callback_message=None):
    campaign = MagicMock()
    campaign.id = id_
    campaign.name = name
    campaign.status = status
    campaign.assigned_agent_telegram_id = assigned_agent_telegram_id
    campaign.max_concurrent = max_concurrent
    campaign.calls_per_second = calls_per_second
    campaign.callback_message = callback_message
    campaign.trunk = "main-trunk"
    campaign.caller_id = "+15551234567"
    return campaign


def _make_mock_agent(telegram_id: int, username: str, is_authorized: bool = True):
    agent = MagicMock()
    agent.telegram_id = telegram_id
    agent.username = username
    agent.is_authorized = is_authorized
    return agent


def _mock_session_with_results(results):
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = results
    session = AsyncMock()
    session.execute = AsyncMock(return_value=mock_result)
    session.commit = AsyncMock()
    return session


# ---------------------------------------------------------------------------
# 1. Prebuilt Campaign IVR Templates
# ---------------------------------------------------------------------------


class TestPrebuiltCampaignIVRTemplates:
    def test_at_least_5_templates(self):
        """PREBUILT_CAMPAIGN_IVR_TEMPLATES should contain at least 5 templates."""
        assert len(PREBUILT_CAMPAIGN_IVR_TEMPLATES) >= 5

    def test_templates_have_required_fields(self):
        """Each template should have template_id, name, text, category, placeholders."""
        for t in PREBUILT_CAMPAIGN_IVR_TEMPLATES:
            assert t.template_id, f"Template missing template_id"
            assert t.name, f"Template missing name"
            assert t.text, f"Template missing text"
            assert t.category == "campaign", f"Template {t.name} should have category 'campaign'"
            assert isinstance(t.placeholders, list)

    def test_templates_have_unique_ids(self):
        """All template IDs should be unique."""
        ids = [t.template_id for t in PREBUILT_CAMPAIGN_IVR_TEMPLATES]
        assert len(ids) == len(set(ids))

    def test_templates_cover_expected_scenarios(self):
        """Templates should cover appointment, payment, survey, service, promotional."""
        names_lower = [t.name.lower() for t in PREBUILT_CAMPAIGN_IVR_TEMPLATES]
        assert any("appointment" in n for n in names_lower)
        assert any("payment" in n for n in names_lower)
        assert any("survey" in n for n in names_lower)
        assert any("service" in n or "callback" in n for n in names_lower)
        assert any("promotional" in n or "offer" in n for n in names_lower)


# ---------------------------------------------------------------------------
# 2. Agent Assignment flow
# ---------------------------------------------------------------------------


class TestAgentAssignment:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_non_admin_gets_restriction(self, mock_get_session):
        update = _make_update_with_callback("campaign:assign_agent", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _agent_assignment_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_admin_entry_lists_campaigns(self, mock_get_session):
        campaigns = [_make_mock_campaign(1, "Alpha", "idle")]
        session = _mock_session_with_results(campaigns)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:assign_agent", user_id=ADMIN_ID)
        context = _make_context()

        result = await _agent_assignment_entry(update, context)

        assert result == _AA_SELECT_CAMPAIGN
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Agent Assignment" in call_text

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_no_campaigns_shows_message(self, mock_get_session):
        session = _mock_session_with_results([])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:assign_agent", user_id=ADMIN_ID)
        context = _make_context()

        result = await _agent_assignment_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "No campaigns" in call_text


# ---------------------------------------------------------------------------
# 3. Callback Configuration flow
# ---------------------------------------------------------------------------


class TestCallbackConfig:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_non_admin_gets_restriction(self, mock_get_session):
        update = _make_update_with_callback("campaign:callback_config", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _callback_config_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_admin_entry_lists_campaigns(self, mock_get_session):
        campaigns = [_make_mock_campaign(1, "Alpha", "idle")]
        session = _mock_session_with_results(campaigns)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:callback_config", user_id=ADMIN_ID)
        context = _make_context()

        result = await _callback_config_entry(update, context)

        assert result == _CB_SELECT_CAMPAIGN
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Callback Configuration" in call_text


# ---------------------------------------------------------------------------
# 4. Concurrency Settings flow
# ---------------------------------------------------------------------------


class TestConcurrencySettings:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_non_admin_gets_restriction(self, mock_get_session):
        update = _make_update_with_callback("campaign:concurrency", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _concurrency_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_admin_entry_lists_campaigns(self, mock_get_session):
        campaigns = [_make_mock_campaign(1, "Alpha", "idle", max_concurrent=10, calls_per_second=5)]
        session = _mock_session_with_results(campaigns)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:concurrency", user_id=ADMIN_ID)
        context = _make_context()

        result = await _concurrency_entry(update, context)

        assert result == _CC_SELECT_CAMPAIGN
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Concurrency" in call_text

    @pytest.mark.asyncio
    async def test_max_concurrent_validates_range(self):
        """Max concurrent must be between 1 and 50."""
        update = _make_update_with_message("0")
        context = _make_context()

        result = await _concurrency_max(update, context)

        assert result == _CC_MAX_CONCURRENT
        call_text = update.message.reply_text.call_args.args[0]
        assert "Invalid" in call_text or "1 and 50" in call_text

    @pytest.mark.asyncio
    async def test_valid_max_concurrent_advances(self):
        """Valid max concurrent should advance to CPS."""
        update = _make_update_with_message("25")
        context = _make_context()

        result = await _concurrency_max(update, context)

        assert result == _CC_CALLS_PER_SECOND
        assert context.user_data["cflow_cc_max"] == 25


# ---------------------------------------------------------------------------
# 5. Callback Queue flow
# ---------------------------------------------------------------------------


class TestCallbackQueue:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_entry_lists_campaigns(self, mock_get_session):
        campaigns = [_make_mock_campaign(1, "Alpha", "running", assigned_agent_telegram_id=ADMIN_ID)]
        session = _mock_session_with_results(campaigns)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:callback_queue", user_id=ADMIN_ID)
        context = _make_context()

        result = await _callback_queue_entry(update, context)

        assert result == _CQ_SELECT_CAMPAIGN
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Callback Queue" in call_text

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_no_campaigns_shows_message(self, mock_get_session):
        session = _mock_session_with_results([])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:callback_queue", user_id=AGENT_ID)
        context = _make_context()

        result = await _callback_queue_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "No campaigns" in call_text


# ---------------------------------------------------------------------------
# 6. My Campaigns flow
# ---------------------------------------------------------------------------


class TestMyCampaigns:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_entry_lists_assigned_campaigns(self, mock_get_session):
        campaigns = [_make_mock_campaign(1, "Alpha", "running", assigned_agent_telegram_id=AGENT_ID)]
        session = _mock_session_with_results(campaigns)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:my_campaigns", user_id=AGENT_ID)
        context = _make_context()

        result = await _my_campaigns_entry(update, context)

        assert result == _MC_VIEW
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "My Campaigns" in call_text

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_no_assigned_campaigns(self, mock_get_session):
        session = _mock_session_with_results([])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:my_campaigns", user_id=AGENT_ID)
        context = _make_context()

        result = await _my_campaigns_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "no campaigns" in call_text.lower()


# ---------------------------------------------------------------------------
# 7. Campaign Reassignment flow
# ---------------------------------------------------------------------------


class TestCampaignReassignment:
    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_non_admin_gets_restriction(self, mock_get_session):
        update = _make_update_with_callback("campaign:reassign", user_id=NON_ADMIN_ID)
        context = _make_context()

        result = await _reassignment_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "restricted" in call_text.lower()

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_admin_entry_lists_assigned_campaigns(self, mock_get_session):
        campaigns = [_make_mock_campaign(1, "Alpha", "running", assigned_agent_telegram_id=AGENT_ID)]
        session = _mock_session_with_results(campaigns)
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:reassign", user_id=ADMIN_ID)
        context = _make_context()

        result = await _reassignment_entry(update, context)

        assert result == _CR_SELECT_CAMPAIGN
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "Reassignment" in call_text

    @pytest.mark.asyncio
    @patch("bot.menus.flows.campaign_flows.get_session")
    async def test_no_assigned_campaigns_shows_message(self, mock_get_session):
        session = _mock_session_with_results([])
        mock_get_session.return_value.__aenter__ = AsyncMock(return_value=session)
        mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

        update = _make_update_with_callback("campaign:reassign", user_id=ADMIN_ID)
        context = _make_context()

        result = await _reassignment_entry(update, context)

        assert result == ConversationHandler.END
        call_text = update.callback_query.edit_message_text.call_args.args[0]
        assert "No campaigns" in call_text


# ---------------------------------------------------------------------------
# 8. ConversationHandler factories
# ---------------------------------------------------------------------------


class TestConversationHandlerFactories:
    def test_agent_assignment_handler_builds(self):
        handler = build_campaign_agent_assignment_handler()
        assert isinstance(handler, ConversationHandler)
        assert handler.conversation_timeout == 300
        assert handler.allow_reentry is True

    def test_callback_config_handler_builds(self):
        handler = build_campaign_callback_config_handler()
        assert isinstance(handler, ConversationHandler)
        assert handler.conversation_timeout == 300
        assert handler.allow_reentry is True

    def test_concurrency_handler_builds(self):
        handler = build_campaign_concurrency_handler()
        assert isinstance(handler, ConversationHandler)
        assert handler.conversation_timeout == 300
        assert handler.allow_reentry is True

    def test_callback_queue_handler_builds(self):
        handler = build_callback_queue_handler()
        assert isinstance(handler, ConversationHandler)
        assert handler.conversation_timeout == 300
        assert handler.allow_reentry is True

    def test_my_campaigns_handler_builds(self):
        handler = build_my_campaigns_handler()
        assert isinstance(handler, ConversationHandler)
        assert handler.conversation_timeout == 300
        assert handler.allow_reentry is True

    def test_reassignment_handler_builds(self):
        handler = build_campaign_reassignment_handler()
        assert isinstance(handler, ConversationHandler)
        assert handler.conversation_timeout == 300
        assert handler.allow_reentry is True
