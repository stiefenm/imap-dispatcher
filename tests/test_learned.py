"""Tests for learned.py — auto-whitelist / self-learning (LRN-01, LRN-03, LRN-04)."""

from __future__ import annotations

from textwrap import dedent

import yaml

from imap_dispatcher.learned import (
    LearnedEntry,
    format_review,
    learn_sender,
    load_learned,
    merge_into_rules,
    save_learned,
)
from imap_dispatcher.match import Rule


def test_learn_sender_happy_path(tmp_path):
    rule = Rule(name="Logistik", target_folder="INBOX.Logistik", from_contains=[])
    path = tmp_path / "learned.yaml"

    learn_sender(path, rule, "tracking@zalando.de", dry_run=False)

    assert path.exists()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert len(data) == 1
    assert data[0]["rule_name"] == "Logistik"
    assert data[0]["from_addr"] == "tracking@zalando.de"
    assert "learned_at" in data[0]
    assert "tracking@zalando.de" in rule.from_contains


def test_load_and_merge_into_rules(tmp_path):
    path = tmp_path / "learned.yaml"
    path.write_text(
        dedent("""\
            - rule_name: "Logistik"
              from_addr: "tracking@zalando.de"
              learned_at: "2026-07-04T15:30:00"
            - rule_name: "Logistik"
              from_addr: "noreply@dhl.de"
              learned_at: "2026-07-04T16:00:00"
        """),
        encoding="utf-8",
    )
    rule = Rule(name="Logistik", target_folder="INBOX.Logistik", from_contains=[])

    entries = load_learned(path)
    count = merge_into_rules([rule], entries)

    assert count == 2
    assert "tracking@zalando.de" in rule.from_contains
    assert "noreply@dhl.de" in rule.from_contains


def test_learn_sender_empty_addr_rejected(tmp_path):
    rule = Rule(name="Logistik", target_folder="INBOX.Logistik", from_contains=[])
    path = tmp_path / "learned.yaml"

    learn_sender(path, rule, "", dry_run=False)

    assert not path.exists()
    assert rule.from_contains == []


def test_learn_sender_dedup(tmp_path):
    rule = Rule(
        name="Logistik",
        target_folder="INBOX.Logistik",
        from_contains=["tracking@zalando.de"],
    )
    path = tmp_path / "learned.yaml"

    learn_sender(path, rule, "tracking@zalando.de", dry_run=False)

    assert not path.exists()
    assert rule.from_contains == ["tracking@zalando.de"]


def test_learn_sender_dry_run_no_write(tmp_path):
    rule = Rule(name="Logistik", target_folder="INBOX.Logistik", from_contains=[])
    path = tmp_path / "learned.yaml"

    learn_sender(path, rule, "tracking@zalando.de", dry_run=True)

    assert not path.exists()
    assert rule.from_contains == []


def test_format_review():
    entries = [
        LearnedEntry(
            rule_name="Logistik",
            from_addr="tracking@zalando.de",
            learned_at="2026-07-04T15:30:00",
        ),
        LearnedEntry(
            rule_name="Finanzen",
            from_addr="info@bank.de",
            learned_at="2026-07-05T09:00:00",
        ),
    ]
    rules = [
        Rule(name="Logistik", target_folder="INBOX.Logistik"),
        Rule(name="Finanzen", target_folder="INBOX.Finanzen"),
    ]

    output = format_review(entries, rules)

    assert "tracking@zalando.de" in output
    assert "info@bank.de" in output
    assert "Logistik" in output
    assert "Finanzen" in output
    assert "2026-07-04" in output
    assert "2026-07-05" in output


def test_learned_entry_is_skip_field(tmp_path):
    path = tmp_path / "learned.yaml"
    entries = [
        LearnedEntry(
            rule_name="NONE (Skip)",
            from_addr="skip@example.com",
            learned_at="2026-07-05T10:00:00",
            is_skip=True,
            corrected_from_rule="Logistik",
        )
    ]

    save_learned(path, entries)
    loaded = load_learned(path)

    assert len(loaded) == 1
    assert loaded[0].is_skip is True
    assert loaded[0].corrected_from_rule == "Logistik"


def test_merge_into_rules_skip_entries():
    rules = [Rule(name="Logistik", target_folder="INBOX.Logistik", from_contains=[])]
    entries = [
        LearnedEntry(
            rule_name="Logistik",
            from_addr="skip@example.com",
            learned_at="2026-01-01",
            is_skip=True,
        )
    ]
    skip_rules: list[Rule] = []

    count = merge_into_rules(rules, entries, skip_rules=skip_rules)

    assert count == 1
    assert len(skip_rules) == 1
    assert "skip@example.com" in skip_rules[0].from_contains
    assert rules[0].from_contains == []


def test_format_review_correction_history():
    entries = [
        LearnedEntry(
            rule_name="Rechnungen",
            from_addr="tracking@zalando.de",
            learned_at="2026-07-05T10:00:00",
            corrected_from_rule="Logistik",
        )
    ]
    rules = [
        Rule(name="Rechnungen", target_folder="INBOX.Rechnungen"),
    ]

    output = format_review(entries, rules)

    assert "corrected from" in output
    assert "Logistik" in output


class TestLearnedEdgeCases:
    """Edge-case and hardening tests (Task 3)."""

    def test_learn_sender_appends_to_existing_file(self, tmp_path):
        rule = Rule(name="Logistik", target_folder="INBOX.Logistik", from_contains=[])
        path = tmp_path / "learned.yaml"

        learn_sender(path, rule, "tracking@zalando.de", dry_run=False)
        learn_sender(path, rule, "noreply@dhl.de", dry_run=False)

        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert len(data) == 2
        addrs = {entry["from_addr"] for entry in data}
        assert addrs == {"tracking@zalando.de", "noreply@dhl.de"}

    def test_learn_sender_different_rules(self, tmp_path):
        rule_a = Rule(name="Logistik", target_folder="INBOX.Logistik", from_contains=[])
        rule_b = Rule(name="Finanzen", target_folder="INBOX.Finanzen", from_contains=[])
        path = tmp_path / "learned.yaml"

        learn_sender(path, rule_a, "tracking@zalando.de", dry_run=False)
        learn_sender(path, rule_b, "info@bank.de", dry_run=False)

        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert len(data) == 2
        by_addr = {entry["from_addr"]: entry["rule_name"] for entry in data}
        assert by_addr["tracking@zalando.de"] == "Logistik"
        assert by_addr["info@bank.de"] == "Finanzen"

    def test_save_preserves_permissions(self, tmp_path):
        path = tmp_path / "learned.yaml"
        entries = [
            LearnedEntry(
                rule_name="Logistik",
                from_addr="tracking@zalando.de",
                learned_at="2026-07-04T15:30:00",
            )
        ]

        save_learned(path, entries)

        mode = path.stat().st_mode & 0o777
        assert mode == 0o600

    def test_load_learned_corrupt_yaml(self, tmp_path):
        path = tmp_path / "learned.yaml"
        path.write_text("not: valid: yaml: [", encoding="utf-8")

        entries = load_learned(path)

        assert entries == []

    def test_load_learned_missing_file(self, tmp_path):
        path = tmp_path / "does-not-exist.yaml"

        entries = load_learned(path)

        assert entries == []

    def test_merge_into_rules_unknown_rule(self):
        rule = Rule(name="Logistik", target_folder="INBOX.Logistik", from_contains=[])
        entries = [
            LearnedEntry(
                rule_name="UnbekannteRegel",
                from_addr="tracking@zalando.de",
                learned_at="2026-07-04T15:30:00",
            )
        ]

        count = merge_into_rules([rule], entries)

        assert count == 0
        assert rule.from_contains == []

    def test_learn_sender_logs_mutation(self, tmp_path, caplog):
        rule = Rule(name="Logistik", target_folder="INBOX.Logistik", from_contains=[])
        path = tmp_path / "learned.yaml"

        with caplog.at_level("INFO"):
            learn_sender(path, rule, "tracking@zalando.de", dry_run=False)

        assert "[AI]" in caplog.text
        assert "learned" in caplog.text

    def test_learn_sender_dry_run_logs(self, tmp_path, caplog):
        rule = Rule(name="Logistik", target_folder="INBOX.Logistik", from_contains=[])
        path = tmp_path / "learned.yaml"

        with caplog.at_level("INFO"):
            learn_sender(path, rule, "tracking@zalando.de", dry_run=True)

        assert "[DRY-RUN]" in caplog.text
        assert "[AI]" in caplog.text

    def test_load_learned_old_format_compat(self, tmp_path):
        """Phase-7 format without is_skip/corrected_from_rule loads with defaults (Pitfall 3)."""
        path = tmp_path / "learned.yaml"
        path.write_text(
            dedent("""\
                - rule_name: "Logistik"
                  from_addr: "tracking@zalando.de"
                  learned_at: "2026-07-04T15:30:00"
            """),
            encoding="utf-8",
        )

        entries = load_learned(path)

        assert len(entries) == 1
        assert entries[0].is_skip is False
        assert entries[0].corrected_from_rule == ""
