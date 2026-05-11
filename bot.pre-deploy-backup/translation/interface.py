"""
Translation Interface — scaffold for future auto-translation functionality.

All methods raise NotImplementedError until the feature is built out.
"""

from typing import List


class TranslationInterface:
    """Placeholder interface for real-time audio translation capabilities.

    This class defines the contract for translating audio streams between
    languages during active calls. All methods currently raise NotImplementedError.
    """

    async def translate_audio_stream(
        self, channel_id: str, source_language: str, target_language: str
    ) -> None:
        """Start translating the audio stream on the specified channel.

        Args:
            channel_id: The ARI channel identifier.
            source_language: The source language code (e.g., "en").
            target_language: The target language code (e.g., "es").

        Raises:
            NotImplementedError: Always, until the feature is implemented.
        """
        raise NotImplementedError("Auto-translation is not yet implemented")

    async def stop_translation(self, channel_id: str) -> None:
        """Stop any active translation on the specified channel.

        Args:
            channel_id: The ARI channel identifier.

        Raises:
            NotImplementedError: Always, until the feature is implemented.
        """
        raise NotImplementedError("Auto-translation is not yet implemented")

    def list_supported_languages(self) -> List[str]:
        """Return a list of supported language codes.

        Returns:
            A list of language code strings.

        Raises:
            NotImplementedError: Always, until the feature is implemented.
        """
        raise NotImplementedError("Auto-translation is not yet implemented")
