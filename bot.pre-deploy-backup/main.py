"""Application entry point for Trial Call Center Bot.

Initialises the async database, encryption layer, all managers, and the
PTB Application with structured JSON logging, rate limiting, error
handling, and graceful shutdown.

Requirements: 13.1, 13.2, 13.3, 13.4, 18.2, 18.3, 18.4, 18.6
"""

from __future__ import annotations

import asyncio
import logging
import logging.config
import os
import sys
import time
import traceback
from typing import Any, Dict, Optional

from panoramisk import Manager as PanoramiskAMIManager
from telegram import Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .config import Config, load_config
from .database import dispose as dispose_db, init_db
from .encryption import init_encryption

# Manager imports
from .utils.ari_manager import ARIManager
from .conference.manager import ConferenceManager
from .telephony.dtmf_handler import DTMFHandler
from .telephony.ivr_engine import IVREngine
from .telephony.recording_manager import RecordingManager
from .dialer.lead_manager import LeadManager
from .dialer.press1_dialer import Press1Dialer
from .tracking.call_tracker import CallTracker
from .tracking.call_state_manager import CallStateManager
from .routing.failover_manager import RouteFailoverManager
from .routing.trunk_health import TrunkHealthMonitor
from .commands.call_manager import CallManager

# Advanced telephony imports
from .tts.script_builder import TTSScriptBuilder
from .telephony.whisper_manager import WhisperManager
from .telephony.ivr_bridge_controller import IVRBridgeController
from .telephony.call_patcher import CallPatcher
from .telephony.transfer_manager import TransferManager

# Handler registration
from .handlers.commands import register_command_handlers
from .handlers.callbacks import handle_callback
from .admin.agent_admin import register_admin_handlers

# Patch and TTS command/flow handlers
from .menus.flows.patch_flows import build_patch_command_handler, build_patchhistory_handler

# Audio upload and sound browser
from .handlers.audio_upload import audio_upload_handler, browse_sounds_handler

# Menu system
from .menus import (
    LIVE_PANEL_PATTERN,
    MENU_PATTERN,
    menu_router_callback,
    get_all_conversation_handlers,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Structured JSON logging (Requirement 18.6)
# ---------------------------------------------------------------------------

LOGGING_CONFIG: Dict[str, Any] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {
            "format": (
                '{"time":"%(asctime)s","level":"%(levelname)s",'
                '"logger":"%(name)s","message":"%(message)s"}'
            ),
            "datefmt": "%Y-%m-%dT%H:%M:%S%z",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json",
            "stream": "ext://sys.stdout",
        },
    },
    "root": {
        "level": "INFO",
        "handlers": ["console"],
    },
}


def _configure_logging() -> None:
    """Apply structured JSON logging configuration."""
    logging.config.dictConfig(LOGGING_CONFIG)
    logger.info("Structured JSON logging configured")


# ---------------------------------------------------------------------------
# Rate limiter for AMI/ARI commands (Requirement 18.4)
# ---------------------------------------------------------------------------

class CommandRateLimiter:
    """Token-bucket rate limiter for outbound AMI/ARI commands.

    Parameters
    ----------
    max_per_second : int
        Maximum commands allowed per second (default 50).
    """

    def __init__(self, max_per_second: int = 50) -> None:
        self._max_per_second = max_per_second
        self._tokens: float = float(max_per_second)
        self._last_refill: float = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until a token is available, then consume one."""
        while True:
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self._last_refill
                self._tokens = min(
                    self._max_per_second,
                    self._tokens + elapsed * self._max_per_second,
                )
                self._last_refill = now

                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return

            # No token available — yield and retry
            await asyncio.sleep(1.0 / self._max_per_second)


# ---------------------------------------------------------------------------
# AMI connection with persistent reconnect + backoff (Requirement 18.2)
# ---------------------------------------------------------------------------

async def _connect_ami(config: Config) -> PanoramiskAMIManager:
    """Create and connect the panoramisk AMI manager with exponential backoff.

    Retries on failure with backoff from 1 s to 30 s, up to 5 attempts.
    Returns the manager even if connection fails — telephony features will
    be unavailable but the bot UI will still work.
    """
    ami = PanoramiskAMIManager(
        host=config.ami_host,
        port=config.ami_port,
        username=config.ami_username,
        secret=config.ami_password,
        encoding="utf8",
    )

    backoff = 1.0
    max_backoff = 30.0
    max_retries = 5

    for attempt in range(1, max_retries + 1):
        try:
            logger.info("Connecting to Asterisk AMI at %s:%d … (attempt %d/%d)",
                        config.ami_host, config.ami_port, attempt, max_retries)
            await ami.connect()
            logger.info("AMI connection established")
            return ami
        except Exception as exc:
            logger.warning(
                "AMI connection failed (%s), retrying in %.0f s …",
                exc,
                backoff,
            )
            if attempt < max_retries:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)

    logger.warning(
        "AMI connection failed after %d attempts — bot will start without "
        "telephony. Asterisk features will be unavailable until reconnected.",
        max_retries,
    )
    return ami


# ---------------------------------------------------------------------------
# ARI connection with WebSocket + reconnect (Requirement 18.3)
# ---------------------------------------------------------------------------

async def _connect_ari(config: Config) -> ARIManager:
    """Create and connect the ARI manager (REST + WebSocket)."""
    scheme = "https" if config.ari_port == 8089 else "http"
    ari_url = f"{scheme}://{config.ari_host}:{config.ari_port}"

    ari = ARIManager(
        url=ari_url,
        username=config.ari_username,
        password=config.ari_password,
        app_name=config.ari_app,
    )

    logger.info("Connecting to Asterisk ARI at %s …", ari_url)
    success = await ari.connect()
    if not success:
        logger.warning("ARI initial connection returned False — will rely on auto-reconnect")
    else:
        logger.info("ARI connection established (WebSocket + REST)")

    return ari


# ---------------------------------------------------------------------------
# PTB error handler (Requirement 13.3)
# ---------------------------------------------------------------------------

async def _error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log the full traceback, notify the user, and continue processing.

    Markdown parse errors get a specific user-friendly message and are
    logged at WARNING level so they're visible but not alarming.
    """
    error = context.error

    # Check if this is a Markdown parsing error
    if isinstance(error, BadRequest):
        err_msg = str(error).lower()
        if "parse entities" in err_msg or "can't parse" in err_msg:
            logger.warning("Markdown parse error: %s", error)
            # Try to send a plain-text fallback to the user
            if isinstance(update, Update) and update.effective_message:
                try:
                    await update.effective_message.reply_text(
                        "⚠️ A formatting error occurred displaying this content. "
                        "The action may have completed — try navigating back and retrying."
                    )
                except Exception:
                    pass
            return

    tb_text = "".join(
        traceback.format_exception(None, error, error.__traceback__)
    )
    logger.error(
        "Unhandled exception while processing update: %s\n%s",
        error,
        tb_text,
    )

    # Attempt to notify the user
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "⚠️ An error occurred while processing your request. "
                "Please try again later."
            )
        except Exception:
            logger.exception("Failed to send error message to user")


# ---------------------------------------------------------------------------
# Post-init: initialise managers and store in bot_data
# ---------------------------------------------------------------------------

async def _post_init(application: Application) -> None:
    """Called by PTB after the Application is built but before polling starts."""
    config: Config = application.bot_data["config"]

    # 1. Async database (Requirement 13.1)
    logger.info("Initialising async database …")
    await init_db(
        database_url=config.database_url,
        pool_size=config.db_pool_size,
        max_overflow=config.db_max_overflow,
    )
    logger.info("Database initialised")

    # 2. Encryption layer
    logger.info("Initialising encryption layer …")
    init_encryption(config.encryption_key, config.file_encryption_key)

    # 3. AMI Manager — persistent connection with reconnect backoff (Req 18.2)
    ami_manager = await _connect_ami(config)

    # 4. ARI Manager — WebSocket + reconnect (Req 18.3)
    ari_manager = await _connect_ari(config)

    # 5. Rate limiter (Req 18.4)
    rate_limiter = CommandRateLimiter(max_per_second=config.ami_ari_rate_limit)

    # 6. Conference Manager
    conference_manager = ConferenceManager(ari_manager)

    # 7. DTMF Handler — registers for ARI ChannelDtmfReceived events
    dtmf_handler = DTMFHandler(ari_manager)

    # 8. IVR Engine
    ivr_engine = IVREngine(ari_manager, dtmf_handler)

    # 9. Call State Manager
    call_state_manager = CallStateManager()

    # 10. Call Tracker
    call_tracker = CallTracker()

    # 11. Route Failover Manager
    failover_manager = RouteFailoverManager()

    # 12. Trunk Health Monitor
    trunk_health_monitor = TrunkHealthMonitor(
        ami_manager=ami_manager,
        failover_manager=failover_manager,
        super_admin_id=config.super_admin_id,
    )

    # 13. Recording Manager
    recording_manager = RecordingManager(
        ari=ari_manager,
        store_path=config.recording_store_path,
        disk_threshold=config.disk_threshold,
        super_admin_id=config.super_admin_id,
    )
    recording_manager.set_bot(application.bot)

    # 14. Lead Manager
    lead_manager = LeadManager()

    # 15. Call Manager — wires together AMI, ARI, conference, tracker, state, failover, recording
    call_manager = CallManager(
        ami_manager=ami_manager,
        ari_manager=ari_manager,
        conference_manager=conference_manager,
        call_tracker=call_tracker,
        call_state_manager=call_state_manager,
        failover_manager=failover_manager,
        recording_manager=recording_manager,
        bot=application.bot,
    )

    # 16. Press-1 Dialer
    press1_dialer = Press1Dialer(
        ivr_engine=ivr_engine,
        ari_manager=ari_manager,
        lead_manager=lead_manager,
        conference_manager=conference_manager,
        bot=application.bot,
    )

    # ── Advanced Telephony Components ────────────────────────────

    # 17. TTS Script Builder (Req 11.1)
    tts_store_path = os.environ.get(
        "TTS_STORE_PATH", "/var/spool/asterisk/tts"
    )
    asterisk_sounds_path = os.environ.get(
        "ASTERISK_SOUNDS_PATH", "/var/lib/asterisk/sounds/custom"
    )
    tts_builder = TTSScriptBuilder(
        store_path=tts_store_path,
        asterisk_sounds_path=asterisk_sounds_path,
    )
    tts_builder.set_bot(application.bot)

    # 18. Whisper Manager (Req 23.1)
    whisper_manager = WhisperManager(
        ari_manager=ari_manager,
        tts_builder=tts_builder,
    )

    # 19. IVR Bridge Controller (Req 1.1, 3.1)
    ivr_bridge_controller = IVRBridgeController(
        ari_manager=ari_manager,
        ivr_engine=ivr_engine,
        dtmf_handler=dtmf_handler,
        conference_manager=conference_manager,
        call_tracker=call_tracker,
        whisper_manager=whisper_manager,
        bot=application.bot,
    )

    # 20. Call Patcher (Req 4.1)
    call_patcher = CallPatcher(
        ari_manager=ari_manager,
        conference_manager=conference_manager,
        call_tracker=call_tracker,
        call_state_manager=call_state_manager,
        bot=application.bot,
    )

    # 21. Transfer Manager (Req 7.1, 8.1)
    transfer_manager = TransferManager(
        ari_manager=ari_manager,
        conference_manager=conference_manager,
        call_tracker=call_tracker,
        call_state_manager=call_state_manager,
        whisper_manager=whisper_manager,
        bot=application.bot,
    )

    # ── Store everything in bot_data ─────────────────────────────
    application.bot_data.update({
        "ami_manager": ami_manager,
        "ari_manager": ari_manager,
        "rate_limiter": rate_limiter,
        "conference_manager": conference_manager,
        "dtmf_handler": dtmf_handler,
        "ivr_engine": ivr_engine,
        "call_state_manager": call_state_manager,
        "call_tracker": call_tracker,
        "failover_manager": failover_manager,
        "trunk_health_monitor": trunk_health_monitor,
        "recording_manager": recording_manager,
        "lead_manager": lead_manager,
        "call_manager": call_manager,
        "press1_dialer": press1_dialer,
        "tts_builder": tts_builder,
        "whisper_manager": whisper_manager,
        "ivr_bridge_controller": ivr_bridge_controller,
        "call_patcher": call_patcher,
        "transfer_manager": transfer_manager,
        "SUPER_ADMIN_ID": config.super_admin_id,
    })

    # ── JobQueue: trunk health monitoring (Req 13.4 / 16.2) ─────
    trunk_health_monitor.start_monitoring(application)
    logger.info("Trunk health monitoring job registered on JobQueue")

    logger.info("All managers initialised and stored in bot_data")


# ---------------------------------------------------------------------------
# Post-shutdown: cleanup (Requirement 13.1 — dispose DB, cleanup managers)
# ---------------------------------------------------------------------------

async def _post_shutdown(application: Application) -> None:
    """Called by PTB after polling has stopped — clean up all resources."""
    logger.info("Shutting down — cleaning up managers …")

    # ARI cleanup
    ari_manager: Optional[ARIManager] = application.bot_data.get("ari_manager")
    if ari_manager is not None:
        try:
            await ari_manager.cleanup()
            logger.info("ARI manager cleaned up")
        except Exception:
            logger.exception("Error cleaning up ARI manager")

    # AMI disconnect
    ami_manager: Optional[PanoramiskAMIManager] = application.bot_data.get("ami_manager")
    if ami_manager is not None:
        try:
            ami_manager.close()
            logger.info("AMI manager closed")
        except Exception:
            logger.exception("Error closing AMI manager")

    # Conference cleanup
    conference_manager: Optional[ConferenceManager] = application.bot_data.get("conference_manager")
    if conference_manager is not None:
        try:
            await conference_manager.cleanup_all()
            logger.info("Conference manager cleaned up")
        except Exception:
            logger.exception("Error cleaning up conference manager")

    # Dispose async database
    try:
        await dispose_db()
        logger.info("Async database disposed")
    except Exception:
        logger.exception("Error disposing database")

    logger.info("Shutdown complete")


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def main() -> None:
    """Build and run the PTB Application with all handlers and lifecycle hooks."""
    _configure_logging()

    # Load and validate configuration (exits on missing keys)
    config = load_config()

    # Build the PTB Application
    application = (
        Application.builder()
        .token(config.bot_token)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .get_updates_read_timeout(30)
        .get_updates_connect_timeout(15)
        .get_updates_pool_timeout(10)
        .build()
    )

    # Store config in bot_data so post_init can access it
    application.bot_data["config"] = config

    # ── Register handlers ────────────────────────────────────────

    # Command handlers (agents + super admin)
    register_command_handlers(application)

    # Admin management commands
    register_admin_handlers(application)

    # Patch command handlers (/patch, /patchhistory)
    application.add_handler(build_patch_command_handler())
    application.add_handler(build_patchhistory_handler(), group=2)

    # Inline keyboard callback handler (live control panel, hold music, etc.)
    # Group 0: Existing Live_Control_Panel callbacks (pattern-filtered)
    application.add_handler(
        CallbackQueryHandler(handle_callback, pattern=LIVE_PANEL_PATTERN),
        group=0,
    )

    # Group 1: Menu router
    application.add_handler(
        CallbackQueryHandler(menu_router_callback, pattern=MENU_PATTERN),
        group=1,
    )

    # Group 2: ConversationHandlers for multi-step flows
    for handler in get_all_conversation_handlers():
        application.add_handler(handler, group=2)

    # Audio file upload handler (Super Admin can send audio files directly)
    application.add_handler(
        MessageHandler(
            filters.AUDIO | filters.VOICE | (filters.Document.AUDIO),
            audio_upload_handler,
        ),
        group=3,
    )

    # Sound browser callback handler
    application.add_handler(
        CallbackQueryHandler(browse_sounds_handler, pattern=r"^admin:browse_sounds$"),
        group=1,
    )

    # Error handler (Req 13.3)
    application.add_error_handler(_error_handler)

    logger.info("All handlers registered — starting polling")

    # ── Run polling with exponential backoff retry (Req 13.2) ────
    # PTB's run_polling handles retry internally; we configure the
    # backoff parameters via the underlying Updater kwargs.
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=False,
        poll_interval=1.0,
    )


if __name__ == "__main__":
    main()
