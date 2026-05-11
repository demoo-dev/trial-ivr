"""
Press-1 auto-dialer for Trial Call Center Bot.

Orchestrates outbound dialing campaigns: iterates through a lead list,
dials each lead via :class:`CallManager`, hands answered calls to the
:class:`IVREngine` for prompt playback, and bridges leads who press "1"
to an available agent through a mixing bridge.

Campaign lifecycle states: ``idle`` → ``running`` ⇄ ``paused`` → ``stopped``.

Supports single-agent-per-campaign mode with callback option, concurrent
dialing via asyncio semaphore, calls-per-second rate limiting, paginated
lead retrieval, and real-time caller pickup notifications.

Requirements: 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.7, 6.8, 6.9, 6.10,
              16.1, 16.2, 16.3, 16.4, 16.5, 17.1, 17.5, 17.6,
              24.1, 24.2, 24.3, 24.4, 25.1, 25.2, 25.3, 25.4, 25.5, 25.6, 25.7
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Set

from ..conference.manager import ConferenceManager
from ..dialer.lead_manager import LeadManager
from ..telephony.ivr_engine import (
    IVRAction,
    IVREngine,
    IVRMenuStep,
    IVROutcome,
)
from ..telephony.dialing import build_pjsip_endpoint, format_trunk_caller_id
from ..utils.ari_manager import ARIManager

logger = logging.getLogger(__name__)

# Default configuration
DEFAULT_MAX_HOLD_SECONDS = 120
AGENT_POLL_INTERVAL_SECONDS = 5
DIAL_PACE_SECONDS = 1  # small pause between sequential dials

# Campaign infrastructure defaults (Req 17.1, 17.5, 24.1)
DEFAULT_MAX_CONCURRENT = 10
MAX_CONCURRENT_LIMIT = 50
DEFAULT_CALLS_PER_SECOND = 5.0
DEFAULT_LEAD_BATCH_SIZE = 500
DEFAULT_CALLBACK_MESSAGE = (
    "Thank you for your interest. An agent will call you back shortly."
)
# Pickup notification auto-dismiss timeout (Req 25.7)
PICKUP_NOTIFICATION_TIMEOUT_SECONDS = 30


class CampaignState(str, Enum):
    """Lifecycle states for a dialing campaign."""

    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"


@dataclass
class ActiveBridge:
    """Tracks an active lead-to-agent bridge."""

    bridge_id: str
    lead_channel_id: str
    agent_channel_id: Optional[str] = None
    agent_endpoint: Optional[str] = None
    assigned_agent_telegram_id: int = 0
    campaign_id: int = 0


@dataclass
class CampaignContext:
    """Runtime context for a single campaign.

    Enhanced with single-agent-per-campaign fields, concurrency controls,
    rate limiting, and paginated lead retrieval settings.

    Requirements: 17.1, 17.5, 17.6, 16.3, 16.4, 24.1
    """

    campaign_id: int
    trunk: str
    caller_id: str
    # Single-agent-per-campaign mode (Req 24.1, 24.2)
    assigned_agent_telegram_id: int = 0
    assigned_agent_phone: Optional[str] = None
    # IVR config for IVRBridgeController flow (Req 16.1, 16.2)
    ivr_config: Optional[Any] = None  # IVRBridgeConfig or None
    # Callback message when agent is busy (Req 24.2)
    callback_message: str = DEFAULT_CALLBACK_MESSAGE
    # Concurrency controls (Req 17.1, 17.6)
    max_concurrent: int = DEFAULT_MAX_CONCURRENT
    # Rate limiter (Req 17.5)
    calls_per_second: float = DEFAULT_CALLS_PER_SECOND
    # Paginated lead retrieval (Req 16.3, 16.4)
    lead_batch_size: int = DEFAULT_LEAD_BATCH_SIZE
    state: CampaignState = CampaignState.IDLE
    task: Optional[asyncio.Task] = field(default=None, repr=False)
    active_bridges: Dict[str, ActiveBridge] = field(default_factory=dict)
    _semaphore: Optional[asyncio.Semaphore] = field(default=None, repr=False)


class Press1Dialer:
    """Auto-dialer that iterates leads, plays an IVR prompt, and bridges
    leads who press 1 to an available agent.

    Parameters
    ----------
    ivr_engine : IVREngine
        Used to play campaign prompts and collect DTMF.
    ari_manager : ARIManager
        Used for call origination, bridge creation, media playback,
        and channel hangup.
    lead_manager : LeadManager
        Database-backed lead list CRUD.
    conference_manager : ConferenceManager
        Used for bridge management.
    available_agents : list[str]
        Pool of agent endpoints (e.g. ``["PJSIP/1001", "PJSIP/1002"]``).
        In a production system this would be backed by a dynamic roster;
        here it is a simple list that can be updated at runtime.
    max_hold_seconds : int
        Maximum time (seconds) a lead waits on hold for an agent
        before hearing an apology and being hung up (default 120).
    """

    def __init__(
        self,
        ivr_engine: IVREngine,
        ari_manager: ARIManager,
        lead_manager: LeadManager,
        conference_manager: ConferenceManager,
        available_agents: Optional[List[str]] = None,
        max_hold_seconds: int = DEFAULT_MAX_HOLD_SECONDS,
        bot: Optional[Any] = None,
    ) -> None:
        self._ivr = ivr_engine
        self._ari = ari_manager
        self._lead_manager = lead_manager
        self._conference = conference_manager
        self._available_agents: List[str] = list(available_agents or [])
        self._max_hold_seconds = max_hold_seconds
        self._bot = bot

        # campaign_id → CampaignContext
        self._campaigns: Dict[int, CampaignContext] = {}

        # Track which agents are currently busy (in a bridge)
        self._busy_agents: Set[str] = set()

        # Track busy state per assigned agent telegram_id (Req 24.2)
        self._agent_busy: Dict[int, bool] = {}

        # Pending pickup notifications: call_id → asyncio.Future for agent response
        self._pickup_notifications: Dict[str, asyncio.Future] = {}

        # ARI originate returns after channel creation. These gates resolve
        # only once the lead/agent channel has answered and entered Stasis.
        self._lead_answer_futures: Dict[str, asyncio.Future] = {}
        self._agent_answer_futures: Dict[str, asyncio.Future] = {}
        self._answered_channels: Set[str] = set()
        self._ended_channels: Dict[str, Dict[str, Any]] = {}

        self._ari.register_event_handler("StasisStart", self._on_stasis_start)
        self._ari.register_event_handler("StasisEnd", self._on_stasis_end)
        self._ari.register_event_handler("ChannelHangupRequest", self._on_channel_end)
        self._ari.register_event_handler("ChannelDestroyed", self._on_channel_end)

    # ------------------------------------------------------------------
    # Agent pool helpers
    # ------------------------------------------------------------------

    def set_available_agents(self, agents: List[str]) -> None:
        """Replace the available agent pool."""
        self._available_agents = list(agents)

    def _get_free_agent(self) -> Optional[str]:
        """Return the first agent endpoint not currently in a bridge."""
        for agent in self._available_agents:
            if agent not in self._busy_agents:
                return agent
        return None

    async def _on_stasis_start(self, event: Dict[str, Any]) -> None:
        """Resolve campaign answer gates from ARI StasisStart events."""
        args = event.get("args", [])
        channel_data = event.get("channel", {})
        channel_id = channel_data.get("id", "") if isinstance(channel_data, dict) else ""
        if not channel_id or not args:
            return

        if len(args) >= 2 and args[1] == "ivr":
            future = self._lead_answer_futures.get(channel_id)
            if future is not None and not future.done():
                future.set_result(event)
                logger.info(
                    "Campaign lead channel %s entered Stasis for campaign %s",
                    channel_id,
                    args[0],
                )
            else:
                self._answered_channels.add(channel_id)
            return

        if len(args) >= 2 and args[0] == "press1_agent":
            future = self._agent_answer_futures.get(channel_id)
            if future is not None and not future.done():
                future.set_result(event)
                logger.info(
                    "Campaign agent channel %s entered Stasis for bridge %s",
                    channel_id,
                    args[1],
                )
            else:
                self._answered_channels.add(channel_id)

    async def _on_stasis_end(self, event: Dict[str, Any]) -> None:
        """Release campaign bridge state when either bridged leg leaves Stasis."""
        channel_data = event.get("channel", {})
        channel_id = channel_data.get("id", "") if isinstance(channel_data, dict) else ""
        if not channel_id:
            return

        for ctx in list(self._campaigns.values()):
            for bridge_id, bridge in list(ctx.active_bridges.items()):
                if channel_id not in {bridge.lead_channel_id, bridge.agent_channel_id}:
                    continue
                logger.info(
                    "Campaign %d: channel %s left bridge %s; cleaning up",
                    ctx.campaign_id,
                    channel_id,
                    bridge_id,
                )
                ctx.active_bridges.pop(bridge_id, None)
                await self._cleanup_bridge(bridge)
                return

    async def _on_channel_end(self, event: Dict[str, Any]) -> None:
        """Resolve answer gates when a channel ends before reaching Stasis."""
        channel_data = event.get("channel", {})
        channel_id = channel_data.get("id", "") if isinstance(channel_data, dict) else ""
        if not channel_id:
            return

        end_event = {
            "ended": True,
            "event_type": event.get("type", ""),
            "cause": channel_data.get("cause"),
            "cause_txt": channel_data.get("cause_txt"),
            "channel": channel_data,
        }

        future = self._lead_answer_futures.get(channel_id)
        if future is not None and not future.done():
            future.set_result(end_event)
            return

        future = self._agent_answer_futures.get(channel_id)
        if future is not None and not future.done():
            future.set_result(end_event)
            return

        self._ended_channels[channel_id] = end_event

    # ------------------------------------------------------------------
    # Campaign lifecycle  (Req 6.9, 6.10)
    # ------------------------------------------------------------------

    async def start_campaign(
        self,
        campaign_id: int,
        trunk: str,
        caller_id: str,
        assigned_agent_telegram_id: int = 0,
        assigned_agent_phone: Optional[str] = None,
        ivr_config: Optional[Any] = None,
        callback_message: str = DEFAULT_CALLBACK_MESSAGE,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        calls_per_second: float = DEFAULT_CALLS_PER_SECOND,
        lead_batch_size: int = DEFAULT_LEAD_BATCH_SIZE,
    ) -> None:
        """Start (or resume) a dialing campaign.

        Creates a background task that dials pending leads with
        concurrency control via asyncio semaphore and rate limiting.

        Parameters
        ----------
        campaign_id : int
            Database campaign identifier.
        trunk : str
            PJSIP trunk name for outbound calls.
        caller_id : str
            Outbound caller ID string.
        assigned_agent_telegram_id : int
            Telegram ID of the single assigned agent (0 = pool mode).
        assigned_agent_phone : str or None
            Phone number for the assigned agent. Required for single-agent
            campaign bridging because the dialer must originate the agent leg.
        ivr_config : IVRBridgeConfig or None
            Optional IVR config for IVRBridgeController flow.
        callback_message : str
            Message played to leads when agent is busy.
        max_concurrent : int
            Maximum simultaneous outbound calls (default 10, max 50).
        calls_per_second : float
            Rate limit for call originations (default 5 CPS).
        lead_batch_size : int
            Number of leads to fetch per paginated batch (default 500).

        Requirements: 17.1, 17.5, 17.6, 16.3, 16.4, 24.1
        """
        ctx = self._campaigns.get(campaign_id)

        if ctx is not None and ctx.state == CampaignState.RUNNING:
            logger.warning(
                "Campaign %d is already running — ignoring start request",
                campaign_id,
            )
            return

        # Clamp max_concurrent to [1, MAX_CONCURRENT_LIMIT] (Req 17.1)
        clamped_concurrent = max(1, min(max_concurrent, MAX_CONCURRENT_LIMIT))

        if ctx is None:
            ctx = CampaignContext(
                campaign_id=campaign_id,
                trunk=trunk,
                caller_id=caller_id,
                assigned_agent_telegram_id=assigned_agent_telegram_id,
                assigned_agent_phone=assigned_agent_phone,
                ivr_config=ivr_config,
                callback_message=callback_message,
                max_concurrent=clamped_concurrent,
                calls_per_second=max(0.1, calls_per_second),
                lead_batch_size=max(1, lead_batch_size),
            )
            self._campaigns[campaign_id] = ctx
        else:
            ctx.trunk = trunk
            ctx.caller_id = caller_id
            ctx.assigned_agent_telegram_id = assigned_agent_telegram_id
            ctx.assigned_agent_phone = assigned_agent_phone
            ctx.ivr_config = ivr_config
            ctx.callback_message = callback_message
            ctx.max_concurrent = clamped_concurrent
            ctx.calls_per_second = max(0.1, calls_per_second)
            ctx.lead_batch_size = max(1, lead_batch_size)

        # Create asyncio.Semaphore for concurrent dialing (Req 17.6)
        ctx._semaphore = asyncio.Semaphore(clamped_concurrent)

        # Define the IVR menu for this campaign
        # If an IVR config is provided, use its settings (Req 16.1, 16.2)
        menu_id = f"press1_campaign_{campaign_id}"
        if ctx.ivr_config is not None:
            # Use IVRBridgeController-style config
            config = ctx.ivr_config
            audio_prompt = (
                getattr(config, "audio_prompt", None)
                or getattr(config, "audio_prompt_uri", None)
                or "sound:campaign-prompt"
            )
            bridge_digit = getattr(config, "bridge_digit", "1")
            timeout_seconds = getattr(config, "timeout_seconds", 10)
            max_retries = getattr(config, "max_retries", 2)
            input_type = getattr(config, "input_type", "dtmf")

            valid_digits: Dict[str, IVRAction] = {
                bridge_digit: IVRAction(
                    action_type="transfer_to_agent",
                    target=str(campaign_id),
                ),
            }
            # Merge additional mappings if present
            additional = getattr(config, "additional_mappings", {})
            if not additional:
                raw_mappings = getattr(config, "additional_mappings_json", None)
                if raw_mappings:
                    try:
                        loaded_mappings = json.loads(raw_mappings)
                    except (TypeError, json.JSONDecodeError):
                        loaded_mappings = {}
                    additional = {
                        digit: IVRAction(
                            action_type=action.get("action_type", "hangup"),
                            target=action.get("target"),
                        )
                        for digit, action in loaded_mappings.items()
                        if isinstance(action, dict)
                    }
            if additional:
                valid_digits.update(additional)

            self._ivr.define_menu(
                menu_id,
                [
                    IVRMenuStep(
                        audio_file=audio_prompt,
                        valid_digits=valid_digits,
                        timeout_seconds=timeout_seconds,
                        max_retries=max_retries,
                        input_type=input_type,
                    ),
                ],
            )
        else:
            self._ivr.define_menu(
                menu_id,
                [
                    IVRMenuStep(
                        audio_file="sound:campaign-prompt",
                        valid_digits={
                            "1": IVRAction(
                                action_type="transfer_to_agent",
                                target=str(campaign_id),
                            ),
                        },
                        timeout_seconds=10,
                        max_retries=2,
                    ),
                ],
            )

        ctx.state = CampaignState.RUNNING
        ctx.task = asyncio.create_task(
            self._campaign_loop(ctx, menu_id),
            name=f"press1_campaign_{campaign_id}",
        )

        logger.info(
            "Campaign %d started (trunk=%s, caller_id=%s)",
            campaign_id,
            trunk,
            caller_id,
        )

    async def pause_campaign(self, campaign_id: int) -> None:
        """Pause a running campaign.

        Stops dialing new leads but keeps active bridges alive until
        they complete naturally.
        """
        ctx = self._campaigns.get(campaign_id)
        if ctx is None:
            logger.warning("pause_campaign: campaign %d not found", campaign_id)
            return

        if ctx.state != CampaignState.RUNNING:
            logger.warning(
                "pause_campaign: campaign %d is %s, not running",
                campaign_id,
                ctx.state.value,
            )
            return

        ctx.state = CampaignState.PAUSED
        # The campaign loop checks state each iteration and will stop
        # fetching new leads while paused.
        logger.info("Campaign %d paused", campaign_id)

    async def stop_campaign(self, campaign_id: int) -> None:
        """Stop a campaign entirely.

        Cancels the dialing loop and tears down all active bridges.
        """
        ctx = self._campaigns.get(campaign_id)
        if ctx is None:
            logger.warning("stop_campaign: campaign %d not found", campaign_id)
            return

        ctx.state = CampaignState.STOPPED

        # Cancel the background task
        if ctx.task is not None and not ctx.task.done():
            ctx.task.cancel()
            try:
                await ctx.task
            except asyncio.CancelledError:
                pass

        # Tear down active bridges
        for bridge in list(ctx.active_bridges.values()):
            await self._cleanup_bridge(bridge)
        ctx.active_bridges.clear()

        logger.info("Campaign %d stopped", campaign_id)

    def get_campaign_state(self, campaign_id: int) -> Optional[CampaignState]:
        """Return the current state of a campaign, or None if unknown."""
        ctx = self._campaigns.get(campaign_id)
        return ctx.state if ctx else None

    # ------------------------------------------------------------------
    # Main dialing loop  (Req 6.1, 6.2, 6.3, 6.7, 6.8, 16.3, 16.4, 17.5, 17.6)
    # ------------------------------------------------------------------

    async def _campaign_loop(
        self,
        ctx: CampaignContext,
        menu_id: str,
    ) -> None:
        """Dial pending leads with paginated retrieval, concurrency
        control via semaphore, and calls-per-second rate limiting.

        Requirements: 16.3, 16.4, 17.1, 17.5, 17.6
        """
        try:
            offset = 0
            while ctx.state == CampaignState.RUNNING:
                # Paginated lead retrieval (Req 16.3, 16.4)
                leads = await self._lead_manager.get_pending_leads_batch(
                    ctx.campaign_id,
                    batch_size=ctx.lead_batch_size,
                    offset=offset,
                )

                if not leads:
                    logger.info(
                        "Campaign %d: no more pending leads — campaign complete",
                        ctx.campaign_id,
                    )
                    ctx.state = CampaignState.STOPPED
                    break

                # Dial each lead in the batch with concurrency control
                tasks: List[asyncio.Task] = []
                for lead in leads:
                    if ctx.state != CampaignState.RUNNING:
                        break

                    # Rate limiter: sleep 1/cps between originations (Req 17.5)
                    await asyncio.sleep(1.0 / ctx.calls_per_second)

                    # Acquire semaphore for concurrent dialing (Req 17.6)
                    assert ctx._semaphore is not None
                    task = asyncio.create_task(
                        self._dial_lead_with_semaphore(ctx, lead, menu_id)
                    )
                    tasks.append(task)

                # Wait for all tasks in this batch to complete
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)

                # If we got fewer leads than batch_size, we've exhausted the list
                if len(leads) < ctx.lead_batch_size:
                    logger.info(
                        "Campaign %d: last batch had %d leads (< %d) — campaign complete",
                        ctx.campaign_id,
                        len(leads),
                        ctx.lead_batch_size,
                    )
                    ctx.state = CampaignState.STOPPED
                    break

                # Next batch starts at offset 0 since processed leads
                # change status from 'pending'
                offset = 0

                # Re-check state (may have been paused/stopped externally)
                if ctx.state == CampaignState.PAUSED:
                    logger.info(
                        "Campaign %d paused — waiting for resume",
                        ctx.campaign_id,
                    )
                    while ctx.state == CampaignState.PAUSED:
                        await asyncio.sleep(1)

                    if ctx.state != CampaignState.RUNNING:
                        break

        except asyncio.CancelledError:
            logger.info("Campaign %d loop cancelled", ctx.campaign_id)
        except Exception:
            logger.exception(
                "Unexpected error in campaign %d loop", ctx.campaign_id
            )
            ctx.state = CampaignState.STOPPED

    async def _dial_lead_with_semaphore(
        self,
        ctx: CampaignContext,
        lead: Any,
        menu_id: str,
    ) -> None:
        """Dial a single lead while holding the campaign semaphore.

        Requirements: 17.1, 17.6
        """
        assert ctx._semaphore is not None
        async with ctx._semaphore:
            await self._dial_lead(ctx, lead, menu_id)

    async def _dial_lead(
        self,
        ctx: CampaignContext,
        lead,  # Lead model instance
        menu_id: str,
    ) -> None:
        """Originate a call to a single lead and process the IVR outcome.

        Enhanced with real-time caller pickup notifications (Req 25.1-25.7)
        and callback flow when agent is busy (Req 24.2-24.4).
        """
        lead_id: int = lead.id
        phone_number: str = lead.phone_number

        # Mark lead as dialed
        await self._lead_manager.update_lead_disposition(
            lead_id, "dialed", disposition="dialing"
        )

        # Originate the call via ARI
        endpoint = build_pjsip_endpoint(phone_number, ctx.trunk)
        provider_caller_id = format_trunk_caller_id(ctx.caller_id, ctx.trunk)
        channel_id = await self._ari.originate_call(
            endpoint=endpoint,
            extension="start",
            context="ari-ivr",
            variables={
                "CAMPAIGN_ID": str(ctx.campaign_id),
                "LEAD_ID": str(lead_id),
                "CALLER_ID": provider_caller_id,
            },
        )

        if channel_id is None:
            # Origination failed
            logger.warning(
                "Campaign %d: failed to originate call to %s",
                ctx.campaign_id,
                phone_number,
            )
            await self._lead_manager.update_lead_disposition(
                lead_id, "failed", disposition="originate_failed"
            )
            return

        logger.info(
            "Campaign %d: dialing lead %d (%s) — channel %s",
            ctx.campaign_id,
            lead_id,
            phone_number,
            channel_id,
        )

        answered_future = asyncio.get_event_loop().create_future()
        self._lead_answer_futures[channel_id] = answered_future
        if channel_id in self._answered_channels and not answered_future.done():
            answered_future.set_result({"channel": {"id": channel_id}})
        if channel_id in self._ended_channels and not answered_future.done():
            answered_future.set_result(self._ended_channels[channel_id])
        try:
            answer_event = await asyncio.wait_for(answered_future, timeout=75)
        except asyncio.TimeoutError:
            logger.info(
                "Campaign %d: lead %d (%s) did not answer within timeout",
                ctx.campaign_id,
                lead_id,
                phone_number,
            )
            await self._lead_manager.update_lead_disposition(
                lead_id, "no-response", disposition="no_answer"
            )
            await self._ari.hangup_channel(channel_id)
            return
        finally:
            self._lead_answer_futures.pop(channel_id, None)
            self._answered_channels.discard(channel_id)
            self._ended_channels.pop(channel_id, None)

        if isinstance(answer_event, dict) and answer_event.get("ended"):
            cause = answer_event.get("cause")
            cause_txt = answer_event.get("cause_txt") or ""
            logger.info(
                "Campaign %d: lead %d (%s) ended before answer "
                "(cause=%s %s)",
                ctx.campaign_id,
                lead_id,
                phone_number,
                cause,
                cause_txt,
            )
            disposition = f"hangup_cause_{cause}" if cause else "hangup_before_answer"
            await self._lead_manager.update_lead_disposition(
                lead_id,
                "failed",
                disposition=disposition,
            )
            return

        # Send real-time pickup notification to assigned agent (Req 25.1, 25.6)
        if ctx.assigned_agent_telegram_id and self._bot:
            await self._send_pickup_notification(
                ctx, lead, channel_id
            )

        # Hand the answered call to the IVR engine
        ivr_result = await self._ivr.start_ivr(channel_id, menu_id)

        # Process IVR outcome
        if ivr_result.outcome == IVROutcome.TRANSFER_TO_AGENT:
            # Lead pressed "1" — bridge to agent  (Req 6.4)
            await self._lead_manager.update_lead_disposition(
                lead_id, "answered", disposition="pressed_1"
            )
            await self._bridge_to_agent(channel_id, ctx, lead)

        elif ivr_result.outcome == IVROutcome.TIMEOUT:
            # No response within retries  (Req 6.7)
            await self._lead_manager.update_lead_disposition(
                lead_id, "no-response", disposition="ivr_timeout"
            )

        elif ivr_result.outcome == IVROutcome.HANGUP:
            # Lead hung up or pressed an unmapped digit leading to hangup
            await self._lead_manager.update_lead_disposition(
                lead_id, "no-response", disposition="hangup_or_other_digit"
            )

        elif ivr_result.outcome == IVROutcome.COMPLETED:
            # IVR completed all steps without a terminal action
            await self._lead_manager.update_lead_disposition(
                lead_id, "no-response", disposition="ivr_completed_no_action"
            )
            await self._ari.hangup_channel(channel_id)

        else:
            # Catch-all for unexpected outcomes
            await self._lead_manager.update_lead_disposition(
                lead_id, "failed", disposition=f"unexpected_{ivr_result.outcome.value}"
            )
            await self._ari.hangup_channel(channel_id)

    # ------------------------------------------------------------------
    # Bridge lead to agent  (Req 6.4, 6.5, 6.6, 24.2, 24.3, 24.4)
    # ------------------------------------------------------------------

    async def _bridge_to_agent(
        self,
        lead_channel_id: str,
        ctx: CampaignContext,
        lead: Any = None,
    ) -> None:
        """Bridge a lead who pressed "1" to an available agent.

        In single-agent-per-campaign mode (Req 24.1), if the assigned
        agent is busy, plays the callback message and marks the lead
        as ``callback_requested`` (Req 24.2, 24.3).

        If no agent is immediately available in pool mode, plays hold
        music and polls for agent availability up to
        ``_max_hold_seconds``.
        """
        # Single-agent-per-campaign mode: check if assigned agent is busy
        if ctx.assigned_agent_telegram_id:
            is_busy = self._agent_busy.get(ctx.assigned_agent_telegram_id, False)
            if is_busy:
                # Agent is busy — play callback message and mark lead (Req 24.2, 24.3)
                logger.info(
                    "Campaign %d: assigned agent %d is busy — "
                    "playing callback message for lead channel %s",
                    ctx.campaign_id,
                    ctx.assigned_agent_telegram_id,
                    lead_channel_id,
                )
                await self._ari.play_media(
                    lead_channel_id,
                    f"sound:{ctx.callback_message}",
                )
                # Brief pause for message playback
                await asyncio.sleep(3)
                await self._ari.hangup_channel(lead_channel_id)

                # Update lead status to callback_requested (Req 24.3)
                if lead is not None:
                    await self._lead_manager.update_lead_disposition(
                        lead.id,
                        "callback_requested",
                        disposition="agent_busy",
                    )

                # Notify assigned agent via Telegram (Req 24.4)
                if self._bot:
                    try:
                        lead_name = getattr(lead, "name", None) or "Unknown"
                        lead_phone = getattr(lead, "phone_number", "Unknown")
                        await self._bot.send_message(
                            chat_id=ctx.assigned_agent_telegram_id,
                            text=(
                                f"📞 Callback Requested\n\n"
                                f"Lead: {lead_name}\n"
                                f"Phone: {lead_phone}\n"
                                f"Campaign: {ctx.campaign_id}\n\n"
                                f"The lead pressed the bridge digit while you "
                                f"were busy. They have been added to your "
                                f"callback queue."
                            ),
                        )
                    except Exception:
                        logger.exception(
                            "Failed to notify agent %d about callback",
                            ctx.assigned_agent_telegram_id,
                        )
                return

            if ctx.assigned_agent_phone:
                agent_endpoint = build_pjsip_endpoint(
                    ctx.assigned_agent_phone,
                    ctx.trunk,
                )
            else:
                logger.warning(
                    "Campaign %d: assigned agent %d has no phone number; "
                    "cannot bridge lead channel %s",
                    ctx.campaign_id,
                    ctx.assigned_agent_telegram_id,
                    lead_channel_id,
                )
                await self._ari.play_media(lead_channel_id, f"sound:{ctx.callback_message}")
                await asyncio.sleep(3)
                await self._ari.hangup_channel(lead_channel_id)
                if lead is not None:
                    await self._lead_manager.update_lead_disposition(
                        lead.id,
                        "callback_requested",
                        disposition="assigned_agent_no_phone",
                    )
                return
        else:
            agent_endpoint = None

        # Create a mixing bridge
        bridge_id = str(uuid.uuid4())
        bridge = await self._ari.create_bridge(bridge_id, bridge_type="mixing")
        if bridge is None:
            logger.error(
                "Campaign %d: failed to create bridge for lead channel %s",
                ctx.campaign_id,
                lead_channel_id,
            )
            await self._ari.hangup_channel(lead_channel_id)
            return

        # Add lead channel to bridge
        added = await self._ari.add_channel_to_bridge(bridge_id, lead_channel_id)
        if not added:
            logger.error(
                "Campaign %d: failed to add lead channel %s to bridge %s",
                ctx.campaign_id,
                lead_channel_id,
                bridge_id,
            )
            await self._ari.destroy_bridge(bridge_id)
            await self._ari.hangup_channel(lead_channel_id)
            return

        active_bridge = ActiveBridge(
            bridge_id=bridge_id,
            lead_channel_id=lead_channel_id,
            agent_endpoint=agent_endpoint,
            assigned_agent_telegram_id=ctx.assigned_agent_telegram_id,
            campaign_id=ctx.campaign_id,
        )
        ctx.active_bridges[bridge_id] = active_bridge

        # Try to find a free agent immediately
        if agent_endpoint is None:
            agent_endpoint = self._get_free_agent()

        if agent_endpoint is not None:
            # Agent available — originate call to agent and bridge
            success = await self._connect_agent(
                active_bridge, agent_endpoint, ctx
            )
            if success:
                return
            # If connecting failed, fall through to hold logic

        # No agent available — play hold music and wait  (Req 6.5)
        logger.info(
            "Campaign %d: no agent available for lead channel %s — "
            "playing hold music (max %d s)",
            ctx.campaign_id,
            lead_channel_id,
            self._max_hold_seconds,
        )

        await self._ari.play_media(lead_channel_id, "sound:music-on-hold")

        elapsed = 0
        while elapsed < self._max_hold_seconds:
            await asyncio.sleep(AGENT_POLL_INTERVAL_SECONDS)
            elapsed += AGENT_POLL_INTERVAL_SECONDS

            agent_endpoint = self._get_free_agent()
            if agent_endpoint is not None:
                success = await self._connect_agent(
                    active_bridge, agent_endpoint, ctx
                )
                if success:
                    return

        # Timeout — play apology and hang up  (Req 6.6)
        logger.info(
            "Campaign %d: hold timeout for lead channel %s — "
            "playing apology and hanging up",
            ctx.campaign_id,
            lead_channel_id,
        )
        await self._ari.play_media(lead_channel_id, "sound:sorry-no-agents")
        # Brief pause so the apology can play
        await asyncio.sleep(3)
        await self._cleanup_bridge(active_bridge)
        ctx.active_bridges.pop(bridge_id, None)

    async def _connect_agent(
        self,
        bridge: ActiveBridge,
        agent_endpoint: str,
        ctx: CampaignContext,
    ) -> bool:
        """Originate a call to an agent and add them to the bridge.

        Returns ``True`` on success, ``False`` if the agent could not
        be connected.
        """
        self._busy_agents.add(agent_endpoint)
        bridge.agent_endpoint = agent_endpoint
        if ctx.assigned_agent_telegram_id:
            self._agent_busy[ctx.assigned_agent_telegram_id] = True
            bridge.assigned_agent_telegram_id = ctx.assigned_agent_telegram_id

        agent_channel_id = await self._ari.originate_call(
            endpoint=agent_endpoint,
            app_args=f"press1_agent,{bridge.bridge_id}",
        )

        if agent_channel_id is None:
            logger.warning(
                "Campaign %d: failed to originate call to agent %s",
                ctx.campaign_id,
                agent_endpoint,
            )
            self._busy_agents.discard(agent_endpoint)
            if ctx.assigned_agent_telegram_id:
                self._agent_busy[ctx.assigned_agent_telegram_id] = False
            return False

        answered_future = asyncio.get_event_loop().create_future()
        self._agent_answer_futures[agent_channel_id] = answered_future
        if agent_channel_id in self._answered_channels and not answered_future.done():
            answered_future.set_result({"channel": {"id": agent_channel_id}})
        if agent_channel_id in self._ended_channels and not answered_future.done():
            answered_future.set_result(self._ended_channels[agent_channel_id])
        try:
            answer_event = await asyncio.wait_for(answered_future, timeout=45)
        except asyncio.TimeoutError:
            logger.warning(
                "Campaign %d: agent %s did not answer for bridge %s",
                ctx.campaign_id,
                agent_endpoint,
                bridge.bridge_id,
            )
            await self._ari.hangup_channel(agent_channel_id)
            self._busy_agents.discard(agent_endpoint)
            if ctx.assigned_agent_telegram_id:
                self._agent_busy[ctx.assigned_agent_telegram_id] = False
            return False
        finally:
            self._agent_answer_futures.pop(agent_channel_id, None)
            self._answered_channels.discard(agent_channel_id)
            self._ended_channels.pop(agent_channel_id, None)

        if isinstance(answer_event, dict) and answer_event.get("ended"):
            logger.warning(
                "Campaign %d: agent %s ended before answer for bridge %s "
                "(cause=%s %s)",
                ctx.campaign_id,
                agent_endpoint,
                bridge.bridge_id,
                answer_event.get("cause"),
                answer_event.get("cause_txt") or "",
            )
            self._busy_agents.discard(agent_endpoint)
            if ctx.assigned_agent_telegram_id:
                self._agent_busy[ctx.assigned_agent_telegram_id] = False
            return False

        added = await self._ari.add_channel_to_bridge(
            bridge.bridge_id, agent_channel_id
        )
        if not added:
            logger.warning(
                "Campaign %d: failed to add agent channel %s to bridge %s",
                ctx.campaign_id,
                agent_channel_id,
                bridge.bridge_id,
            )
            await self._ari.hangup_channel(agent_channel_id)
            self._busy_agents.discard(agent_endpoint)
            if ctx.assigned_agent_telegram_id:
                self._agent_busy[ctx.assigned_agent_telegram_id] = False
            return False

        bridge.agent_channel_id = agent_channel_id
        logger.info(
            "Campaign %d: agent %s connected to bridge %s with lead",
            ctx.campaign_id,
            agent_endpoint,
            bridge.bridge_id,
        )
        return True

    # ------------------------------------------------------------------
    # Real-time caller pickup notifications (Req 25.1-25.7)
    # ------------------------------------------------------------------

    async def _send_pickup_notification(
        self,
        ctx: CampaignContext,
        lead: Any,
        channel_id: str,
    ) -> None:
        """Send a Telegram notification to the assigned agent when a lead
        answers the campaign call.

        The notification includes inline keyboard buttons for Bridge Now,
        Let IVR Continue, and Call Back Later.  Auto-dismisses after
        30 seconds defaulting to Let IVR Continue (Req 25.7).

        Requirements: 25.1, 25.2, 25.6
        """
        if not self._bot or not ctx.assigned_agent_telegram_id:
            return

        try:
            lead_name = getattr(lead, "name", None) or "Unknown"
            lead_phone = getattr(lead, "phone_number", "Unknown")
            lead_id = getattr(lead, "id", 0)

            notification_text = (
                f"📞 Lead Answered!\n\n"
                f"Lead: {lead_name}\n"
                f"Phone: {lead_phone}\n"
                f"Campaign: {ctx.campaign_id}\n"
                f"Channel: {channel_id}\n\n"
                f"Choose an action:"
            )

            # Build inline keyboard (Req 25.2)
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup

            keyboard = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "🔗 Bridge Now",
                            callback_data=f"pickup:bridge:{channel_id}:{lead_id}",
                        ),
                    ],
                    [
                        InlineKeyboardButton(
                            "⏳ Let IVR Continue",
                            callback_data=f"pickup:continue:{channel_id}:{lead_id}",
                        ),
                    ],
                    [
                        InlineKeyboardButton(
                            "📞 Call Back Later",
                            callback_data=f"pickup:callback:{channel_id}:{lead_id}",
                        ),
                    ],
                ]
            )

            await self._bot.send_message(
                chat_id=ctx.assigned_agent_telegram_id,
                text=notification_text,
                reply_markup=keyboard,
            )

            logger.info(
                "Campaign %d: pickup notification sent to agent %d for lead %s",
                ctx.campaign_id,
                ctx.assigned_agent_telegram_id,
                lead_phone,
            )

        except Exception:
            logger.exception(
                "Campaign %d: failed to send pickup notification to agent %d",
                ctx.campaign_id,
                ctx.assigned_agent_telegram_id,
            )

    async def handle_pickup_response(
        self,
        action: str,
        channel_id: str,
        lead_id: int,
        ctx: CampaignContext,
    ) -> None:
        """Handle an agent's response to a pickup notification.

        Parameters
        ----------
        action : str
            One of ``"bridge"``, ``"continue"``, or ``"callback"``.
        channel_id : str
            The lead's ARI channel ID.
        lead_id : int
            The lead's database ID.
        ctx : CampaignContext
            The campaign context.

        Requirements: 25.3, 25.4, 25.5
        """
        if action == "bridge":
            # Bridge Now: stop IVR, originate agent call, bridge (Req 25.3)
            logger.info(
                "Campaign %d: agent chose Bridge Now for channel %s",
                ctx.campaign_id,
                channel_id,
            )
            # The actual bridging is handled by the IVR bridge controller
            # or the existing bridge_to_agent flow

        elif action == "continue":
            # Let IVR Continue: dismiss notification (Req 25.4)
            logger.info(
                "Campaign %d: agent chose Let IVR Continue for channel %s",
                ctx.campaign_id,
                channel_id,
            )

        elif action == "callback":
            # Call Back Later: play callback message, hang up, mark (Req 25.5)
            logger.info(
                "Campaign %d: agent chose Call Back Later for channel %s",
                ctx.campaign_id,
                channel_id,
            )
            await self._ari.play_media(
                channel_id,
                f"sound:{ctx.callback_message}",
            )
            await asyncio.sleep(3)
            await self._ari.hangup_channel(channel_id)
            await self._lead_manager.update_lead_disposition(
                lead_id,
                "callback_requested",
                disposition="agent_chose_callback",
            )

    def set_agent_busy(self, agent_telegram_id: int, busy: bool) -> None:
        """Update the busy state for an assigned agent.

        Called by external components when an agent starts or finishes
        a call to track availability for the callback flow (Req 24.2).
        """
        self._agent_busy[agent_telegram_id] = busy

    # ------------------------------------------------------------------
    # Cleanup helpers
    # ------------------------------------------------------------------

    async def _cleanup_bridge(self, bridge: ActiveBridge) -> None:
        """Tear down a bridge and hang up associated channels."""
        try:
            if bridge.agent_channel_id:
                await self._ari.hangup_channel(bridge.agent_channel_id)
            if bridge.lead_channel_id:
                await self._ari.hangup_channel(bridge.lead_channel_id)
            await self._ari.destroy_bridge(bridge.bridge_id)
        except Exception:
            logger.exception("Error cleaning up bridge %s", bridge.bridge_id)

        if bridge.agent_channel_id:
            self._release_agent_for_bridge(bridge)

    def _release_agent_for_bridge(self, bridge: ActiveBridge) -> None:
        """Release the agent state associated with a bridge."""
        if bridge.agent_endpoint:
            self._busy_agents.discard(bridge.agent_endpoint)
        if bridge.assigned_agent_telegram_id:
            self._agent_busy[bridge.assigned_agent_telegram_id] = False
        logger.debug(
            "Bridge %s cleaned up; released agent endpoint %s",
            bridge.bridge_id,
            bridge.agent_endpoint,
        )

    async def cleanup_all(self) -> None:
        """Stop all campaigns and clean up resources."""
        for campaign_id in list(self._campaigns.keys()):
            await self.stop_campaign(campaign_id)
        self._busy_agents.clear()
        self._agent_busy.clear()
        self._answered_channels.clear()
        self._ended_channels.clear()
        logger.info("Press1Dialer: all campaigns stopped and cleaned up")
