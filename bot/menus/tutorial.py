"""Tutorial system for the button-driven UI.

Provides interactive step-by-step walkthroughs that explain each feature
of the Trial Call Center Bot with descriptions, button paths, examples,
and tips.  Tutorial content is defined as Python dataclasses — no database
storage required.

Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.7, 6.8, 6.9, 20.3
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------

@dataclass
class TutorialStep:
    """A single step within a tutorial topic."""

    title: str
    description: str
    button_path: str
    example: str
    tips: list[str] = field(default_factory=list)


@dataclass
class TutorialTopic:
    """A tutorial topic containing multiple steps."""

    title: str
    visibility: str  # "all" or "admin"
    steps: list[TutorialStep] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Tutorial Topics Data
# ---------------------------------------------------------------------------

TUTORIAL_TOPICS: dict[str, TutorialTopic] = {
    # ==================================================================
    # Agent topics (visibility="all")
    # ==================================================================

    "phone_setup": TutorialTopic(
        title="📱 Setting Up Your Phone",
        visibility="all",
        steps=[
            TutorialStep(
                title="Why you need a phone number",
                description=(
                    "Your phone number tells the system which SIP endpoint "
                    "to use when placing outbound calls. Without it, the bot "
                    "cannot connect you to anyone."
                ),
                button_path="Main Menu > Set Phone",
                example=(
                    "Press 📱 Set Phone, then enter your number in E.164 "
                    "format: +15551234567"
                ),
                tips=[
                    "Use E.164 format with country code (e.g. +1 for US)",
                    "Do not include spaces or dashes",
                    "This is your SIP endpoint, not your personal cell",
                ],
            ),
            TutorialStep(
                title="E.164 format explained",
                description=(
                    "E.164 is the international phone number format. It "
                    "starts with a + sign, followed by the country code and "
                    "the subscriber number. The bot validates your input to "
                    "make sure it matches this format."
                ),
                button_path="Main Menu > Set Phone",
                example=(
                    "Valid: +15551234567, +442071234567\n"
                    "Invalid: 5551234567, 555-123-4567, (555) 123-4567"
                ),
                tips=[
                    "US numbers start with +1",
                    "UK numbers start with +44",
                    "If validation fails, double-check the country code",
                ],
            ),
            TutorialStep(
                title="Changing your phone number later",
                description=(
                    "You can update your phone number at any time by "
                    "pressing 📱 Set Phone again from the Main Menu. The "
                    "new number replaces the old one immediately."
                ),
                button_path="Main Menu > Set Phone",
                example=(
                    "Navigate to Main Menu, press 📱 Set Phone, enter your "
                    "new number, and confirm."
                ),
                tips=[
                    "Your old number is overwritten, not stored",
                    "Active calls are not affected by the change",
                    "You can also use Quick Setup to set all fields at once",
                ],
            ),
        ],
    ),

    "caller_id_setup": TutorialTopic(
        title="📞 Setting Caller ID & CID Name",
        visibility="all",
        steps=[
            TutorialStep(
                title="What is Caller ID?",
                description=(
                    "Caller ID is the phone number that appears on the "
                    "recipient's phone when you call them. Setting a "
                    "recognizable caller ID increases answer rates."
                ),
                button_path="Main Menu > Set Caller ID",
                example=(
                    "Press 📞 Set Caller ID, then enter the number you "
                    "want displayed: +15559876543"
                ),
                tips=[
                    "Use a number your recipients will recognize",
                    "Must be in E.164 format",
                    "Some carriers may override your caller ID",
                ],
            ),
            TutorialStep(
                title="What is CID Name?",
                description=(
                    "CID Name (Caller ID Name) is the display name shown "
                    "alongside your caller ID number. Not all carriers "
                    "support it, but when they do, it helps recipients "
                    "identify your organization."
                ),
                button_path="Main Menu > Set CID Name",
                example=(
                    "Press 📝 Set CID Name, then enter a short name like "
                    "'Acme Sales' or 'Support Team'"
                ),
                tips=[
                    "Keep it short — most displays show 15 characters max",
                    "Use your company or team name",
                    "Avoid special characters that may not display correctly",
                ],
            ),
            TutorialStep(
                title="Updating Caller ID and CID Name",
                description=(
                    "Both your Caller ID number and CID Name can be "
                    "changed at any time from the Main Menu. Changes take "
                    "effect on the next call you place."
                ),
                button_path="Main Menu > Set Caller ID / Set CID Name",
                example=(
                    "To update both: press 📞 Set Caller ID and enter the "
                    "new number, then press 📝 Set CID Name and enter the "
                    "new display name."
                ),
                tips=[
                    "Quick Setup lets you set both in one flow",
                    "Changes do not affect calls already in progress",
                    "Check your Status to verify current settings",
                ],
            ),
        ],
    ),

    "route_setup": TutorialTopic(
        title="🌐 Choosing a Route",
        visibility="all",
        steps=[
            TutorialStep(
                title="What are routes?",
                description=(
                    "A route determines which trunk (phone line) your "
                    "outbound calls use. The system supports three routes: "
                    "M (Main), R (Red), and B (Black). Each route connects "
                    "to a different SIP trunk with its own capacity and "
                    "characteristics."
                ),
                button_path="Main Menu > Set Route",
                example=(
                    "Press 🌐 Set Route, then select one of the route "
                    "buttons: M, R, or B."
                ),
                tips=[
                    "Ask your admin which route to use if unsure",
                    "Different routes may have different call quality",
                    "The system has automatic failover if a trunk goes down",
                ],
            ),
            TutorialStep(
                title="Selecting your route",
                description=(
                    "When you press Set Route, you will see three buttons "
                    "representing the available routes. Simply tap the one "
                    "you want. Your selection is saved immediately and used "
                    "for all future calls until you change it."
                ),
                button_path="Main Menu > Set Route",
                example=(
                    "Tap 'M' to use the Main trunk, 'R' for the Red trunk, "
                    "or 'B' for the Black trunk."
                ),
                tips=[
                    "Your current route is shown in your Status",
                    "You can change routes between calls",
                    "Route selection does not interrupt active calls",
                ],
            ),
            TutorialStep(
                title="Route failover",
                description=(
                    "If your selected trunk is unavailable, the system "
                    "automatically tries backup trunks in a configured "
                    "failover order. You do not need to do anything — the "
                    "failover happens transparently during call setup."
                ),
                button_path="Main Menu > Set Route",
                example=(
                    "If you selected route M and the Main trunk is down, "
                    "the system tries Red, then Black automatically."
                ),
                tips=[
                    "Failover order is configured by your admin",
                    "You will still be connected even if your primary is down",
                    "Check Trunk Health in the Admin Panel for current status",
                ],
            ),
        ],
    ),

    "making_calls": TutorialTopic(
        title="📞 Making Calls",
        visibility="all",
        steps=[
            TutorialStep(
                title="Two ways to make calls",
                description=(
                    "The bot supports two calling modes: Direct Call and "
                    "Campaign Mode. Direct Call lets you dial a single "
                    "number manually. Campaign Mode auto-dials a list of "
                    "leads and connects answered calls to you. Choose the "
                    "mode that fits your workflow."
                ),
                button_path="Main Menu > Make a Call",
                example=(
                    "Press 📞 Make a Call to see the mode selector with "
                    "Direct Call and Campaign Mode buttons."
                ),
                tips=[
                    "Direct Call is for one-off calls to specific numbers",
                    "Campaign Mode is for high-volume outbound dialing",
                    "Campaign Mode is available to admins only",
                ],
            ),
            TutorialStep(
                title="Direct Call step by step",
                description=(
                    "Direct Call prompts you for a phone number, then "
                    "initiates the call through your configured route. "
                    "Once connected, the Live Control Panel appears so you "
                    "can mute, hold, transfer, or hang up."
                ),
                button_path="Main Menu > Make a Call > Direct Call",
                example=(
                    "Press 📞 Direct Call, enter +15551234567, and the "
                    "system dials the number. When answered, you see the "
                    "Live Control Panel with Mute, Hold, Transfer, and "
                    "Hang Up buttons."
                ),
                tips=[
                    "The number must be in E.164 format",
                    "If the trunk is down, failover kicks in automatically",
                    "You can cancel before the call connects",
                ],
            ),
            TutorialStep(
                title="Campaign Mode overview",
                description=(
                    "Campaign Mode uses the Press-1 dialer to auto-dial "
                    "leads from a campaign list. When a lead answers and "
                    "presses 1, they are bridged to you. This mode is "
                    "managed by the admin who creates campaigns, imports "
                    "leads, and controls start/pause/stop."
                ),
                button_path="Main Menu > Make a Call > Campaign Mode",
                example=(
                    "The admin starts a campaign. Leads are dialed "
                    "automatically. When a lead presses 1, you hear a "
                    "beep and the Live Control Panel appears."
                ),
                tips=[
                    "Only admins can create and manage campaigns",
                    "Agents receive calls when leads press 1",
                    "The admin can pause or stop the campaign at any time",
                ],
            ),
            TutorialStep(
                title="The Live Control Panel",
                description=(
                    "During any active call, the Live Control Panel gives "
                    "you real-time controls. You can mute your microphone, "
                    "put the caller on hold with music, transfer the call "
                    "to another number, or hang up. Voice Effect and "
                    "Translate buttons are coming soon."
                ),
                button_path="Active Call > Live Control Panel",
                example=(
                    "During a call, press Hold to put the caller on hold "
                    "with music. Press Resume to take them off hold. Press "
                    "Hang Up to end the call."
                ),
                tips=[
                    "Mute only silences your microphone, not the caller",
                    "Hold plays music to the caller while you are away",
                    "Transfer prompts for a destination number",
                ],
            ),
        ],
    ),

    "live_control_panel": TutorialTopic(
        title="🎛️ Live Control Panel",
        visibility="all",
        steps=[
            TutorialStep(
                title="Overview of call controls",
                description=(
                    "The Live Control Panel appears automatically when a "
                    "call connects. It provides inline buttons for all "
                    "real-time call actions: Mute, Hold, Transfer, and "
                    "Hang Up."
                ),
                button_path="Active Call > Live Control Panel",
                example=(
                    "When your call connects, you see buttons: "
                    "🔇 Mute, ⏸️ Hold, 📲 Transfer, 📞 Hang Up, "
                    "🎭 Voice Effect, 🌐 Translate"
                ),
                tips=[
                    "The panel updates in real time as you press buttons",
                    "Voice Effect and Translate show 'Coming Soon'",
                    "The panel disappears when the call ends",
                ],
            ),
            TutorialStep(
                title="Mute and Hold",
                description=(
                    "Mute silences your microphone so the other party "
                    "cannot hear you, but you can still hear them. Hold "
                    "puts the caller into a music-on-hold state. You can "
                    "choose which hold music to play."
                ),
                button_path="Active Call > Mute / Hold",
                example=(
                    "Press 🔇 Mute to silence yourself. The button changes "
                    "to 🔊 Unmute. Press ⏸️ Hold to put the caller on hold "
                    "and select hold music."
                ),
                tips=[
                    "Mute is a toggle — press again to unmute",
                    "Hold plays music to the caller automatically",
                    "You can select different hold music tracks",
                ],
            ),
            TutorialStep(
                title="Transfer and Hang Up",
                description=(
                    "Transfer lets you send the active call to another "
                    "phone number. Hang Up ends the call immediately for "
                    "both parties."
                ),
                button_path="Active Call > Transfer / Hang Up",
                example=(
                    "Press 📲 Transfer, enter the destination number "
                    "(+15559999999), and the call is redirected. Press "
                    "📞 Hang Up to end the call."
                ),
                tips=[
                    "Transfer requires a valid phone number",
                    "The caller hears ringing during transfer",
                    "Hang Up cannot be undone — the call ends immediately",
                ],
            ),
        ],
    ),

    "hold_music": TutorialTopic(
        title="🎵 Hold Music",
        visibility="all",
        steps=[
            TutorialStep(
                title="What is hold music?",
                description=(
                    "Hold music plays to the caller when you put them on "
                    "hold. It reassures the caller that they are still "
                    "connected and waiting. The system offers multiple "
                    "music tracks to choose from."
                ),
                button_path="Active Call > Hold > Select Music",
                example=(
                    "During a call, press ⏸️ Hold. A menu appears with "
                    "available music tracks. Select one and the caller "
                    "hears it immediately."
                ),
                tips=[
                    "The caller hears music, not silence",
                    "You can change tracks while the caller is on hold",
                    "Your last selection is remembered for future calls",
                ],
            ),
            TutorialStep(
                title="Selecting hold music",
                description=(
                    "When you press Hold, the bot shows inline buttons "
                    "for each available music track. Tap one to start "
                    "playing it. The system remembers your preference for "
                    "next time."
                ),
                button_path="Active Call > Hold > Music Selection",
                example=(
                    "Press Hold, then choose from tracks like 'Classical', "
                    "'Jazz', or 'Ambient'. The selected track plays to the "
                    "caller right away."
                ),
                tips=[
                    "Your default preference is saved in your profile",
                    "Admins can configure available music tracks",
                    "Press Resume to take the caller off hold",
                ],
            ),
            TutorialStep(
                title="Resuming from hold",
                description=(
                    "To take the caller off hold, press the Resume button. "
                    "The music stops and you are reconnected to the caller "
                    "in real time."
                ),
                button_path="Active Call > Resume",
                example=(
                    "While the caller is on hold, press ▶️ Resume. The "
                    "music stops and you can speak to the caller again."
                ),
                tips=[
                    "Resume reconnects you instantly",
                    "The caller hears music until you press Resume",
                    "You can hold and resume multiple times in one call",
                ],
            ),
        ],
    ),

    "status_calls": TutorialTopic(
        title="📊 Status & My Calls",
        visibility="all",
        steps=[
            TutorialStep(
                title="Checking your status",
                description=(
                    "The Status button shows your current configuration: "
                    "phone number, caller ID, CID name, route, and "
                    "authorization status. Use it to verify your settings "
                    "before making calls."
                ),
                button_path="Main Menu > Status",
                example=(
                    "Press 📊 Status to see:\n"
                    "Phone: +15551234567\n"
                    "Caller ID: +15559876543\n"
                    "CID Name: Acme Sales\n"
                    "Route: M\n"
                    "Authorized: Yes"
                ),
                tips=[
                    "Check Status after Quick Setup to confirm everything",
                    "If a field shows 'Not set', configure it first",
                    "Authorization is managed by your admin",
                ],
            ),
            TutorialStep(
                title="Viewing your call history",
                description=(
                    "My Calls shows your recent call detail records "
                    "including date, duration, destination, and status. "
                    "Use it to review your calling activity."
                ),
                button_path="Main Menu > My Calls",
                example=(
                    "Press 📋 My Calls to see a list like:\n"
                    "2024-01-15 14:30 — +15551234567 — 3m 42s — Answered\n"
                    "2024-01-15 14:25 — +15559876543 — 0s — No Answer"
                ),
                tips=[
                    "Records are sorted by most recent first",
                    "Duration shows talk time only",
                    "Admins can export your calls as CSV",
                ],
            ),
            TutorialStep(
                title="Understanding call statuses",
                description=(
                    "Each call record has a status: Answered (the call "
                    "connected), No Answer (the recipient did not pick up), "
                    "Busy (the line was busy), or Failed (a technical "
                    "error occurred). These help you track your success "
                    "rate."
                ),
                button_path="Main Menu > My Calls",
                example=(
                    "A typical day might show:\n"
                    "15 Answered, 8 No Answer, 2 Busy, 1 Failed\n"
                    "This gives you a 58% answer rate."
                ),
                tips=[
                    "Failed calls may indicate trunk issues",
                    "High No Answer rates may mean bad timing",
                    "Ask your admin about trunk health if calls keep failing",
                ],
            ),
        ],
    ),

    # ==================================================================
    # Admin topics (visibility="admin")
    # ==================================================================

    "campaign_mgmt": TutorialTopic(
        title="📊 Campaign Management",
        visibility="admin",
        steps=[
            TutorialStep(
                title="What are campaigns?",
                description=(
                    "A campaign is an automated outbound dialing session. "
                    "You create a campaign with a name, trunk, caller ID, "
                    "and audio prompt. The Press-1 dialer calls leads from "
                    "your list and bridges answered calls to available agents."
                ),
                button_path="Admin Panel > Campaign Management",
                example=(
                    "Press 📊 Campaign Management to see options: "
                    "New Campaign, Campaign Status, Start, Pause, Stop, "
                    "and Import Leads."
                ),
                tips=[
                    "Plan your campaign before creating it",
                    "Have your lead list CSV ready before starting",
                    "Only admins can manage campaigns",
                ],
            ),
            TutorialStep(
                title="Creating a new campaign",
                description=(
                    "To create a campaign, you provide a name, select a "
                    "trunk, set the caller ID, and upload an audio prompt "
                    "file. The audio prompt is what leads hear before "
                    "pressing 1 to connect."
                ),
                button_path="Admin Panel > Campaign Management > New Campaign",
                example=(
                    "Press 📋 New Campaign, enter 'January Outreach', "
                    "select trunk 'Main', set caller ID +15551234567, "
                    "and upload your audio file."
                ),
                tips=[
                    "Campaign names should be descriptive and unique",
                    "The audio prompt should be clear and concise",
                    "You can create multiple campaigns for different lists",
                ],
            ),
            TutorialStep(
                title="Starting, pausing, and stopping campaigns",
                description=(
                    "Use Start to begin dialing, Pause to temporarily "
                    "halt dialing (leads already connected stay connected), "
                    "and Stop to end the campaign entirely. Campaign Status "
                    "shows lead counts by disposition."
                ),
                button_path="Admin Panel > Campaign Management > Start/Pause/Stop",
                example=(
                    "Press ▶️ Start Campaign, select your campaign, and "
                    "dialing begins. Press ⏸️ Pause to take a break. "
                    "Press ⏹️ Stop when finished."
                ),
                tips=[
                    "Paused campaigns can be resumed with Start",
                    "Stopped campaigns cannot be restarted",
                    "Check Campaign Status regularly for progress",
                ],
            ),
        ],
    ),

    "importing_leads": TutorialTopic(
        title="📎 Importing Leads",
        visibility="admin",
        steps=[
            TutorialStep(
                title="Preparing your lead list",
                description=(
                    "Leads are imported as a CSV file with phone numbers. "
                    "Each number must be in E.164 format. The system "
                    "validates every number and detects duplicates "
                    "automatically."
                ),
                button_path="Admin Panel > Campaign Management > Import Leads",
                example=(
                    "Create a CSV file with one column of phone numbers:\n"
                    "+15551234567\n"
                    "+15559876543\n"
                    "+442071234567"
                ),
                tips=[
                    "Use E.164 format for all numbers",
                    "Remove duplicates before uploading to save time",
                    "The system will flag invalid numbers",
                ],
            ),
            TutorialStep(
                title="Uploading the CSV",
                description=(
                    "Select Import Leads, choose the target campaign, "
                    "then upload your CSV file. The bot processes it, "
                    "validates numbers, removes duplicates, and reports "
                    "how many leads were imported."
                ),
                button_path="Admin Panel > Campaign Management > Import Leads",
                example=(
                    "Press 📎 Import Leads, select 'January Outreach', "
                    "upload leads.csv. The bot responds: '150 leads "
                    "imported, 3 duplicates skipped, 2 invalid numbers.'"
                ),
                tips=[
                    "Large files may take a moment to process",
                    "You can import additional leads to the same campaign",
                    "Invalid numbers are listed so you can fix them",
                ],
            ),
            TutorialStep(
                title="Managing imported leads",
                description=(
                    "After importing, leads are queued for dialing when "
                    "the campaign starts. Each lead tracks its disposition: "
                    "pending, dialed, answered, no answer, busy, or failed. "
                    "Check Campaign Status to see the breakdown."
                ),
                button_path="Admin Panel > Campaign Management > Campaign Status",
                example=(
                    "After running a campaign:\n"
                    "150 total leads — 80 answered, 45 no answer, "
                    "15 busy, 5 failed, 5 pending"
                ),
                tips=[
                    "Pending leads have not been dialed yet",
                    "You can re-import leads that failed for retry",
                    "Export CDRs for detailed call-by-call analysis",
                ],
            ),
        ],
    ),

    "ivr_config": TutorialTopic(
        title="🔧 IVR Configuration",
        visibility="admin",
        steps=[
            TutorialStep(
                title="What is IVR?",
                description=(
                    "IVR (Interactive Voice Response) is an automated "
                    "phone menu that plays audio prompts and responds to "
                    "keypad input (DTMF tones). Callers press digits to "
                    "navigate options like 'Press 1 for Sales, Press 2 "
                    "for Support'."
                ),
                button_path="Admin Panel > IVR Config",
                example=(
                    "Press 🔧 IVR Config to see: List IVR Menus, "
                    "Create IVR Menu, and Edit IVR Menu."
                ),
                tips=[
                    "Keep IVR menus simple — fewer options is better",
                    "Test your audio prompts before going live",
                    "Set reasonable timeouts for caller input",
                ],
            ),
            TutorialStep(
                title="Creating an IVR menu",
                description=(
                    "To create an IVR menu, provide a name, upload an "
                    "audio prompt, define DTMF digit mappings (which key "
                    "does what), set a timeout, and configure max retries. "
                    "Actions include Transfer to Agent, Sub-Menu, Replay, "
                    "and Hang Up."
                ),
                button_path="Admin Panel > IVR Config > Create IVR Menu",
                example=(
                    "Create 'Main Menu IVR':\n"
                    "Digit 1 → Transfer to Agent\n"
                    "Digit 2 → Sub-Menu (Support)\n"
                    "Digit 9 → Replay prompt\n"
                    "Timeout: 10 seconds, Max retries: 3"
                ),
                tips=[
                    "Always include a replay option",
                    "Set max retries to avoid infinite loops",
                    "Use clear, professional audio recordings",
                ],
            ),
            TutorialStep(
                title="Editing and listing IVR menus",
                description=(
                    "Use List IVR Menus to see all configured menus with "
                    "their details. Use Edit IVR Menu to modify an "
                    "existing menu's prompts, digit mappings, or settings."
                ),
                button_path="Admin Panel > IVR Config > List / Edit",
                example=(
                    "Press 📋 List IVR Menus to see all menus. Press "
                    "✏️ Edit IVR Menu, select the menu to modify, and "
                    "update the settings."
                ),
                tips=[
                    "Review menus periodically to keep them current",
                    "Test changes before deploying to production",
                    "Back up your configuration before major edits",
                ],
            ),
        ],
    ),

    "trunk_failover": TutorialTopic(
        title="🔀 Trunk Failover & Health",
        visibility="admin",
        steps=[
            TutorialStep(
                title="What are trunks?",
                description=(
                    "A trunk is a SIP connection to a telephony provider "
                    "that carries your outbound and inbound calls. The "
                    "system supports multiple trunks: Main, Red, Black, "
                    "and Gold. Each trunk has its own capacity, cost, and "
                    "reliability characteristics."
                ),
                button_path="Admin Panel > Route Config / Trunk Health",
                example=(
                    "Your system might have:\n"
                    "Main — primary provider, high capacity\n"
                    "Red — backup provider, moderate capacity\n"
                    "Black — emergency backup, limited capacity"
                ),
                tips=[
                    "Diversify providers to reduce single points of failure",
                    "Monitor trunk health regularly",
                    "Each trunk has independent call quality metrics",
                ],
            ),
            TutorialStep(
                title="How failover chains work",
                description=(
                    "A failover chain defines the order in which trunks "
                    "are tried when placing a call. If the primary trunk "
                    "is unavailable, the system automatically tries the "
                    "next trunk in the chain. This happens transparently "
                    "— the agent does not need to do anything."
                ),
                button_path="Admin Panel > Route Config",
                example=(
                    "Failover chain: Main → Red → Black\n"
                    "If Main is down, the system tries Red. If Red is "
                    "also down, it tries Black. The call connects on the "
                    "first available trunk."
                ),
                tips=[
                    "Order trunks by preference and reliability",
                    "The chain is tried in order for every call",
                    "Agents are unaware of which trunk was used",
                ],
            ),
            TutorialStep(
                title="Configuring failover routes",
                description=(
                    "Use Route Config to set the primary trunk and the "
                    "ordered backup list. Select the primary trunk first, "
                    "then add backups in priority order. The configuration "
                    "is saved and used for all future calls."
                ),
                button_path="Admin Panel > Route Config",
                example=(
                    "Press 🔀 Route Config, select 'Main' as primary, "
                    "then add 'Red' and 'Black' as backups in that order."
                ),
                tips=[
                    "Review failover config after adding new trunks",
                    "Test failover by temporarily disabling a trunk",
                    "Keep at least two trunks in the chain",
                ],
            ),
            TutorialStep(
                title="Monitoring trunk health",
                description=(
                    "Trunk Health shows the current status of each trunk: "
                    "available or unavailable, with the timestamp of the "
                    "last health check. The system runs periodic checks "
                    "and sends you a notification when a trunk goes up or "
                    "down."
                ),
                button_path="Admin Panel > Trunk Health",
                example=(
                    "Press 💊 Trunk Health to see:\n"
                    "Main: ✅ Available (checked 2 min ago)\n"
                    "Red: ✅ Available (checked 2 min ago)\n"
                    "Black: ❌ Unavailable (checked 1 min ago)"
                ),
                tips=[
                    "You receive automatic alerts when status changes",
                    "Unavailable trunks are skipped in the failover chain",
                    "Contact your provider if a trunk stays down",
                ],
            ),
        ],
    ),

    "agent_mgmt": TutorialTopic(
        title="👥 Agent Management",
        visibility="admin",
        steps=[
            TutorialStep(
                title="Managing your agents",
                description=(
                    "Agent Management lets you view, edit, reset, and "
                    "delete agent profiles. You can also export an agent's "
                    "call records as a CSV file for reporting."
                ),
                button_path="Admin Panel > Agent Management",
                example=(
                    "Press 👥 Agent Management to see: View Agent Profile, "
                    "Edit Agent, Reset Agent, Delete Agent, Export Calls."
                ),
                tips=[
                    "Use View Agent Profile to check an agent's setup",
                    "Edit Agent lets you change any field",
                    "Be careful with Delete — it removes all data",
                ],
            ),
            TutorialStep(
                title="Viewing and editing agents",
                description=(
                    "View Agent Profile shows the full profile: phone, "
                    "caller ID, route, authorization, total calls, total "
                    "duration, last active, and recording count. Edit "
                    "Agent lets you change any of these fields."
                ),
                button_path="Admin Panel > Agent Management > View / Edit",
                example=(
                    "Press 👤 View Agent Profile, enter the agent's "
                    "Telegram ID. You see their full profile. Press "
                    "✏️ Edit Agent to change their phone or route."
                ),
                tips=[
                    "You need the agent's Telegram ID to look them up",
                    "Editable fields: Phone, Caller ID, CID Name, Route, Authorization",
                    "Changes take effect immediately",
                ],
            ),
            TutorialStep(
                title="Reset and delete agents",
                description=(
                    "Reset Agent clears an agent's configuration back to "
                    "defaults. Delete Agent permanently removes the agent "
                    "and all their data including call records and "
                    "recordings. Both actions require confirmation."
                ),
                button_path="Admin Panel > Agent Management > Reset / Delete",
                example=(
                    "Press 🗑️ Delete Agent, enter the Telegram ID, "
                    "confirm with ✅ Confirm Delete. The agent and all "
                    "their data are permanently removed."
                ),
                tips=[
                    "Reset is reversible — the agent can reconfigure",
                    "Delete is permanent and cannot be undone",
                    "Always confirm before deleting",
                ],
            ),
        ],
    ),

    "recording_mgmt": TutorialTopic(
        title="🎙️ Recording Management",
        visibility="admin",
        steps=[
            TutorialStep(
                title="Managing call recordings",
                description=(
                    "Recording Management lets you browse, filter, "
                    "download, and purge call recordings. All recording "
                    "access is restricted to admins for privacy."
                ),
                button_path="Admin Panel > Recordings",
                example=(
                    "Press 🎙️ Recordings to see: List Recordings, "
                    "Filter by Agent, Filter by Date, Purge Old Recordings."
                ),
                tips=[
                    "Only admins can access recordings",
                    "Recordings are encrypted at rest",
                    "Regular purging saves disk space",
                ],
            ),
            TutorialStep(
                title="Browsing and filtering recordings",
                description=(
                    "List Recordings shows recent recordings with download "
                    "and delete buttons. Filter by Agent narrows results "
                    "to a specific agent. Filter by Date shows recordings "
                    "within a time range."
                ),
                button_path="Admin Panel > Recordings > List / Filter",
                example=(
                    "Press 🔍 Filter by Agent, enter the agent's Telegram "
                    "ID. You see only that agent's recordings with "
                    "download and delete buttons."
                ),
                tips=[
                    "Use filters to find specific recordings quickly",
                    "Download recordings for offline review",
                    "Delete individual recordings you no longer need",
                ],
            ),
            TutorialStep(
                title="Purging old recordings",
                description=(
                    "Purge Old Recordings deletes all recordings older "
                    "than a specified number of days. This helps manage "
                    "disk space. A confirmation step prevents accidental "
                    "deletion."
                ),
                button_path="Admin Panel > Recordings > Purge Old Recordings",
                example=(
                    "Press 🗑️ Purge Old Recordings, enter 30 (days). "
                    "Confirm with ✅ Confirm Purge. All recordings older "
                    "than 30 days are deleted."
                ),
                tips=[
                    "Set a regular purge schedule to manage storage",
                    "Export important recordings before purging",
                    "Purge cannot be undone — deleted files are gone",
                ],
            ),
        ],
    ),

    "exporting_cdrs": TutorialTopic(
        title="📤 Exporting CDRs",
        visibility="admin",
        steps=[
            TutorialStep(
                title="What are CDRs?",
                description=(
                    "CDR stands for Call Detail Record. Each CDR contains "
                    "information about a single call: date, time, duration, "
                    "caller, destination, status, and trunk used. Exporting "
                    "CDRs gives you a CSV file for analysis and reporting."
                ),
                button_path="Admin Panel > Agent Management > Export Calls",
                example=(
                    "A CDR entry might look like:\n"
                    "2024-01-15, 14:30, 3m 42s, +15551234567, "
                    "+15559876543, Answered, Main"
                ),
                tips=[
                    "CDRs are essential for billing and compliance",
                    "Export regularly for backup purposes",
                    "Use spreadsheet software to analyze the CSV",
                ],
            ),
            TutorialStep(
                title="Exporting an agent's calls",
                description=(
                    "To export CDRs, go to Agent Management and press "
                    "Export Calls. Enter the agent's Telegram ID and the "
                    "bot sends you a CSV file with all their call records."
                ),
                button_path="Admin Panel > Agent Management > Export Calls",
                example=(
                    "Press 📤 Export Calls, enter the agent's Telegram ID. "
                    "The bot generates and sends a CSV file you can "
                    "download directly in Telegram."
                ),
                tips=[
                    "The CSV includes all calls, not just recent ones",
                    "Large exports may take a moment to generate",
                    "You can also view Call History for a quick overview",
                ],
            ),
            TutorialStep(
                title="Using Call History for quick review",
                description=(
                    "Call History in the Admin Panel lets you view CDRs "
                    "by date range without exporting. Choose from preset "
                    "ranges (24 hours, 7 days, 30 days) or enter a custom "
                    "number of days."
                ),
                button_path="Admin Panel > Call History",
                example=(
                    "Press 📋 Call History, select 'Last 7 Days'. You see "
                    "a summary of all calls in the past week with key "
                    "metrics."
                ),
                tips=[
                    "Use Call History for quick checks",
                    "Use Export Calls for detailed analysis",
                    "Custom range lets you look back any number of days",
                ],
            ),
        ],
    ),

    "coming_soon": TutorialTopic(
        title="🔮 Coming Soon Features",
        visibility="admin",
        steps=[
            TutorialStep(
                title="Voice Changing",
                description=(
                    "Voice Changing will let agents modify their voice "
                    "in real time during calls. This feature uses audio "
                    "processing to alter pitch, tone, and other voice "
                    "characteristics. It will be accessible from the "
                    "Live Control Panel's Voice Effect button."
                ),
                button_path="Active Call > Live Control Panel > Voice Effect",
                example=(
                    "During a call, press 🎭 Voice Effect to see available "
                    "voice presets. Select one to apply it in real time. "
                    "(Currently shows 'Coming Soon')"
                ),
                tips=[
                    "The Voice Effect button is already visible but disabled",
                    "Voice presets will include pitch and tone adjustments",
                    "This feature is under active development",
                ],
            ),
            TutorialStep(
                title="Auto-Translation",
                description=(
                    "Auto-Translation will provide real-time language "
                    "translation during calls. When enabled, the system "
                    "will translate speech between the agent and caller "
                    "automatically. It will be accessible from the Live "
                    "Control Panel's Translate button."
                ),
                button_path="Active Call > Live Control Panel > Translate",
                example=(
                    "During a call, press 🌐 Translate to select source "
                    "and target languages. The system translates speech "
                    "in both directions. (Currently shows 'Coming Soon')"
                ),
                tips=[
                    "The Translate button is already visible but disabled",
                    "Multiple language pairs will be supported",
                    "Translation quality depends on audio clarity",
                ],
            ),
            TutorialStep(
                title="What to expect",
                description=(
                    "Both Voice Changing and Auto-Translation are scaffold "
                    "features — the buttons and interfaces exist but the "
                    "backend processing is not yet implemented. When ready, "
                    "they will activate seamlessly within the existing "
                    "Live Control Panel without any changes to your workflow."
                ),
                button_path="Active Call > Live Control Panel",
                example=(
                    "When these features launch, the Voice Effect and "
                    "Translate buttons will become active. You will see "
                    "options appear when you press them instead of the "
                    "'Coming Soon' message."
                ),
                tips=[
                    "No action needed from you — features will activate automatically",
                    "Your existing workflow will not change",
                    "Stay tuned for announcements about availability",
                ],
            ),
        ],
    ),
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    try:
        return user_id == int(super_admin_id)
    except (ValueError, TypeError):
        return False


def _render_step(
    topic_key: str,
    step_index: int,
    topic: TutorialTopic,
) -> tuple[str, InlineKeyboardMarkup]:
    """Build the text and keyboard for a tutorial step.

    Returns
    -------
    tuple[str, InlineKeyboardMarkup]
        The formatted step text and the navigation keyboard.
    """
    step = topic.steps[step_index]
    total = len(topic.steps)

    tips_text = "\n".join(f"• {tip}" for tip in step.tips)

    text = (
        f"📖 {topic.title}\n"
        f"Step {step_index + 1} of {total}\n"
        f"─────────────────────\n"
        f"\n"
        f"📌 {step.title}\n"
        f"\n"
        f"{step.description}\n"
        f"\n"
        f"📍 Button Path: {step.button_path}\n"
        f"\n"
        f"💡 Example:\n"
        f"{step.example}\n"
        f"\n"
        f"📝 Tips:\n"
        f"{tips_text}"
    )

    # Build navigation buttons
    nav_row: list[InlineKeyboardButton] = []

    if step_index > 0:
        nav_row.append(
            InlineKeyboardButton(
                text="⬅️ Previous",
                callback_data=f"tutorial:step:{topic_key}:{step_index - 1}",
            )
        )

    if step_index < total - 1:
        nav_row.append(
            InlineKeyboardButton(
                text="Next ➡️",
                callback_data=f"tutorial:step:{topic_key}:{step_index + 1}",
            )
        )
    else:
        # Last step — show Done
        nav_row.append(
            InlineKeyboardButton(
                text="✅ Done",
                callback_data="tutorial:topics",
            )
        )

    back_row = [
        InlineKeyboardButton(
            text="🔙 Back to Topics",
            callback_data="tutorial:topics",
        )
    ]

    keyboard = InlineKeyboardMarkup([nav_row, back_row])
    return text, keyboard


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_tutorial_topics_keyboard(
    user_id: int,
    context,
) -> InlineKeyboardMarkup:
    """Build an InlineKeyboardMarkup listing tutorial topics filtered by visibility.

    Agent users see only topics with ``visibility="all"``.
    Super_Admin users see all topics.

    Each topic button has callback_data ``tutorial:topic:<key>``.
    A "🔙 Back to Main Menu" button is appended at the end.
    """
    is_admin = _is_super_admin(user_id, context)

    buttons: list[list[InlineKeyboardButton]] = []
    for key, topic in TUTORIAL_TOPICS.items():
        if topic.visibility == "all" or (topic.visibility == "admin" and is_admin):
            buttons.append([
                InlineKeyboardButton(
                    text=topic.title,
                    callback_data=f"tutorial:topic:{key}",
                )
            ])

    # Back to Main Menu
    buttons.append([
        InlineKeyboardButton(
            text="🔙 Back to Main Menu",
            callback_data="nav:main_menu",
        )
    ])

    return InlineKeyboardMarkup(buttons)


async def tutorial_topic_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Handle topic selection callback (``tutorial:topic:<key>``).

    Displays the first step of the selected topic.
    """
    query = update.callback_query
    if query is None:
        return

    data = query.data or ""
    # Parse topic key from "tutorial:topic:<key>"
    parts = data.split(":")
    if len(parts) < 3:
        await query.answer("❌ Invalid tutorial topic", show_alert=True)
        return

    topic_key = parts[2]
    topic = TUTORIAL_TOPICS.get(topic_key)

    if topic is None:
        await query.answer("❌ Tutorial topic not found", show_alert=True)
        return

    text, keyboard = _render_step(topic_key, 0, topic)

    try:
        await query.edit_message_text(
            text=text,
            reply_markup=keyboard,
        )
    except Exception:
        logger.debug("edit_message_text failed, sending new message")
        if query.message:
            await query.message.reply_text(
                text=text,
                reply_markup=keyboard,
            )


async def tutorial_step_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Handle step navigation callbacks (``tutorial:step:<key>:<index>``).

    Renders the requested step with Previous/Next/Done/Back to Topics buttons.
    """
    query = update.callback_query
    if query is None:
        return

    data = query.data or ""
    # Parse from "tutorial:step:<key>:<index>"
    parts = data.split(":")
    if len(parts) < 4:
        await query.answer("❌ Invalid tutorial step", show_alert=True)
        return

    topic_key = parts[2]
    try:
        step_index = int(parts[3])
    except (ValueError, IndexError):
        await query.answer("❌ Invalid step index", show_alert=True)
        return

    topic = TUTORIAL_TOPICS.get(topic_key)
    if topic is None:
        await query.answer("❌ Tutorial topic not found", show_alert=True)
        return

    if step_index < 0 or step_index >= len(topic.steps):
        await query.answer("❌ Step out of range", show_alert=True)
        return

    text, keyboard = _render_step(topic_key, step_index, topic)

    try:
        await query.edit_message_text(
            text=text,
            reply_markup=keyboard,
        )
    except Exception:
        logger.debug("edit_message_text failed, sending new message")
        if query.message:
            await query.message.reply_text(
                text=text,
                reply_markup=keyboard,
            )
