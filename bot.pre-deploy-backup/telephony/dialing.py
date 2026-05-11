"""Dial-string helpers for provider-specific trunk formatting."""

from __future__ import annotations


TRUNK_DIAL_PREFIXES = {
    "black-trunk": "11001",
}

TRUNKS_WITHOUT_PLUS = {
    "black-trunk",
}


def format_trunk_number(number: str, trunk: str) -> str:
    """Return the provider-facing dialed number for a trunk."""
    prefix = TRUNK_DIAL_PREFIXES.get(trunk, "")
    if trunk in TRUNKS_WITHOUT_PLUS:
        number = number.lstrip("+")

    if not prefix:
        return number

    return f"{prefix}{number}"


def format_trunk_caller_id(caller_id: str, trunk: str) -> str:
    """Return the provider-facing caller ID for a trunk."""
    if trunk in TRUNKS_WITHOUT_PLUS:
        return caller_id.lstrip("+")

    return caller_id


def build_pjsip_endpoint(number: str, trunk: str) -> str:
    """Build a PJSIP endpoint, applying any provider dial prefix."""
    return f"PJSIP/{format_trunk_number(number, trunk)}@{trunk}"
