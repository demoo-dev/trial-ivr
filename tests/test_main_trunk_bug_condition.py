"""Bug condition exploration tests for main-trunk call failure.

These tests encode the EXPECTED (correct) behavior for main-trunk.
They are designed to FAIL on unfixed code, confirming the bug exists.

Bug Condition: main-trunk is NOT in TRUNKS_WITHOUT_PLUS, so the '+' prefix
is retained in dial strings and caller IDs. Additionally, pjsip.conf has
dtmf_mode=auto_info instead of the required rfc4733.

**Validates: Requirements 1.2, 1.3, 2.2, 2.3, 2.4**
"""

from __future__ import annotations

from pathlib import Path

import hypothesis.strategies as st
from hypothesis import given, settings

from bot.telephony.dialing import (
    build_pjsip_endpoint,
    format_trunk_caller_id,
    format_trunk_number,
)

# Strategy: generate phone number digit strings (no '+' prefix)
phone_digits = st.from_regex(r"[1-9][0-9]{9,14}", fullmatch=True)


class TestMainTrunkBugCondition:
    """Property tests that surface the main-trunk plus-prefix bug."""

    @given(digits=phone_digits)
    @settings(max_examples=50)
    def test_dial_string_strips_plus_for_main_trunk(self, digits: str) -> None:
        """For any plus-prefixed phone number, format_trunk_number on main-trunk
        SHALL return the number without the '+' prefix.

        **Validates: Requirements 2.3**
        """
        number = f"+{digits}"
        result = format_trunk_number(number, "main-trunk")
        assert not result.startswith("+"), (
            f"format_trunk_number({number!r}, 'main-trunk') returned {result!r} "
            f"— expected no '+' prefix"
        )

    @given(digits=phone_digits)
    @settings(max_examples=50)
    def test_endpoint_has_no_plus_before_at_for_main_trunk(self, digits: str) -> None:
        """For any plus-prefixed phone number, build_pjsip_endpoint on main-trunk
        SHALL return an endpoint string without '+' before the '@'.

        **Validates: Requirements 2.3**
        """
        number = f"+{digits}"
        result = build_pjsip_endpoint(number, "main-trunk")
        user_part = result.split("@")[0]
        assert "+" not in user_part, (
            f"build_pjsip_endpoint({number!r}, 'main-trunk') returned {result!r} "
            f"— expected no '+' in user part before '@'"
        )

    @given(digits=phone_digits)
    @settings(max_examples=50)
    def test_caller_id_strips_plus_for_main_trunk(self, digits: str) -> None:
        """For any plus-prefixed caller ID, format_trunk_caller_id on main-trunk
        SHALL return the caller ID without the '+' prefix.

        **Validates: Requirements 2.4**
        """
        caller_id = f"+{digits}"
        result = format_trunk_caller_id(caller_id, "main-trunk")
        assert not result.startswith("+"), (
            f"format_trunk_caller_id({caller_id!r}, 'main-trunk') returned {result!r} "
            f"— expected no '+' prefix"
        )

    def test_dtmf_mode_is_rfc4733_for_main_trunk(self) -> None:
        """The main-trunk endpoint in pjsip.conf SHALL have dtmf_mode=rfc4733.

        Current value is auto_info, so this test will fail on unfixed config.

        **Validates: Requirements 1.2, 2.2**
        """
        # Locate pjsip.conf relative to the project root
        conf_path = Path(__file__).resolve().parent.parent / "pjsip.conf"
        assert conf_path.exists(), f"pjsip.conf not found at {conf_path}"

        # Asterisk .conf uses duplicate keys (allow=ulaw, allow=alaw) which
        # configparser rejects. Parse manually instead.
        text = conf_path.read_text(encoding="utf-8")

        # Find the [main-trunk] section and extract dtmf_mode
        in_main_trunk = False
        dtmf_mode = None
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                section = stripped[1:-1]
                in_main_trunk = section == "main-trunk"
                continue
            if in_main_trunk and stripped.startswith("dtmf_mode="):
                dtmf_mode = stripped.split("=", 1)[1].strip()
                break

        assert dtmf_mode is not None, (
            "dtmf_mode not found in [main-trunk] section of pjsip.conf"
        )
        assert dtmf_mode == "rfc4733", (
            f"main-trunk dtmf_mode is {dtmf_mode!r}, expected 'rfc4733'"
        )
