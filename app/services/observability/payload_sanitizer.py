"""Best-effort free-text sanitizer, only for opt-in local debugging.

Not a DLP engine; unrecognized sensitive data may remain. Never accept whole
HTTP bodies, headers, provider prompts/responses, or authentication payloads.
"""
from dataclasses import dataclass
import re
import unicodedata

WITHHELD = "[WITHHELD: potentially sensitive content]"
OMITTED = "[WITHHELD: input exceeds inspection limit]"
MAX_INSPECT_CHARS = 24_000

# Withhold the entire field if likely credentials are present. Avoid trying
# to infer the exact end of a password, private key or pasted header.
SECRET_HINT = re.compile(
    r"(?i)(?:-----\s*BEGIN\b|\b(?:bearer|basic)\s+[A-Za-z0-9+/=_-]{8,}"
    r"|\b(?:password|passwd|passphrase|pwd|secret|api[ _-]?key|access[ _-]?token"
    r"|refresh[ _-]?token|authorization|cookie|session[ _-]?id|otp|pin|cvv"
    r"|private[ _-]?key|client[ _-]?secret|credential|token)\s*[\"']?\s*[:=]"
    r"|\b(?:my|the)\s+(?:password|passwd|passphrase|pwd|secret|otp|pin|cvv|api[ _-]?key|(?:access|refresh)[ _-]?token|token)\s+(?:is|was)\b"
    r"|\b(?:password|passwd|passphrase|pwd|secret|api[ _-]?key|(?:access|refresh)[ _-]?token|otp|pin|cvv)\s+(?:is|was)\b"
    r"|\b(?:eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)"
    r"|\b(?:sk-[A-Za-z0-9_-]{12,}|gsk_[A-Za-z0-9_-]{12,}|AIza[A-Za-z0-9_-]{20,}"
    r"|AKIA[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{15,}|github_pat_[A-Za-z0-9_]{15,}))"
)
PATTERNS = (
    (re.compile(r"(?i)\b(?:https?://|ftp://|www\.)[^\s<>]+"), "[URL]"),
    (re.compile(r"(?i)(?<![\w.+%'-])[\w.+%'-]{1,128}@[\w.-]{1,253}\.[a-z]{2,24}"), "[EMAIL]"),
    (re.compile(r"(?<![\w])(?:\d{1,3}\.){3}\d{1,3}(?![\w])"), "[IP]"),
    # Broad on purpose; may mask dates/IDs too. Does not claim perfect PII detection.
    (re.compile(r"(?<!\w)\+?\d(?:[ \t().-]*\d){6,}(?!\w)"), "[NUMBER]"),
    (re.compile(r"(?<![A-Za-z0-9_])[A-Za-z0-9_+/=-]{32,}(?![A-Za-z0-9_])"), "[OPAQUE]"),
)


@dataclass(frozen=True)
class SanitizedText:
    text: str | None
    redacted: bool = False
    truncated: bool = False


def sanitize_text(value: str | None, *, max_chars: int = 2000) -> SanitizedText:
    if not 1 <= max_chars <= 4000:
        raise ValueError("Invalid payload character limit")
    if value is None:
        return SanitizedText(None)
    if not isinstance(value, str):
        raise TypeError("Only text fields are supported")
    if len(value) > MAX_INSPECT_CHARS:
        return SanitizedText(OMITTED, redacted=True)
    # Remove control/format characters before inspection. Keep newline/tab
    # as spaces, so record framing remains single-line via JSON serialization.
    normalized = unicodedata.normalize("NFKC", value)
    normalized = "".join(" " if c in "\t\r\n" else c
                         for c in normalized if c in "\t\r\n" or
                         unicodedata.category(c)[0] != "C")
    if len(normalized) > MAX_INSPECT_CHARS:
        return SanitizedText(OMITTED, redacted=True)
    if SECRET_HINT.search(normalized):
        return SanitizedText(WITHHELD, redacted=True)
    redacted = normalized != value
    for pattern, replacement in PATTERNS:
        normalized, count = pattern.subn(replacement, normalized)
        redacted = redacted or count > 0
    # Inspect and redact before truncating, not the reverse.
    return SanitizedText(normalized[:max_chars], redacted, len(normalized) > max_chars)
