"""Preservation property tests for black-trunk and red-trunk behavior.

These tests capture the CURRENT correct behavior of black-trunk and red-trunk
dial-string formatting and caller ID handling. They must PASS on the unfixed
code to establish a baseline, and continue to PASS after the main-trunk fix
is applied — confirming no regressions.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4**
"""

from __future__ import annotations

from pathlib import Path

import hypothesis.strategies as st
from hypothesis import given, settings

from bot.telephony.dialing import (
    build_pjsip_endpoint,
    format_trunk_caller_id,
)

# Strategy: generate phone number digit strings (no '+' prefix)
phone_digits = st.from_regex(r"[1-9][0-9]{9,14}", fullmatch=True)


class TestBlackTrunkPreservation:
    """Property tests verifying black-trunk dial string behavior is unchanged."""

    @given(digits=phone_digits)
    @settings(max_examples=50)
    def test_black_trunk_dial_string_strips_plus_and_prepends_prefix(
        self, digits: str
    ) -> None:
        """For all generated phone numbers (with/without +), build_pjsip_endpoint
        on black-trunk SHALL strip '+' and prepend '11001'.

        **Validates: Requirements 3.1**
        """
        # Test with '+' prefix
        number_with_plus = f"+{digits}"
        result = build_pjsip_endpoint(number_with_plus, "black-trunk")
        expected = f"PJSIP/11001{digits}@black-trunk"
        assert result == expected, (
            f"build_pjsip_endpoint({number_with_plus!r}, 'black-trunk') "
            f"returned {result!r}, expected {expected!r}"
        )

        # Test without '+' prefix
        result_no_plus = build_pjsip_endpoint(digits, "black-trunk")
        expected_no_plus = f"PJSIP/11001{digits}@black-trunk"
        assert result_no_plus == expected_no_plus, (
            f"build_pjsip_endpoint({digits!r}, 'black-trunk') "
            f"returned {result_no_plus!r}, expected {expected_no_plus!r}"
        )

    @given(digits=phone_digits)
    @settings(max_examples=50)
    def test_black_trunk_caller_id_strips_plus(self, digits: str) -> None:
        """For all generated caller IDs, format_trunk_caller_id on black-trunk
        SHALL strip the '+' prefix.

        **Validates: Requirements 3.1**
        """
        caller_id_with_plus = f"+{digits}"
        result = format_trunk_caller_id(caller_id_with_plus, "black-trunk")
        assert result == digits, (
            f"format_trunk_caller_id({caller_id_with_plus!r}, 'black-trunk') "
            f"returned {result!r}, expected {digits!r}"
        )

        # Without '+' prefix, should pass through unchanged
        result_no_plus = format_trunk_caller_id(digits, "black-trunk")
        assert result_no_plus == digits, (
            f"format_trunk_caller_id({digits!r}, 'black-trunk') "
            f"returned {result_no_plus!r}, expected {digits!r}"
        )


class TestRedTrunkPreservation:
    """Property tests verifying red-trunk dial string behavior is unchanged."""

    @given(digits=phone_digits)
    @settings(max_examples=50)
    def test_red_trunk_dial_string_keeps_plus_no_prefix(
        self, digits: str
    ) -> None:
        """For all generated phone numbers (with/without +), build_pjsip_endpoint
        on red-trunk SHALL keep '+' prefix and add no prefix.

        **Validates: Requirements 3.2**
        """
        # Test with '+' prefix — should keep it
        number_with_plus = f"+{digits}"
        result = build_pjsip_endpoint(number_with_plus, "red-trunk")
        expected = f"PJSIP/+{digits}@red-trunk"
        assert result == expected, (
            f"build_pjsip_endpoint({number_with_plus!r}, 'red-trunk') "
            f"returned {result!r}, expected {expected!r}"
        )

        # Test without '+' prefix — should pass through as-is
        result_no_plus = build_pjsip_endpoint(digits, "red-trunk")
        expected_no_plus = f"PJSIP/{digits}@red-trunk"
        assert result_no_plus == expected_no_plus, (
            f"build_pjsip_endpoint({digits!r}, 'red-trunk') "
            f"returned {result_no_plus!r}, expected {expected_no_plus!r}"
        )

    @given(digits=phone_digits)
    @settings(max_examples=50)
    def test_red_trunk_caller_id_keeps_plus(self, digits: str) -> None:
        """For all generated caller IDs, format_trunk_caller_id on red-trunk
        SHALL keep the '+' prefix.

        **Validates: Requirements 3.2**
        """
        caller_id_with_plus = f"+{digits}"
        result = format_trunk_caller_id(caller_id_with_plus, "red-trunk")
        assert result == caller_id_with_plus, (
            f"format_trunk_caller_id({caller_id_with_plus!r}, 'red-trunk') "
            f"returned {result!r}, expected {caller_id_with_plus!r}"
        )

        # Without '+' prefix, should pass through unchanged
        result_no_plus = format_trunk_caller_id(digits, "red-trunk")
        assert result_no_plus == digits, (
            f"format_trunk_caller_id({digits!r}, 'red-trunk') "
            f"returned {result_no_plus!r}, expected {digits!r}"
        )


class TestDtmfConfigPreservation:
    """Test that red-trunk and black-trunk DTMF configuration is preserved."""

    def test_red_and_black_trunk_dtmf_mode_is_rfc4733(self) -> None:
        """Parse pjsip.conf and assert red-trunk and black-trunk both have
        dtmf_mode=rfc4733.

        **Validates: Requirements 3.4**
        """
        conf_path = Path(__file__).resolve().parent.parent / "pjsip.conf"
        assert conf_path.exists(), f"pjsip.conf not found at {conf_path}"

        text = conf_path.read_text(encoding="utf-8")

        # Parse sections and extract dtmf_mode for each trunk
        dtmf_modes: dict[str, str | None] = {
            "red-trunk": None,
            "black-trunk": None,
        }
        current_section: str | None = None

        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                current_section = stripped[1:-1]
                continue
            if current_section in dtmf_modes and stripped.startswith("dtmf_mode="):
                dtmf_modes[current_section] = stripped.split("=", 1)[1].strip()

        for trunk, mode in dtmf_modes.items():
            assert mode is not None, (
                f"dtmf_mode not found in [{trunk}] section of pjsip.conf"
            )
            assert mode == "rfc4733", (
                f"{trunk} dtmf_mode is {mode!r}, expected 'rfc4733'"
            )
