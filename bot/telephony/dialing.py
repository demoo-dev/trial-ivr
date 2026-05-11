"""Dial-string helpers for provider-specific trunk formatting."""

from __future__ import annotations


TRUNK_DIAL_PREFIXES: dict[str, str] = {}

TRUNKS_WITHOUT_PLUS: set[str] = {
    "black-trunk",
    "gold-trunk",
}

# Trunks that require stripping the country code (e.g. +1 -> 10-digit)
TRUNKS_STRIP_COUNTRY_CODE: set[str] = {
    "black-trunk",
}

# Trunks that require 11-digit format (1 + 10-digit US number).
# If a 10-digit number is received, '1' is prepended automatically.
TRUNKS_REQUIRE_COUNTRY_CODE: set[str] = set()


def _normalize_us_number(number: str) -> str:
    """Ensure a US number is in 11-digit format (1 + 10 digits).

    Handles inputs like '+16265095978', '16265095978', or '6265095978'.
    """
    number = number.lstrip("+")
    if len(number) == 10 and number[0] in "2345678":
        # 10-digit US number — prepend country code
        number = f"1{number}"
    return number


def format_trunk_number(number: str, trunk: str) -> str:
    """Return the provider-facing dialed number for a trunk.

    For trunks in TRUNKS_REQUIRE_COUNTRY_CODE, the number is normalized
    to 11-digit US format (e.g. '3053173432' -> '13053173432',
    '+16265095978' -> '16265095978').

    For trunks in TRUNKS_STRIP_COUNTRY_CODE, the leading '+' and
    country code '1' are removed so that only the 10-digit national
    number remains (e.g. '+16265095978' -> '6265095978').

    For trunks in TRUNKS_WITHOUT_PLUS (but not the above), only the
    leading '+' is stripped.
    """
    if trunk in TRUNKS_REQUIRE_COUNTRY_CODE:
        number = _normalize_us_number(number)
    elif trunk in TRUNKS_STRIP_COUNTRY_CODE:
        number = number.lstrip("+")
        if number.startswith("1") and len(number) == 11:
            number = number[1:]
    elif trunk in TRUNKS_WITHOUT_PLUS:
        number = number.lstrip("+")

    prefix = TRUNK_DIAL_PREFIXES.get(trunk, "")
    if not prefix:
        return number

    return f"{prefix}{number}"


def format_trunk_caller_id(caller_id: str, trunk: str) -> str:
    """Return the provider-facing caller ID for a trunk."""
    if trunk in TRUNKS_REQUIRE_COUNTRY_CODE:
        return _normalize_us_number(caller_id)

    if trunk in TRUNKS_STRIP_COUNTRY_CODE:
        caller_id = caller_id.lstrip("+")
        if caller_id.startswith("1") and len(caller_id) == 11:
            caller_id = caller_id[1:]
        return caller_id

    if trunk in TRUNKS_WITHOUT_PLUS:
        return caller_id.lstrip("+")

    return caller_id


def build_pjsip_endpoint(number: str, trunk: str) -> str:
    """Build a PJSIP endpoint, applying any provider dial prefix."""
    return f"PJSIP/{format_trunk_number(number, trunk)}@{trunk}"
