"""
Voice Changer Interface — scaffold for future voice effect functionality.

All methods raise NotImplementedError until the feature is built out.
"""

from typing import List


class VoiceChangerInterface:
    """Placeholder interface for voice changing capabilities.

    This class defines the contract for applying real-time voice effects
    to call channels. All methods currently raise NotImplementedError.
    """

    async def apply_voice_effect(self, channel_id: str, effect_name: str) -> None:
        """Apply a voice effect to the specified channel.

        Args:
            channel_id: The ARI channel identifier.
            effect_name: Name of the voice effect to apply.

        Raises:
            NotImplementedError: Always, until the feature is implemented.
        """
        raise NotImplementedError("Voice changing is not yet implemented")

    async def remove_voice_effect(self, channel_id: str) -> None:
        """Remove any active voice effect from the specified channel.

        Args:
            channel_id: The ARI channel identifier.

        Raises:
            NotImplementedError: Always, until the feature is implemented.
        """
        raise NotImplementedError("Voice changing is not yet implemented")

    def list_available_effects(self) -> List[str]:
        """Return a list of available voice effect names.

        Returns:
            A list of effect name strings.

        Raises:
            NotImplementedError: Always, until the feature is implemented.
        """
        raise NotImplementedError("Voice changing is not yet implemented")
