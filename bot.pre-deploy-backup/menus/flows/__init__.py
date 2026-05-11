"""Conversation-flow aggregator for the button-driven UI.

Each flow module in this package exports one or more
``build_*_handler()`` factory functions that return
``ConversationHandler`` instances.  The :func:`get_all_conversation_handlers`
function collects them all so ``bot.main`` can register them in a
single handler group.

Requirements: 18.1, 18.2, 18.3
"""

from __future__ import annotations

from telegram.ext import ConversationHandler

# Self-service flows
from .self_service_flows import (
    build_set_phone_handler,
    build_set_cid_handler,
    build_set_cidname_handler,
)

# Route flows
from .route_flows import (
    build_set_route_handler,
    build_route_config_handler,
)

# Quick setup flows
from .quick_setup import build_quick_setup_handler

# Admin setup flow
from .admin_setup import build_admin_setup_handler

# Call flow
from .call_flow import build_call_flow_handler

# Campaign flows
from .campaign_flows import (
    build_new_campaign_handler,
    build_campaign_status_handler,
    build_start_campaign_handler,
    build_pause_campaign_handler,
    build_stop_campaign_handler,
    build_import_leads_handler,
    build_campaign_agent_assignment_handler,
    build_campaign_callback_config_handler,
    build_campaign_concurrency_handler,
    build_callback_queue_handler,
    build_my_campaigns_handler,
    build_campaign_reassignment_handler,
)

# Agent management flows
from .agent_mgmt_flows import (
    build_view_agent_handler,
    build_edit_agent_handler,
    build_reset_agent_handler,
    build_delete_agent_handler,
    build_export_calls_handler,
)

# Recording flows
from .recording_flows import (
    build_list_recordings_handler,
    build_filter_by_agent_handler,
    build_filter_by_date_handler,
    build_purge_recordings_handler,
)

# IVR flows
from .ivr_flows import (
    build_list_ivr_handler,
    build_create_ivr_handler,
    build_edit_ivr_handler,
    build_ivr_config_handler,
    build_ivr_bridge_config_handler,
)

# Simple IVR config flow
from .simple_ivr_config import build_simple_ivr_config_handler

# Call history flow
from .call_history_flow import build_call_history_handler

# TTS flows
from .tts_flows import (
    build_tts_builder_handler,
    build_tts_template_handler,
    build_tts_save_template_handler,
    build_tts_library_handler,
    build_tts_default_voice_handler,
)


def get_all_conversation_handlers() -> list[ConversationHandler]:
    """Aggregate and return all ConversationHandlers from flow modules.

    Each handler is built with ``allow_reentry=True`` and
    ``conversation_timeout=300`` (already set in each factory).

    Returns
    -------
    list[ConversationHandler]
        All conversation handlers ready for registration in PTB group 2.
    """
    handlers: list[ConversationHandler] = [
        # Self-service
        build_set_phone_handler(),
        build_set_cid_handler(),
        build_set_cidname_handler(),
        # Route
        build_set_route_handler(),
        build_route_config_handler(),
        # Quick setup
        build_quick_setup_handler(),
        # Admin setup
        build_admin_setup_handler(),
        # Call flow
        build_call_flow_handler(),
        # Campaign management
        build_new_campaign_handler(),
        build_campaign_status_handler(),
        build_start_campaign_handler(),
        build_pause_campaign_handler(),
        build_stop_campaign_handler(),
        build_import_leads_handler(),
        build_campaign_agent_assignment_handler(),
        build_campaign_callback_config_handler(),
        build_campaign_concurrency_handler(),
        build_callback_queue_handler(),
        build_my_campaigns_handler(),
        build_campaign_reassignment_handler(),
        # Agent management
        build_view_agent_handler(),
        build_edit_agent_handler(),
        build_reset_agent_handler(),
        build_delete_agent_handler(),
        build_export_calls_handler(),
        # Recordings
        build_list_recordings_handler(),
        build_filter_by_agent_handler(),
        build_filter_by_date_handler(),
        build_purge_recordings_handler(),
        # IVR
        build_list_ivr_handler(),
        build_create_ivr_handler(),
        build_edit_ivr_handler(),
        build_ivr_config_handler(),
        build_ivr_bridge_config_handler(),
        build_simple_ivr_config_handler(),  # Simple IVR config
        # Call history
        build_call_history_handler(),
        # TTS flows
        build_tts_builder_handler(),
        build_tts_template_handler(),
        build_tts_save_template_handler(),
        build_tts_library_handler(),
        build_tts_default_voice_handler(),
    ]

    return handlers
