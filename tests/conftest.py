from __future__ import annotations

import pytest
from imapclient.response_types import Address, Envelope

from imap_dispatcher.config import Config


def _addr(email_str: str) -> Address:
    """Helper: convert an e-mail string into an Address namedtuple."""
    user, host = email_str.split("@", 1)
    return Address(name=None, route=None, mailbox=user.encode(), host=host.encode())


@pytest.fixture
def make_envelope():
    """Factory fixture for imapclient Envelope namedtuples (D-03, D-04).

    Signature: make_envelope(from_="user@example.com", subject="Test", to="dest@example.com")
    """

    def _factory(
        from_: str | None = "user@example.com",
        subject: str | bytes | None = "Test",
        to: str | None = "dest@example.com",
        message_id: bytes | None = None,
    ) -> Envelope:
        from_addr = (_addr(from_),) if from_ is not None else None
        to_addr = (_addr(to),) if to is not None else None
        if isinstance(subject, str):
            subject_bytes: bytes | None = subject.encode()
        else:
            subject_bytes = subject  # already bytes or None

        return Envelope(
            date=None,
            subject=subject_bytes,
            from_=from_addr,
            sender=from_addr,
            reply_to=from_addr,
            to=to_addr,
            cc=None,
            bcc=None,
            in_reply_to=None,
            message_id=message_id,
        )

    return _factory


def make_config(**overrides) -> Config:
    """Helper function (not a fixture) for the Config dataclass with defaults."""
    defaults = {
        "host": "imap.example.com",
        "username": "test@example.com",
        "password": "secret",
        "inbox": "INBOX",
        "state_file": "state.json",
        "log_file": "",
        "rules": [],
    }
    defaults.update(overrides)
    return Config(**defaults)
