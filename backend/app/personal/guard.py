"""Credential and payment-data guards (Credential Lock Protocol FR-6.x, payment rules P-7..P-16).

The phone never sends credentials or card data on purpose; these guards are the second line: whatever text reaches the
agent service (user messages, page snapshots, tool arguments) is scrubbed before it is stored, logged or sent to a model.
"""
from __future__ import annotations

import re
from typing import Any

_DIGIT_RUN = re.compile(r"(?<![\d.])(?:\d[ -]?){12,18}\d(?![\d.])")
_CVV = re.compile(r"\b(cvv2?|cvc2?|cid|security code)\b\s*[:=#-]?\s*\d{3,4}\b", re.I)
_EXPIRY = re.compile(r"\b(exp(?:iry|iration)?(?: date)?)\b\s*[:=#-]?\s*(0[1-9]|1[0-2])\s*/\s*(\d{2}|\d{4})\b", re.I)
_OTP = re.compile(r"\b(otp|one[- ]time (?:password|code)|verification code|upi pin|m?pin)\b(\s*(?:is|:|=|-)?\s*)\d{4,8}\b",
                  re.I)
_SECRET = re.compile(r"\b(password|passcode|passwd)\b(\s*(?:is|:|=|-)\s*)(\S+)", re.I)

# Argument names that must never appear in a tool call or an audit payload (P-16).
SENSITIVE_KEYS = re.compile(
    r"(^|_)(password|passwd|passcode|pin|mpin|otp|cvv|cvc|card_?number|card_?no|pan|expiry|exp_?month|exp_?year|"
    r"cardholder|upi_?pin|vpa_?pin|secret|token)($|_)",
    re.I,
)


def luhn_ok(digits: str) -> bool:
    if not 13 <= len(digits) <= 19 or not digits.isdigit():
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def find_card_numbers(text: str) -> list[str]:
    out = []
    for m in _DIGIT_RUN.finditer(text or ""):
        digits = re.sub(r"\D", "", m.group(0))
        if luhn_ok(digits):
            out.append(m.group(0))
    return out


def redact(text: str) -> tuple[str, list[str]]:
    """Scrub card numbers, CVV/expiry, OTPs/PINs and spoken passwords. Returns (clean text, kinds removed)."""
    if not text:
        return text, []
    kinds: list[str] = []

    def card(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if luhn_ok(digits):
            kinds.append("card_number")
            return "[card number removed]"
        return m.group(0)

    out = _DIGIT_RUN.sub(card, text)
    for rx, kind, repl in (
        (_CVV, "cvv", lambda m: f"{m.group(1)} [removed]"),
        (_EXPIRY, "card_expiry", lambda m: f"{m.group(1)} [removed]"),
        (_OTP, "otp", lambda m: f"{m.group(1)}{m.group(2)}[removed]"),
        (_SECRET, "password", lambda m: f"{m.group(1)}{m.group(2)}[removed]"),
    ):
        out, n = rx.subn(repl, out)
        if n:
            kinds.append(kind)
    return out, sorted(set(kinds))


def scrub(value: Any, _depth: int = 0) -> Any:
    """Recursively redact strings and drop sensitive keys from a JSON-like value."""
    if _depth > 8:
        return None
    if isinstance(value, str):
        return redact(value)[0]
    if isinstance(value, list):
        return [scrub(v, _depth + 1) for v in value[:500]]
    if isinstance(value, dict):
        return {k: ("[removed]" if SENSITIVE_KEYS.search(str(k)) else scrub(v, _depth + 1)) for k, v in value.items()}
    return value


def sensitive_keys(value: Any, _depth: int = 0) -> list[str]:
    """Keys in a JSON-like value that look like credential or payment fields."""
    if _depth > 8:
        return []
    found: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            if SENSITIVE_KEYS.search(str(k)):
                found.append(str(k))
            found += sensitive_keys(v, _depth + 1)
    elif isinstance(value, list):
        for v in value[:200]:
            found += sensitive_keys(v, _depth + 1)
    return found
