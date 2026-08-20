from __future__ import annotations

import email.header
import logging
from dataclasses import dataclass, field

log = logging.getLogger(__name__)


def decode_subject(raw: bytes | str | None) -> str:
    """Decode RFC 2047 encoded-words and return as a lowercase string."""
    if not raw:
        return ""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    parts = email.header.decode_header(raw)
    result: list[str] = []
    for part, charset in parts:
        if isinstance(part, bytes):
            result.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            result.append(part)
    return "".join(result).lower()


def extract_addresses(addr_list) -> list[str]:
    """Safely convert an IMAP address list to lowercase strings.

    Skips entries with None fields (IMAP group syntax RFC 2822 par. 3.4).
    """
    if not addr_list:
        return []
    result = []
    for addr in addr_list:
        if addr.mailbox is None or addr.host is None:
            continue
        try:
            result.append(f"{addr.mailbox.decode()}@{addr.host.decode()}".lower())
        except (UnicodeDecodeError, AttributeError):
            continue
    return result


def extract_display_names(addr_list) -> list[str]:
    """IMAP address list: decode display names (RFC 2047) and return as lowercase."""
    if not addr_list:
        return []
    result = []
    for addr in addr_list:
        if not addr.name:
            continue
        try:
            raw = addr.name.decode("utf-8", errors="replace") if isinstance(addr.name, bytes) else str(addr.name)
            parts = email.header.decode_header(raw)
            decoded = []
            for part, charset in parts:
                if isinstance(part, bytes):
                    decoded.append(part.decode(charset or "utf-8", errors="replace"))
                else:
                    decoded.append(part)
            result.append("".join(decoded).lower())
        except (UnicodeDecodeError, AttributeError):
            continue
    return result


@dataclass
class Rule:
    name: str
    target_folder: str = ""
    from_contains: list[str] = field(default_factory=list)
    from_name_contains: list[str] = field(default_factory=list)
    subject_contains: list[str] = field(default_factory=list)
    to_contains: list[str] = field(default_factory=list)
    mark_seen: bool = False
    ai_description: str = ""
    skip: bool = False

    def matches(self, envelope) -> bool:
        from_addrs = extract_addresses(envelope.from_)
        from_names = extract_display_names(envelope.from_)
        subject = decode_subject(envelope.subject)
        to_addrs = extract_addresses(envelope.to)

        if self.from_contains and not any(
            any(s.lower() in f for f in from_addrs) for s in self.from_contains
        ):
            return False
        if self.from_name_contains and not any(
            any(s.lower() in n for n in from_names) for s in self.from_name_contains
        ):
            return False
        if self.subject_contains and not any(
            s.lower() in subject for s in self.subject_contains
        ):
            return False
        if self.to_contains and not any(
            any(s.lower() in t for t in to_addrs) for s in self.to_contains
        ):
            return False

        if not (self.from_contains or self.from_name_contains or self.subject_contains or self.to_contains):
            return False

        return True
