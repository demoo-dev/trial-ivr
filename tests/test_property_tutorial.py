"""Property-based tests for the tutorial system.

Uses Hypothesis to verify correctness properties across generated inputs.
Tests cover: tutorial topic visibility by role, tutorial data completeness,
and tutorial navigation buttons.

Properties tested: 7, 8, 9
"""

from __future__ import annotations

from unittest.mock import MagicMock

from hypothesis import given, settings
from hypothesis import strategies as st

from bot.menus.tutorial import (
    TUTORIAL_TOPICS,
    TutorialTopic,
    _render_step,
    build_tutorial_topics_keyboard,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SUPER_ADMIN_ID = 99999
REGULAR_USER_ID = 11111

# All topic keys from the tutorial data
ALL_TOPIC_KEYS = list(TUTORIAL_TOPICS.keys())


def _make_context(super_admin_id: int = SUPER_ADMIN_ID) -> MagicMock:
    """Build a mock PTB context with configurable SUPER_ADMIN_ID."""
    context = MagicMock()
    context.bot_data = {"SUPER_ADMIN_ID": str(super_admin_id)}
    return context


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Strategy for is_admin boolean
is_admin_st = st.booleans()

# Strategy for topic keys drawn from the actual tutorial data
topic_key_st = st.sampled_from(ALL_TOPIC_KEYS)


# ---------------------------------------------------------------------------
# Property 7: Tutorial topic visibility by role
# Feature: button-driven-ui, Property 7: Tutorial topic visibility by role
# **Validates: Requirements 6.1, 6.2**
# ---------------------------------------------------------------------------


class TestProperty7TutorialTopicVisibility:
    """Verify that tutorial topic visibility filtering works correctly by role."""

    @given(is_admin=is_admin_st, topic_key=topic_key_st)
    @settings(max_examples=100)
    def test_tutorial_topic_visibility_by_role(self, is_admin: bool, topic_key: str):
        # Feature: button-driven-ui, Property 7: Tutorial topic visibility by role
        user_id = SUPER_ADMIN_ID if is_admin else REGULAR_USER_ID
        context = _make_context(super_admin_id=SUPER_ADMIN_ID)

        markup = build_tutorial_topics_keyboard(user_id, context)

        # Collect all button labels from the built keyboard
        built_labels = {
            btn.text for row in markup.inline_keyboard for btn in row
        }

        topic = TUTORIAL_TOPICS[topic_key]

        if topic.visibility == "all":
            # All-visibility topics must always be present
            assert topic.title in built_labels, (
                f"Topic '{topic.title}' with visibility='all' should be "
                f"present for {'admin' if is_admin else 'regular user'}"
            )
        elif topic.visibility == "admin":
            if is_admin:
                # Admin topics must be present for admin users
                assert topic.title in built_labels, (
                    f"Topic '{topic.title}' with visibility='admin' "
                    f"should be present for admin"
                )
            else:
                # Admin topics must be absent for non-admin users
                assert topic.title not in built_labels, (
                    f"Topic '{topic.title}' with visibility='admin' "
                    f"should NOT be present for regular user"
                )


# ---------------------------------------------------------------------------
# Property 8: Tutorial data completeness
# Feature: button-driven-ui, Property 8: Tutorial data completeness
# **Validates: Requirements 6.3, 6.4**
# ---------------------------------------------------------------------------


class TestProperty8TutorialDataCompleteness:
    """Verify that all tutorial topics have complete data."""

    @given(topic_key=topic_key_st)
    @settings(max_examples=100)
    def test_tutorial_data_completeness(self, topic_key: str):
        # Feature: button-driven-ui, Property 8: Tutorial data completeness
        topic = TUTORIAL_TOPICS[topic_key]

        # Each topic must have at least 3 steps
        assert len(topic.steps) >= 3, (
            f"Topic '{topic_key}' has {len(topic.steps)} steps, "
            f"expected at least 3"
        )

        for i, step in enumerate(topic.steps):
            # title must be non-empty
            assert step.title, (
                f"Topic '{topic_key}', step {i}: title is empty"
            )

            # description must be non-empty
            assert step.description, (
                f"Topic '{topic_key}', step {i}: description is empty"
            )

            # button_path must be non-empty
            assert step.button_path, (
                f"Topic '{topic_key}', step {i}: button_path is empty"
            )

            # example must be non-empty
            assert step.example, (
                f"Topic '{topic_key}', step {i}: example is empty"
            )

            # tips must be a non-empty list
            assert isinstance(step.tips, list) and len(step.tips) > 0, (
                f"Topic '{topic_key}', step {i}: tips must be a "
                f"non-empty list, got {step.tips!r}"
            )


# ---------------------------------------------------------------------------
# Property 9: Tutorial navigation buttons
# Feature: button-driven-ui, Property 9: Tutorial navigation buttons
# **Validates: Requirements 6.5, 6.6**
# ---------------------------------------------------------------------------


class TestProperty9TutorialNavigationButtons:
    """Verify that tutorial navigation buttons are correct for any step."""

    @given(data=st.data())
    @settings(max_examples=100)
    def test_tutorial_navigation_buttons(self, data):
        # Feature: button-driven-ui, Property 9: Tutorial navigation buttons
        topic_key = data.draw(topic_key_st, label="topic_key")
        topic = TUTORIAL_TOPICS[topic_key]

        step_index = data.draw(
            st.integers(min_value=0, max_value=len(topic.steps) - 1),
            label="step_index",
        )

        text, keyboard = _render_step(topic_key, step_index, topic)

        # Collect all button texts from the keyboard
        all_buttons = [btn.text for row in keyboard.inline_keyboard for btn in row]

        total_steps = len(topic.steps)

        # If step is not the first: "⬅️ Previous" button must be present
        if step_index > 0:
            assert any("⬅️ Previous" in btn for btn in all_buttons), (
                f"Topic '{topic_key}', step {step_index}: "
                f"'⬅️ Previous' button should be present (not first step)"
            )
        else:
            assert not any("⬅️ Previous" in btn for btn in all_buttons), (
                f"Topic '{topic_key}', step {step_index}: "
                f"'⬅️ Previous' button should NOT be present (first step)"
            )

        # If step is not the last: "Next ➡️" button must be present
        if step_index < total_steps - 1:
            assert any("Next ➡️" in btn for btn in all_buttons), (
                f"Topic '{topic_key}', step {step_index}: "
                f"'Next ➡️' button should be present (not last step)"
            )
        else:
            # If step is the last: "✅ Done" button must be present
            assert any("✅ Done" in btn for btn in all_buttons), (
                f"Topic '{topic_key}', step {step_index}: "
                f"'✅ Done' button should be present (last step)"
            )
            assert not any("Next ➡️" in btn for btn in all_buttons), (
                f"Topic '{topic_key}', step {step_index}: "
                f"'Next ➡️' button should NOT be present (last step)"
            )

        # "🔙 Back to Topics" button must always be present
        assert any("🔙 Back to Topics" in btn for btn in all_buttons), (
            f"Topic '{topic_key}', step {step_index}: "
            f"'🔙 Back to Topics' button should always be present"
        )
