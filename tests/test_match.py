"""TST-01: Tests for decode_subject, extract_addresses, and Rule.matches.

Coverage per PLAN.md:
- decode_subject: None, empty string, ASCII, bytes, RFC 2047 B/Q encoding
- extract_addresses: None, empty tuple, normal address, group syntax, None host
- Rule.matches: from/subject/to, AND logic, empty rule, no-match, case, RFC 2047
"""
from __future__ import annotations

import pytest
from imapclient.response_types import Address

from imap_dispatcher.match import Rule, decode_subject, extract_addresses


# ---------------------------------------------------------------------------
# decode_subject
# ---------------------------------------------------------------------------


class TestDecodeSubject:
    def test_none_input_returns_empty_string(self):
        assert decode_subject(None) == ""

    def test_empty_string_returns_empty_string(self):
        assert decode_subject("") == ""

    def test_plain_ascii_lowercased(self):
        assert decode_subject("Test Subject") == "test subject"

    def test_bytes_input_lowercased(self):
        assert decode_subject(b"Test") == "test"

    def test_rfc2047_b_encoding_utf8(self):
        # "=?utf-8?B?w5xiZXJ3ZWlzdW5n?=" decodes to "Überweisung" (U+00DC)
        # decode_subject lowercased: "überweisung"
        encoded = "=?utf-8?B?w5xiZXJ3ZWlzdW5n?="
        result = decode_subject(encoded)
        assert result == "überweisung"

    def test_rfc2047_b_encoding_contains_ueberweisung(self):
        # Direct test: b"Ueberweisung" base64 = "VWViZXJ3ZWlzdW5n"
        encoded = "=?utf-8?B?VWViZXJ3ZWlzdW5n?="
        result = decode_subject(encoded)
        assert result == "ueberweisung"

    def test_rfc2047_q_encoding_iso8859(self):
        # "=?iso-8859-1?Q?Ihre_Rechnung_Nr=2E_123?=" -> "ihre rechnung nr. 123"
        encoded = "=?iso-8859-1?Q?Ihre_Rechnung_Nr=2E_123?="
        result = decode_subject(encoded)
        assert result == "ihre rechnung nr. 123"


# ---------------------------------------------------------------------------
# extract_addresses
# ---------------------------------------------------------------------------


class TestExtractAddresses:
    def test_none_input_returns_empty_list(self):
        assert extract_addresses(None) == []

    def test_empty_tuple_returns_empty_list(self):
        assert extract_addresses(()) == []

    def test_normal_address_parsed(self):
        addr = Address(name=None, route=None, mailbox=b"user", host=b"example.com")
        result = extract_addresses((addr,))
        assert result == ["user@example.com"]

    def test_group_syntax_none_mailbox_skipped(self):
        # RFC 2822 group syntax: mailbox=None marks group start/end
        addr = Address(name=None, route=None, mailbox=None, host=b"example.com")
        assert extract_addresses((addr,)) == []

    def test_none_host_skipped(self):
        addr = Address(name=None, route=None, mailbox=b"user", host=None)
        assert extract_addresses((addr,)) == []

    def test_result_is_lowercase(self):
        addr = Address(name=None, route=None, mailbox=b"User", host=b"EXAMPLE.COM")
        result = extract_addresses((addr,))
        assert result == ["user@example.com"]


# ---------------------------------------------------------------------------
# Rule.matches
# ---------------------------------------------------------------------------


class TestRuleMatches:
    def test_from_contains_match(self, make_envelope):
        rule = Rule(
            name="Newsletter",
            target_folder="INBOX.Newsletter",
            from_contains=["newsletter@"],
        )
        env = make_envelope(from_="newsletter@example.com")
        assert rule.matches(env) is True

    def test_from_contains_no_match(self, make_envelope):
        rule = Rule(
            name="Newsletter",
            target_folder="INBOX.Newsletter",
            from_contains=["xyz@"],
        )
        env = make_envelope(from_="user@example.com")
        assert rule.matches(env) is False

    def test_subject_contains_match(self, make_envelope):
        rule = Rule(
            name="Rechnungen",
            target_folder="INBOX.Rechnungen",
            subject_contains=["rechnung"],
        )
        env = make_envelope(subject="Ihre Rechnung")
        assert rule.matches(env) is True

    def test_to_contains_match(self, make_envelope):
        rule = Rule(
            name="Team",
            target_folder="INBOX.Team",
            to_contains=["team@"],
        )
        env = make_envelope(to="team@example.com")
        assert rule.matches(env) is True

    def test_empty_rule_no_criteria_returns_false(self, make_envelope):
        rule = Rule(name="Leer", target_folder="INBOX.Leer")
        env = make_envelope()
        assert rule.matches(env) is False

    def test_case_insensitive_from_contains(self, make_envelope):
        rule = Rule(
            name="Newsletter",
            target_folder="INBOX.Newsletter",
            from_contains=["Newsletter@"],
        )
        env = make_envelope(from_="newsletter@example.com")
        assert rule.matches(env) is True

    def test_rfc2047_subject_matching(self, make_envelope):
        # "=?utf-8?B?VWViZXJ3ZWlzdW5n?=" -> "ueberweisung"
        rule = Rule(
            name="Ueberweisungen",
            target_folder="INBOX.Ueberweisungen",
            subject_contains=["ueberweisung"],
        )
        encoded_subject = b"=?utf-8?B?VWViZXJ3ZWlzdW5n?="
        env = make_envelope(subject=encoded_subject)
        assert rule.matches(env) is True

    def test_multi_criteria_and_both_match(self, make_envelope):
        rule = Rule(
            name="Newsletter-Rechnungen",
            target_folder="INBOX.Newsletter",
            from_contains=["newsletter@"],
            subject_contains=["rechnung"],
        )
        env = make_envelope(
            from_="newsletter@example.com",
            subject="Ihre Rechnung",
        )
        assert rule.matches(env) is True

    def test_multi_criteria_and_one_fails(self, make_envelope):
        rule = Rule(
            name="Newsletter-Rechnungen",
            target_folder="INBOX.Newsletter",
            from_contains=["newsletter@"],
            subject_contains=["rechnung"],
        )
        env = make_envelope(
            from_="other@example.com",
            subject="Ihre Rechnung",
        )
        assert rule.matches(env) is False

    def test_from_none_with_from_contains_returns_false(self, make_envelope):
        rule = Rule(
            name="Test",
            target_folder="INBOX.Test",
            from_contains=["x"],
        )
        env = make_envelope(from_=None)
        assert rule.matches(env) is False

    def test_subject_contains_invoice(self, make_envelope):
        rule = Rule(
            name="Rechnungen",
            target_folder="INBOX.Rechnungen",
            subject_contains=["invoice"],
        )
        env = make_envelope(subject="Your Invoice #123")
        assert rule.matches(env) is True

    def test_multiple_from_contains_any_matches(self, make_envelope):
        # Newsletter rule from config.example.yaml: from_contains = ["newsletter@", "noreply@"]
        rule = Rule(
            name="Newsletter",
            target_folder="INBOX.Newsletter",
            from_contains=["newsletter@", "noreply@"],
        )
        env = make_envelope(from_="noreply@example.com")
        assert rule.matches(env) is True

    def test_github_notifications_match(self, make_envelope):
        rule = Rule(
            name="GitHub Notifications",
            target_folder="INBOX.GitHub",
            from_contains=["notifications@github.com"],
        )
        env = make_envelope(from_="notifications@github.com")
        assert rule.matches(env) is True
