"""
TTS (Text-to-Speech) module for Trial Call Center Bot.

Provides audio generation from text with template support, preview,
and deployment to the Asterisk sounds directory.

Requirements: 11.1, 11.2, 11.3, 13.1
"""

from bot.tts.script_builder import (
    ScriptTemplate,
    TTSBackend,
    TTSConfig,
    TTSScriptBuilder,
)

__all__ = [
    "TTSBackend",
    "TTSConfig",
    "ScriptTemplate",
    "TTSScriptBuilder",
]
