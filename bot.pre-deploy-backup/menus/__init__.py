"""Button-driven UI menu system for Trial Call Center Bot.

Provides inline keyboard menus, a central callback router, and
conversation-flow aggregation.  All public symbols are re-exported here
so that ``bot.main`` can do::

    from bot.menus import (
        menu_router_callback,
        MENU_PATTERN,
        LIVE_PANEL_PATTERN,
        get_all_conversation_handlers,
    )
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Re-exports from router.py (implemented in Task 2.1)
# ---------------------------------------------------------------------------

from .router import MENU_PATTERN, LIVE_PANEL_PATTERN, menu_router_callback  # noqa: F401


# ---------------------------------------------------------------------------
# Conversation-handler aggregator — delegates to flows sub-package.
# ---------------------------------------------------------------------------

def get_all_conversation_handlers() -> list:
    """Return every ``ConversationHandler`` registered by flow modules.

    Delegates to :func:`bot.menus.flows.get_all_conversation_handlers`.
    """
    from .flows import get_all_conversation_handlers as _flows_get_all  # noqa: WPS433
    return _flows_get_all()
