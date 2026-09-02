"""Tests for feedback.py — feedback loop / correction detection (FBK-01..FBK-04)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from textwrap import dedent
from unittest.mock import MagicMock

from imapclient import IMAPClient

from imap_dispatcher.config import load_config
from imap_dispatcher.feedback import (
    TrackedMove,
    load_tracked,
    prune_expired,
    save_tracked,
    scan_for_corrections,
    track_move,
)
from imap_dispatcher.learned import LearnedEntry, load_learned, save_learned
from imap_dispatcher.match import Rule
from tests.conftest import make_config


def test_track_move_happy_path(tmp_path):
    path = tmp_path / "feedback_tracking.json"

    track_move(
        path,
        message_id="<test-1@example.com>",
        rule_name="Logistik",
        from_addr="tracking@zalando.de",
        target_folder="INBOX.Logistik",
        dry_run=False,
    )

    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data) == 1
    entry = data[0]
    assert entry["message_id"] == "<test-1@example.com>"
    assert entry["rule_name"] == "Logistik"
    assert entry["from_addr"] == "tracking@zalando.de"
    assert entry["target_folder"] == "INBOX.Logistik"
    assert "moved_at" in entry

    mode = path.stat().st_mode & 0o777
    assert mode == 0o600


def test_load_save_roundtrip(tmp_path):
    path = tmp_path / "feedback_tracking.json"
    entries = [
        TrackedMove(
            message_id="<a@example.com>",
            rule_name="Logistik",
            from_addr="a@zalando.de",
            target_folder="INBOX.Logistik",
            moved_at="2026-07-01T10:00:00",
        ),
        TrackedMove(
            message_id="<b@example.com>",
            rule_name="Rechnungen",
            from_addr="b@bank.de",
            target_folder="INBOX.Rechnungen",
            moved_at="2026-07-02T11:00:00",
        ),
    ]

    save_tracked(path, entries)
    loaded = load_tracked(path)

    assert len(loaded) == 2
    for original, restored in zip(entries, loaded):
        assert original.message_id == restored.message_id
        assert original.rule_name == restored.rule_name
        assert original.from_addr == restored.from_addr
        assert original.target_folder == restored.target_folder
        assert original.moved_at == restored.moved_at


def test_prune_expired_removes_old():
    now = datetime(2026, 7, 5, 12, 0, 0)
    old_entry = TrackedMove(
        message_id="<old@example.com>",
        rule_name="Logistik",
        from_addr="old@zalando.de",
        target_folder="INBOX.Logistik",
        moved_at=(now - timedelta(days=10)).isoformat(timespec="seconds"),
    )
    mid_entry = TrackedMove(
        message_id="<mid@example.com>",
        rule_name="Logistik",
        from_addr="mid@zalando.de",
        target_folder="INBOX.Logistik",
        moved_at=(now - timedelta(days=3)).isoformat(timespec="seconds"),
    )
    recent_entry = TrackedMove(
        message_id="<recent@example.com>",
        rule_name="Logistik",
        from_addr="recent@zalando.de",
        target_folder="INBOX.Logistik",
        moved_at=now.isoformat(timespec="seconds"),
    )

    result = prune_expired([old_entry, mid_entry, recent_entry], now=now)

    assert len(result) == 2
    surviving_ids = {e.message_id for e in result}
    assert surviving_ids == {"<mid@example.com>", "<recent@example.com>"}


def test_scan_detects_umlernen(tmp_path):
    """Message is missing from target folder, found in another rule folder -> relearn."""
    learned_path = tmp_path / "learned.yaml"
    tracking_path = tmp_path / "feedback_tracking.json"

    save_learned(
        learned_path,
        [
            LearnedEntry(
                rule_name="Logistik",
                from_addr="tracking@zalando.de",
                learned_at="2026-07-01T10:00:00",
            ),
        ],
    )
    save_tracked(
        tracking_path,
        [
            TrackedMove(
                message_id="<test-1@example.com>",
                rule_name="Logistik",
                from_addr="tracking@zalando.de",
                target_folder="INBOX.Logistik",
                moved_at=datetime.now().isoformat(timespec="seconds"),
            ),
        ],
    )

    state = {"folder": None}

    def select_folder_side_effect(folder):
        state["folder"] = folder
        return {b"UIDVALIDITY": 42}

    client = MagicMock(spec=IMAPClient)
    client.select_folder.side_effect = select_folder_side_effect

    def search_side_effect(criteria):
        if criteria[0] == "SINCE":
            return []  # Message not in target folder (batched presence check)
        if criteria[0] == "HEADER":
            return [999] if state["folder"] == "INBOX.Rechnungen" else []
        return []

    client.search.side_effect = search_side_effect
    client.fetch.return_value = {}

    rules = [
        Rule(name="Logistik", target_folder="INBOX.Logistik"),
        Rule(name="Rechnungen", target_folder="INBOX.Rechnungen"),
    ]
    config = make_config(rules=rules)
    existing_folders = {"INBOX", "INBOX.Logistik", "INBOX.Rechnungen"}

    scan_for_corrections(
        client, config, tracking_path, learned_path, existing_folders, dry_run=False
    )

    entries = load_learned(learned_path)
    assert len(entries) == 1
    assert entries[0].rule_name == "Rechnungen"
    assert entries[0].corrected_from_rule == "Logistik"


def test_scan_no_false_positive(tmp_path):
    """Message is still in target folder -> no change to learned.yaml (FBK-04)."""
    learned_path = tmp_path / "learned.yaml"
    tracking_path = tmp_path / "feedback_tracking.json"

    save_learned(
        learned_path,
        [
            LearnedEntry(
                rule_name="Logistik",
                from_addr="tracking@zalando.de",
                learned_at="2026-07-01T10:00:00",
            ),
        ],
    )
    save_tracked(
        tracking_path,
        [
            TrackedMove(
                message_id="<test-1@example.com>",
                rule_name="Logistik",
                from_addr="tracking@zalando.de",
                target_folder="INBOX.Logistik",
                moved_at=datetime.now().isoformat(timespec="seconds"),
            ),
        ],
    )

    client = MagicMock(spec=IMAPClient)
    client.select_folder.return_value = {b"UIDVALIDITY": 42}
    envelope = MagicMock()
    envelope.message_id = b"<test-1@example.com>"

    def search_side_effect(criteria):
        if criteria[0] == "SINCE":
            return [999]
        return []

    client.search.side_effect = search_side_effect
    client.fetch.return_value = {999: {b"ENVELOPE": envelope}}

    rules = [Rule(name="Logistik", target_folder="INBOX.Logistik")]
    config = make_config(rules=rules)
    existing_folders = {"INBOX", "INBOX.Logistik"}

    scan_for_corrections(
        client, config, tracking_path, learned_path, existing_folders, dry_run=False
    )

    entries = load_learned(learned_path)
    assert len(entries) == 1
    assert entries[0].rule_name == "Logistik"
    assert entries[0].corrected_from_rule == ""


class TestFeedbackEdgeCases:
    """Edge-case and hardening tests (Task 3)."""

    def test_track_move_skips_missing_message_id(self, tmp_path):
        path = tmp_path / "feedback_tracking.json"

        track_move(
            path,
            message_id="",
            rule_name="Logistik",
            from_addr="a@b.de",
            target_folder="INBOX.Logistik",
            dry_run=False,
        )

        assert not path.exists()

    def test_track_move_dry_run_no_write(self, tmp_path, caplog):
        path = tmp_path / "feedback_tracking.json"

        with caplog.at_level("INFO"):
            track_move(
                path,
                message_id="<x@example.com>",
                rule_name="Logistik",
                from_addr="a@b.de",
                target_folder="INBOX.Logistik",
                dry_run=True,
            )

        assert not path.exists()
        assert "[DRY-RUN]" in caplog.text
        assert "[CORRECTION]" in caplog.text

    def test_scan_mail_deleted(self, tmp_path):
        learned_path = tmp_path / "learned.yaml"
        tracking_path = tmp_path / "feedback_tracking.json"

        save_learned(
            learned_path,
            [
                LearnedEntry(
                    rule_name="Logistik",
                    from_addr="tracking@zalando.de",
                    learned_at="2026-07-01T10:00:00",
                ),
            ],
        )
        save_tracked(
            tracking_path,
            [
                TrackedMove(
                    message_id="<gone@example.com>",
                    rule_name="Logistik",
                    from_addr="tracking@zalando.de",
                    target_folder="INBOX.Logistik",
                    moved_at=datetime.now().isoformat(timespec="seconds"),
                ),
            ],
        )

        client = MagicMock(spec=IMAPClient)
        client.select_folder.return_value = {b"UIDVALIDITY": 42}
        client.search.return_value = []  # nirgends mehr gefunden
        client.fetch.return_value = {}

        rules = [Rule(name="Logistik", target_folder="INBOX.Logistik")]
        config = make_config(rules=rules)
        existing_folders = {"INBOX", "INBOX.Logistik"}

        scan_for_corrections(
            client, config, tracking_path, learned_path, existing_folders, dry_run=False
        )

        entries = load_learned(learned_path)
        assert len(entries) == 1
        assert entries[0].rule_name == "Logistik"

        tracked = load_tracked(tracking_path)
        assert tracked == []

    def test_scan_mail_back_to_inbox_skip_learn(self, tmp_path):
        learned_path = tmp_path / "learned.yaml"
        tracking_path = tmp_path / "feedback_tracking.json"

        save_learned(
            learned_path,
            [
                LearnedEntry(
                    rule_name="Logistik",
                    from_addr="sender@example.com",
                    learned_at="2026-07-01T10:00:00",
                ),
            ],
        )
        save_tracked(
            tracking_path,
            [
                TrackedMove(
                    message_id="<back@example.com>",
                    rule_name="Logistik",
                    from_addr="sender@example.com",
                    target_folder="INBOX.Logistik",
                    moved_at=datetime.now().isoformat(timespec="seconds"),
                ),
            ],
        )

        state = {"folder": None}

        def select_folder_side_effect(folder):
            state["folder"] = folder
            return {b"UIDVALIDITY": 42}

        client = MagicMock(spec=IMAPClient)
        client.select_folder.side_effect = select_folder_side_effect

        def search_side_effect(criteria):
            if criteria[0] == "SINCE":
                return []
            if criteria[0] == "HEADER":
                return [999] if state["folder"] == "INBOX" else []
            return []

        client.search.side_effect = search_side_effect
        client.fetch.return_value = {}

        rules = [Rule(name="Logistik", target_folder="INBOX.Logistik")]
        config = make_config(rules=rules, inbox="INBOX")
        existing_folders = {"INBOX", "INBOX.Logistik"}

        scan_for_corrections(
            client, config, tracking_path, learned_path, existing_folders, dry_run=False
        )

        entries = load_learned(learned_path)
        assert len(entries) == 1
        assert entries[0].is_skip is True
        assert entries[0].corrected_from_rule == "Logistik"

    def test_scan_mail_in_unmapped_folder(self, tmp_path):
        learned_path = tmp_path / "learned.yaml"
        tracking_path = tmp_path / "feedback_tracking.json"

        save_learned(
            learned_path,
            [
                LearnedEntry(
                    rule_name="Logistik",
                    from_addr="sender@example.com",
                    learned_at="2026-07-01T10:00:00",
                ),
            ],
        )
        save_tracked(
            tracking_path,
            [
                TrackedMove(
                    message_id="<unmapped@example.com>",
                    rule_name="Logistik",
                    from_addr="sender@example.com",
                    target_folder="INBOX.Logistik",
                    moved_at=datetime.now().isoformat(timespec="seconds"),
                ),
            ],
        )

        state = {"folder": None}

        def select_folder_side_effect(folder):
            state["folder"] = folder
            return {b"UIDVALIDITY": 42}

        client = MagicMock(spec=IMAPClient)
        client.select_folder.side_effect = select_folder_side_effect

        def search_side_effect(criteria):
            if criteria[0] == "SINCE":
                return []
            if criteria[0] == "HEADER":
                return [999] if state["folder"] == "INBOX.Sonstiges" else []
            return []

        client.search.side_effect = search_side_effect
        client.fetch.return_value = {}

        rules = [Rule(name="Logistik", target_folder="INBOX.Logistik")]
        config = make_config(rules=rules, inbox="INBOX")
        existing_folders = {"INBOX", "INBOX.Logistik", "INBOX.Sonstiges"}

        scan_for_corrections(
            client, config, tracking_path, learned_path, existing_folders, dry_run=False
        )

        entries = load_learned(learned_path)
        assert entries == []

    def test_load_tracked_corrupt_file(self, tmp_path):
        path = tmp_path / "feedback_tracking.json"
        path.write_text("{not valid json", encoding="utf-8")

        entries = load_tracked(path)

        assert entries == []

    def test_save_tracked_permissions(self, tmp_path):
        path = tmp_path / "feedback_tracking.json"
        entries = [
            TrackedMove(
                message_id="<a@example.com>",
                rule_name="Logistik",
                from_addr="a@zalando.de",
                target_folder="INBOX.Logistik",
                moved_at="2026-07-01T10:00:00",
            ),
        ]

        save_tracked(path, entries)

        mode = path.stat().st_mode & 0o777
        assert mode == 0o600

    def test_scan_ignores_configured_ignore_folder(self, tmp_path, caplog):
        """Vertical slice: YAML `feedback_ignore_folders` key -> Config field ->
        scan behavior. A tracked message found in an ignored folder leaves
        learned.yaml byte-identical and only discards the tracking entry."""
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            dedent(
                """\
                host: imap.example.com
                username: test@example.com
                password: secret
                rules:
                  - name: Logistik
                    target_folder: INBOX.Logistik
                    from_contains:
                      - "sender@"
                feedback_ignore_folders:
                  - INBOX.WIP
                """
            ),
            encoding="utf-8",
        )
        config = load_config(config_path)

        learned_path = tmp_path / "learned.yaml"
        tracking_path = tmp_path / "feedback_tracking.json"

        save_learned(
            learned_path,
            [
                LearnedEntry(
                    rule_name="Logistik",
                    from_addr="sender@example.com",
                    learned_at="2026-07-01T10:00:00",
                ),
            ],
        )
        save_tracked(
            tracking_path,
            [
                TrackedMove(
                    message_id="<wip@example.com>",
                    rule_name="Logistik",
                    from_addr="sender@example.com",
                    target_folder="INBOX.Logistik",
                    moved_at=datetime.now().isoformat(timespec="seconds"),
                ),
            ],
        )

        state = {"folder": None}

        def select_folder_side_effect(folder):
            state["folder"] = folder
            return {b"UIDVALIDITY": 42}

        client = MagicMock(spec=IMAPClient)
        client.select_folder.side_effect = select_folder_side_effect

        def search_side_effect(criteria):
            if criteria[0] == "SINCE":
                return []
            if criteria[0] == "HEADER":
                return [999] if state["folder"] == "INBOX.WIP" else []
            return []

        client.search.side_effect = search_side_effect
        client.fetch.return_value = {}

        existing_folders = {"INBOX", "INBOX.Logistik", "INBOX.WIP"}

        with caplog.at_level("INFO"):
            scan_for_corrections(
                client, config, tracking_path, learned_path, existing_folders, dry_run=False
            )

        entries = load_learned(learned_path)
        assert len(entries) == 1
        assert entries[0].rule_name == "Logistik"
        assert not entries[0].is_skip
        assert not entries[0].corrected_from_rule

        assert load_tracked(tracking_path) == []
        assert "INBOX.WIP" in caplog.text

    def test_scan_ignore_folder_beats_rule_target(self, tmp_path):
        """An ignored folder that is ALSO a configured rule target must not
        trigger a relearn — the ignore check wins."""
        learned_path = tmp_path / "learned.yaml"
        tracking_path = tmp_path / "feedback_tracking.json"

        save_learned(
            learned_path,
            [
                LearnedEntry(
                    rule_name="Logistik",
                    from_addr="sender@example.com",
                    learned_at="2026-07-01T10:00:00",
                ),
            ],
        )
        save_tracked(
            tracking_path,
            [
                TrackedMove(
                    message_id="<archive@example.com>",
                    rule_name="Logistik",
                    from_addr="sender@example.com",
                    target_folder="INBOX.Logistik",
                    moved_at=datetime.now().isoformat(timespec="seconds"),
                ),
            ],
        )

        state = {"folder": None}

        def select_folder_side_effect(folder):
            state["folder"] = folder
            return {b"UIDVALIDITY": 42}

        client = MagicMock(spec=IMAPClient)
        client.select_folder.side_effect = select_folder_side_effect

        def search_side_effect(criteria):
            if criteria[0] == "SINCE":
                return []
            if criteria[0] == "HEADER":
                return [999] if state["folder"] == "INBOX.Archive" else []
            return []

        client.search.side_effect = search_side_effect
        client.fetch.return_value = {}

        rules = [
            Rule(name="Logistik", target_folder="INBOX.Logistik"),
            Rule(name="Archiv", target_folder="INBOX.Archive"),
        ]
        config = make_config(rules=rules, feedback_ignore_folders=["INBOX.Archive"])
        existing_folders = {"INBOX", "INBOX.Logistik", "INBOX.Archive"}

        scan_for_corrections(
            client, config, tracking_path, learned_path, existing_folders, dry_run=False
        )

        entries = load_learned(learned_path)
        assert len(entries) == 1
        assert entries[0].rule_name == "Logistik"
        assert not entries[0].corrected_from_rule

    def test_scan_ignore_folder_beats_inbox(self, tmp_path):
        """An ignored folder that equals config.inbox must not trigger the
        NONE/skip correction — the ignore check wins."""
        learned_path = tmp_path / "learned.yaml"
        tracking_path = tmp_path / "feedback_tracking.json"

        save_learned(
            learned_path,
            [
                LearnedEntry(
                    rule_name="Logistik",
                    from_addr="sender@example.com",
                    learned_at="2026-07-01T10:00:00",
                ),
            ],
        )
        save_tracked(
            tracking_path,
            [
                TrackedMove(
                    message_id="<inbox@example.com>",
                    rule_name="Logistik",
                    from_addr="sender@example.com",
                    target_folder="INBOX.Logistik",
                    moved_at=datetime.now().isoformat(timespec="seconds"),
                ),
            ],
        )

        state = {"folder": None}

        def select_folder_side_effect(folder):
            state["folder"] = folder
            return {b"UIDVALIDITY": 42}

        client = MagicMock(spec=IMAPClient)
        client.select_folder.side_effect = select_folder_side_effect

        def search_side_effect(criteria):
            if criteria[0] == "SINCE":
                return []
            if criteria[0] == "HEADER":
                return [999] if state["folder"] == "INBOX" else []
            return []

        client.search.side_effect = search_side_effect
        client.fetch.return_value = {}

        rules = [Rule(name="Logistik", target_folder="INBOX.Logistik")]
        config = make_config(rules=rules, inbox="INBOX", feedback_ignore_folders=["INBOX"])
        existing_folders = {"INBOX", "INBOX.Logistik"}

        scan_for_corrections(
            client, config, tracking_path, learned_path, existing_folders, dry_run=False
        )

        entries = load_learned(learned_path)
        assert len(entries) == 1
        assert entries[0].rule_name == "Logistik"
        assert not entries[0].is_skip
        assert not entries[0].corrected_from_rule
