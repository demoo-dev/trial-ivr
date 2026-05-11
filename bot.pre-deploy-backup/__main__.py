"""Package entry point for the Trial Call Center Bot.

Run with: ``python -m bot``

Delegates to ``bot.main.main()`` which handles all initialisation,
handler registration, and polling.  Clean shutdown on KeyboardInterrupt.

Requirement: 13.1
"""

import logging
import sys

logger = logging.getLogger(__name__)


def _run() -> None:
    """Import and invoke the main entry point."""
    from .main import main  # noqa: WPS433 — deferred import is intentional

    try:
        main()
    except KeyboardInterrupt:
        logger.info("Bot stopped by user (KeyboardInterrupt)")
    except SystemExit:
        raise
    except Exception:
        logger.exception("Fatal error running the bot")
        sys.exit(1)


if __name__ == "__main__":
    _run()
