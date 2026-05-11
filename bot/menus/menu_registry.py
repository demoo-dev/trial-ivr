"""Button definitions and menu registry for the button-driven UI.

This module defines the ``ButtonDef`` dataclass and the ``MENU_REGISTRY``
dictionary that maps menu identifiers to ordered lists of button
definitions.  Adding a new button to any menu is a single-line append
to the appropriate list — no handler or keyboard code needs to change.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class ButtonDef:
    """A single button in a menu registry.

    Attributes:
        label:                Display text shown on the inline keyboard button.
        callback_data:        Namespaced callback string dispatched by the
                              Menu Router (e.g. ``"menu:make_call"``).
        visibility:           Who can see this button — ``"all"``, ``"admin"``,
                              or ``"custom"`` (requires *visibility_predicate*).
        visibility_predicate: An optional callable used when *visibility* is
                              ``"custom"``.  Receives ``(user_id, context)``
                              and returns ``True`` if the button should be
                              shown.
        handler_id:           Target handler or sub-menu key that the router
                              dispatches to (e.g. ``"submenu:admin_panel"``).
        row_group:            Buttons sharing the same *row_group* value are
                              placed on the same keyboard row.  Default ``0``
                              means "auto-layout by the grid builder".
    """

    label: str
    callback_data: str
    visibility: str = "all"
    visibility_predicate: Optional[Callable] = None
    handler_id: str = ""
    row_group: int = 0


# ---------------------------------------------------------------------------
# Menu Registry
# ---------------------------------------------------------------------------

MENU_REGISTRY: dict[str, list[ButtonDef]] = {
    # ------------------------------------------------------------------
    # Main Menu — 9 agent buttons + 1 admin-only
    # ------------------------------------------------------------------
    "main_menu": [
        ButtonDef(
            label="📞 Make a Call",
            callback_data="menu:make_call",
            handler_id="call_mode",
        ),
        ButtonDef(
            label="📱 Set Phone",
            callback_data="menu:set_phone",
            handler_id="flow:set_phone",
        ),
        ButtonDef(
            label="📞 Set Caller ID",
            callback_data="menu:set_cid",
            handler_id="flow:set_cid",
        ),
        ButtonDef(
            label="📝 Set CID Name",
            callback_data="menu:set_cidname",
            handler_id="flow:set_cidname",
        ),
        ButtonDef(
            label="🌐 Set Route",
            callback_data="menu:set_route",
            handler_id="flow:set_route",
        ),
        ButtonDef(
            label="📋 My Calls",
            callback_data="menu:my_calls",
            handler_id="action:my_calls",
        ),
        ButtonDef(
            label="📊 Status",
            callback_data="menu:status",
            handler_id="action:status",
        ),
        ButtonDef(
            label="⚡ Quick Setup",
            callback_data="menu:quick_setup",
            handler_id="flow:quick_setup",
        ),
        ButtonDef(
            label="📖 Tutorial",
            callback_data="menu:tutorial",
            handler_id="tutorial:topics",
        ),
        ButtonDef(
            label="🔧 Admin Panel",
            callback_data="menu:admin_panel",
            visibility="admin",
            handler_id="submenu:admin_panel",
        ),
    ],

    # ------------------------------------------------------------------
    # Admin Panel — 8 admin-only buttons
    # ------------------------------------------------------------------
    "admin_panel": [
        ButtonDef(
            label="👥 Agent Management",
            callback_data="admin:agent_mgmt",
            visibility="admin",
            handler_id="submenu:agent_mgmt",
        ),
        ButtonDef(
            label="📞 Live Calls",
            callback_data="admin:live_calls",
            visibility="admin",
            handler_id="action:live_calls",
        ),
        ButtonDef(
            label="📋 Call History",
            callback_data="admin:call_history",
            visibility="admin",
            handler_id="flow:call_history",
        ),
        ButtonDef(
            label="🎙️ Recordings",
            callback_data="admin:recordings",
            visibility="admin",
            handler_id="submenu:recordings",
        ),
        ButtonDef(
            label="🔀 Route Config",
            callback_data="admin:route_config",
            visibility="admin",
            handler_id="flow:route_config",
        ),
        ButtonDef(
            label="📊 Campaign Management",
            callback_data="admin:campaigns",
            visibility="admin",
            handler_id="submenu:campaigns",
        ),
        ButtonDef(
            label="🔧 IVR Config",
            callback_data="admin:ivr_config",
            visibility="admin",
            handler_id="submenu:ivr_config",
        ),
        ButtonDef(
            label="💊 Trunk Health",
            callback_data="admin:trunk_health",
            visibility="admin",
            handler_id="action:trunk_health",
        ),
        ButtonDef(
            label="🎙️ TTS Script Builder",
            callback_data="admin:tts_menu",
            visibility="admin",
            handler_id="submenu:tts_menu",
        ),
    ],

    # ------------------------------------------------------------------
    # Agent Management sub-menu — 5 admin-only buttons
    # ------------------------------------------------------------------
    "agent_mgmt": [
        ButtonDef(
            label="👤 View Agent Profile",
            callback_data="agent_mgmt:view",
            visibility="admin",
            handler_id="flow:view_agent",
        ),
        ButtonDef(
            label="✏️ Edit Agent",
            callback_data="agent_mgmt:edit",
            visibility="admin",
            handler_id="flow:edit_agent",
        ),
        ButtonDef(
            label="🔄 Reset Agent",
            callback_data="agent_mgmt:reset",
            visibility="admin",
            handler_id="flow:reset_agent",
        ),
        ButtonDef(
            label="🗑️ Delete Agent",
            callback_data="agent_mgmt:delete",
            visibility="admin",
            handler_id="flow:delete_agent",
        ),
        ButtonDef(
            label="📤 Export Calls",
            callback_data="agent_mgmt:export",
            visibility="admin",
            handler_id="flow:export_calls",
        ),
    ],

    # ------------------------------------------------------------------
    # Campaign Management sub-menu — 6 admin-only buttons
    # ------------------------------------------------------------------
    "campaigns": [
        ButtonDef(
            label="📋 New Campaign",
            callback_data="campaign:new",
            visibility="admin",
            handler_id="flow:new_campaign",
        ),
        ButtonDef(
            label="📊 Campaign Status",
            callback_data="campaign:status",
            visibility="admin",
            handler_id="flow:campaign_status",
        ),
        ButtonDef(
            label="▶️ Start Campaign",
            callback_data="campaign:start",
            visibility="admin",
            handler_id="flow:start_campaign",
        ),
        ButtonDef(
            label="⏸️ Pause Campaign",
            callback_data="campaign:pause",
            visibility="admin",
            handler_id="flow:pause_campaign",
        ),
        ButtonDef(
            label="⏹️ Stop Campaign",
            callback_data="campaign:stop",
            visibility="admin",
            handler_id="flow:stop_campaign",
        ),
        ButtonDef(
            label="📎 Import Leads",
            callback_data="campaign:import",
            visibility="admin",
            handler_id="flow:import_leads",
        ),
        ButtonDef(
            label="🎛️ Configure IVR/DTMF",
            callback_data="campaign:ivr_config",
            visibility="admin",
            handler_id="flow:simple_ivr_config",
        ),
    ],

    # ------------------------------------------------------------------
    # Recordings sub-menu — 4 admin-only buttons
    # ------------------------------------------------------------------
    "recordings": [
        ButtonDef(
            label="📋 List Recordings",
            callback_data="recording:list",
            visibility="admin",
            handler_id="flow:list_recordings",
        ),
        ButtonDef(
            label="🔍 Filter by Agent",
            callback_data="recording:by_agent",
            visibility="admin",
            handler_id="flow:filter_by_agent",
        ),
        ButtonDef(
            label="🔍 Filter by Date",
            callback_data="recording:by_date",
            visibility="admin",
            handler_id="flow:filter_by_date",
        ),
        ButtonDef(
            label="🗑️ Purge Old Recordings",
            callback_data="recording:purge",
            visibility="admin",
            handler_id="flow:purge_recordings",
        ),
    ],

    # ------------------------------------------------------------------
    # IVR Config sub-menu — 3 admin-only buttons
    # ------------------------------------------------------------------
    "ivr_config": [
        ButtonDef(
            label="📋 List IVR Menus",
            callback_data="ivr:list",
            visibility="admin",
            handler_id="flow:list_ivr",
        ),
        ButtonDef(
            label="➕ Create IVR Menu",
            callback_data="ivr:create",
            visibility="admin",
            handler_id="flow:create_ivr",
        ),
        ButtonDef(
            label="✏️ Edit IVR Menu",
            callback_data="ivr:edit",
            visibility="admin",
            handler_id="flow:edit_ivr",
        ),
    ],

    # ------------------------------------------------------------------
    # Call Mode selector — 2 buttons (+ back added by keyboard builder)
    # ------------------------------------------------------------------
    "call_mode": [
        ButtonDef(
            label="📞 Direct Call",
            callback_data="call:direct",
            handler_id="flow:direct_call",
        ),
        ButtonDef(
            label="📊 Campaign Mode",
            callback_data="call:campaign",
            handler_id="submenu:campaigns",
        ),
    ],

    # ------------------------------------------------------------------
    # TTS Script Builder sub-menu — 6 admin-only buttons
    # ------------------------------------------------------------------
    "tts_menu": [
        ButtonDef(
            label="🎙️ Generate Audio",
            callback_data="tts:builder",
            visibility="admin",
            handler_id="flow:tts_builder",
        ),
        ButtonDef(
            label="📋 Use Template",
            callback_data="tts:templates",
            visibility="admin",
            handler_id="flow:tts_template",
        ),
        ButtonDef(
            label="💾 Save Template",
            callback_data="tts:save_template",
            visibility="admin",
            handler_id="flow:tts_save_template",
        ),
        ButtonDef(
            label="📚 Audio Library",
            callback_data="tts:library",
            visibility="admin",
            handler_id="flow:tts_library",
        ),
        ButtonDef(
            label="🔊 Browse Sounds",
            callback_data="admin:browse_sounds",
            visibility="admin",
            handler_id="action:browse_sounds",
        ),
        ButtonDef(
            label="🗣️ Default Voice",
            callback_data="tts:default_voice",
            visibility="admin",
            handler_id="flow:tts_default_voice",
        ),
    ],
}
