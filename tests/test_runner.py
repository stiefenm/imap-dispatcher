"""Runner integration tests: run() and main() with a mock IMAPClient (TST-03, TST-04, TST-05).

Mocking strategy (D-01, D-02):
- MagicMock(spec=IMAPClient) is passed to run() via dependency injection
- No mocks at the imap_ops level — imap_ops runs for real against the mock client
- Client methods (select_folder, search, list_folders, fetch, move, add_flags)
  are configured directly
- AI integration tests (TestRunAIIntegration) mock mistral.classify() at the
  function level — unit tests for the SDK path
  already live in test_mistral.py.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml
from imapclient import IMAPClient
from imapclient.exceptions import LoginError

from imap_dispatcher import learned
from imap_dispatcher.feedback import TrackedMove, load_tracked, save_tracked
from imap_dispatcher.match import Rule
from imap_dispatcher.runner import main, run, run_sort_existing
from imap_dispatcher.state import State
from tests.conftest import make_config as _make_config


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_client():
    """MagicMock with spec=IMAPClient and default responses for all client methods."""
    client = MagicMock(spec=IMAPClient)
    client.select_folder.return_value = {b"UIDVALIDITY": 42}
    client.search.return_value = [100, 101]
    client.list_folders.return_value = [
        ([], b".", "INBOX"),
        ([], b".", "INBOX.Newsletter"),
        ([], b".", "INBOX.Rechnungen"),
    ]
    client.fetch.return_value = {}
    # Context-manager support (in case it's used directly as a ctx manager)
    client.__enter__ = MagicMock(return_value=client)
    client.__exit__ = MagicMock(return_value=None)
    return client


# ---------------------------------------------------------------------------
# TestRun — run() integration tests
# ---------------------------------------------------------------------------


class TestRun:
    """run() with MagicMock(spec=IMAPClient) — no live IMAP server."""

    def test_run_first_run(self, mock_client, tmp_path):
        """First run (state.uidvalidity=None): initializes state without retroactive sorting."""
        state_path = tmp_path / "state.json"
        # State file does not exist yet -> State.load() returns uidvalidity=None
        mock_client.search.return_value = [100, 101, 102]

        config = _make_config()
        run(mock_client, config, state_path)

        state = State.load(state_path)
        assert state.uidvalidity == 42
        assert state.last_uid == 102
        mock_client.move.assert_not_called()

    def test_run_happy_path(self, mock_client, tmp_path, make_envelope):
        """New message matches a rule -> move is called, state is updated."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        envelope = make_envelope(from_="newsletter@example.com")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        rule = Rule(
            name="Newsletter",
            target_folder="INBOX.Newsletter",
            from_contains=["newsletter@"],
        )
        config = _make_config(rules=[rule])

        run(mock_client, config, state_path)

        mock_client.move.assert_called_once_with([101], "INBOX.Newsletter")
        state = State.load(state_path)
        assert state.last_uid == 101

    def test_run_empty_inbox(self, mock_client, tmp_path):
        """No new messages -> no move, no state update."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        # search returns an empty list -> fetch_new_envelopes returns ([], {})
        mock_client.search.return_value = []
        config = _make_config()

        run(mock_client, config, state_path)

        mock_client.move.assert_not_called()

    def test_run_missing_target_folder(
        self, mock_client, tmp_path, make_envelope, caplog
    ):
        """Target folder does not exist -> warning log, message skipped, no move."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        # INBOX.Archive is deliberately missing
        mock_client.list_folders.return_value = [([], b".", "INBOX")]
        envelope = make_envelope(from_="sender@example.com")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        rule = Rule(
            name="Archive",
            target_folder="INBOX.Archive",
            from_contains=["sender@"],
        )
        config = _make_config(rules=[rule])

        with caplog.at_level(logging.WARNING, logger="imap_dispatcher.runner"):
            run(mock_client, config, state_path)

        mock_client.move.assert_not_called()
        assert "Target folder" in caplog.text
        assert "does not exist" in caplog.text

    def test_run_dry_run_no_move(self, mock_client, tmp_path, make_envelope):
        """Dry-run: no move, no add_flags, state file unchanged."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        envelope = make_envelope(from_="newsletter@example.com")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        rule = Rule(
            name="Newsletter",
            target_folder="INBOX.Newsletter",
            from_contains=["newsletter@"],
        )
        config = _make_config(rules=[rule])

        run(mock_client, config, state_path, dry_run=True)

        mock_client.move.assert_not_called()
        mock_client.add_flags.assert_not_called()
        # State file must remain unchanged (no save on the dry_run path)
        state = State.load(state_path)
        assert state.last_uid == 100

    def test_run_dry_run_log(self, mock_client, tmp_path, make_envelope, caplog):
        """Dry-run: [DRY-RUN] substring appears in the log."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        envelope = make_envelope(from_="newsletter@example.com")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        rule = Rule(
            name="Newsletter",
            target_folder="INBOX.Newsletter",
            from_contains=["newsletter@"],
        )
        config = _make_config(rules=[rule])

        with caplog.at_level(logging.INFO, logger="imap_dispatcher.runner"):
            run(mock_client, config, state_path, dry_run=True)

        assert "[DRY-RUN]" in caplog.text

    def test_run_uidvalidity_reset(self, mock_client, tmp_path):
        """UIDVALIDITY change: state is reinitialized, no move."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        # select_folder returns a different UIDVALIDITY value
        mock_client.select_folder.return_value = {b"UIDVALIDITY": 99}
        mock_client.search.return_value = [200, 201]

        config = _make_config()
        run(mock_client, config, state_path)

        state = State.load(state_path)
        assert state.uidvalidity == 99
        assert state.last_uid == 201
        mock_client.move.assert_not_called()

    def test_run_mark_seen(self, mock_client, tmp_path, make_envelope):
        """Rule with mark_seen=True -> add_flags([b'\\\\Seen']) and move are called."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        envelope = make_envelope(from_="newsletter@example.com")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        rule = Rule(
            name="Newsletter",
            target_folder="INBOX.Newsletter",
            from_contains=["newsletter@"],
            mark_seen=True,
        )
        config = _make_config(rules=[rule])

        run(mock_client, config, state_path, dry_run=False)

        mock_client.add_flags.assert_called_once_with(101, [b"\\Seen"])
        mock_client.move.assert_called_once_with([101], "INBOX.Newsletter")

    def test_run_ai_tier3_match(self, mock_client, tmp_path, make_envelope):
        """Tier 3 (AI): no tier-1/2 rule matches -> mistral.classify() is called and
        the result is applied to 'moves' (WR-07: ai_enabled=True path in run())."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        envelope = make_envelope(from_="unknown@example.com", subject="Rechnung Nr. 123")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        ai_rule = Rule(
            name="invoices",
            target_folder="INBOX.Rechnungen",
            ai_description="Rechnungen und Quittungen",
        )
        config = _make_config(rules=[ai_rule])

        with patch(
            "imap_dispatcher.runner.mistral.classify",
            return_value=("INBOX.Rechnungen", "invoices"),
        ) as mock_classify:
            run(mock_client, config, state_path, ai_enabled=True, mistral_client=MagicMock())

        mock_classify.assert_called_once()
        mock_client.move.assert_called_once_with([101], "INBOX.Rechnungen")

    def test_run_ai_disabled_no_classify_call(self, mock_client, tmp_path, make_envelope):
        """ai_enabled=False -> mistral.classify() is never called, even if no
        tier-1/2 rule matches."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        envelope = make_envelope(from_="unknown@example.com", subject="Irgendwas")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        ai_rule = Rule(
            name="invoices",
            target_folder="INBOX.Rechnungen",
            ai_description="Rechnungen und Quittungen",
        )
        config = _make_config(rules=[ai_rule])

        with patch("imap_dispatcher.runner.mistral.classify") as mock_classify:
            run(mock_client, config, state_path, ai_enabled=False)

        mock_classify.assert_not_called()
        mock_client.move.assert_not_called()

    def test_run_ai_skip_rule_prevents_llm_call(self, mock_client, tmp_path, make_envelope):
        """Tier 2: skip rule matches -> mistral.classify() is not called."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        envelope = make_envelope(from_="noreply@known-sender.example.com")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        skip_rule = Rule(
            name="known-sender",
            skip=True,
            from_contains=["noreply@known-sender"],
        )
        config = _make_config(rules=[], skip_rules=[skip_rule])

        with patch("imap_dispatcher.runner.mistral.classify") as mock_classify:
            run(mock_client, config, state_path, ai_enabled=True, mistral_client=MagicMock())

        mock_classify.assert_not_called()
        mock_client.move.assert_not_called()

    def test_run_ai_no_classification_found(self, mock_client, tmp_path, make_envelope):
        """mistral.classify() returns (None, None) -> no move, no crash."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        envelope = make_envelope(from_="unknown@example.com", subject="Irgendwas")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        ai_rule = Rule(
            name="invoices",
            target_folder="INBOX.Rechnungen",
            ai_description="Rechnungen und Quittungen",
        )
        config = _make_config(rules=[ai_rule])

        with patch(
            "imap_dispatcher.runner.mistral.classify", return_value=(None, None)
        ) as mock_classify:
            run(mock_client, config, state_path, ai_enabled=True, mistral_client=MagicMock())

        mock_classify.assert_called_once()
        mock_client.move.assert_not_called()


# ---------------------------------------------------------------------------
# TestRunAIIntegration — AI classification + learning roundtrip (TST-04, TST-05)
# ---------------------------------------------------------------------------


class TestRunAIIntegration:
    """Integration tests for the full AI path (tier 3) and the learning
    mechanism in run() and run_sort_existing() — no network (mock at the
    mistral.classify() level, both runner paths)."""

    def test_run_ai_tier3_with_learn_sender(self, mock_client, tmp_path, make_envelope):
        """run(): AI match (tier 3) triggers learn_sender() -> learned.yaml contains
        the new sender with the correct rule_name (TST-04)."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )

        envelope = make_envelope(from_="neu@example.com", subject="Rechnung Nr. 123")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        rule = Rule(
            name="Rechnungen",
            target_folder="INBOX.Rechnungen",
            ai_description="Rechnungen und Quittungen",
        )
        config = _make_config(rules=[rule])

        learned_path = tmp_path / "learned.yaml"

        with patch(
            "imap_dispatcher.runner.mistral.classify",
            return_value=("INBOX.Rechnungen", "Rechnungen"),
        ) as mock_classify:
            run(
                mock_client,
                config,
                state_path,
                ai_enabled=True,
                mistral_client=MagicMock(),
                learned_path=learned_path,
            )

        mock_classify.assert_called_once()
        mock_client.move.assert_called_once_with([101], "INBOX.Rechnungen")

        assert learned_path.exists()
        entries = yaml.safe_load(learned_path.read_text(encoding="utf-8"))
        assert len(entries) == 1
        assert entries[0]["from_addr"] == "neu@example.com"
        assert entries[0]["rule_name"] == "Rechnungen"

    def test_sort_existing_ai_tier3_with_learn(self, mock_client, tmp_path, make_envelope):
        """run_sort_existing(): AI match (tier 3) triggers learn_sender() -> learned.yaml
        contains the new sender (D-02: both runner paths covered)."""
        envelope = make_envelope(from_="vendor@example.com", subject="Ihre Lieferung")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}
        mock_client.list_folders.return_value = [
            ([], b".", "INBOX"),
            ([], b".", "INBOX.Logistik"),
        ]

        rule = Rule(
            name="Logistik",
            target_folder="INBOX.Logistik",
            ai_description="Pakete und Lieferungen",
        )
        config = _make_config(rules=[rule])

        learned_path = tmp_path / "learned.yaml"

        with patch(
            "imap_dispatcher.runner.mistral.classify",
            return_value=("INBOX.Logistik", "Logistik"),
        ) as mock_classify:
            run_sort_existing(
                mock_client, config, ai_enabled=True, mistral_client=MagicMock(),
                learned_path=learned_path,
            )

        mock_classify.assert_called_once()
        mock_client.move.assert_called_once_with([101], "INBOX.Logistik")

        assert learned_path.exists()
        entries = yaml.safe_load(learned_path.read_text(encoding="utf-8"))
        assert len(entries) == 1
        assert entries[0]["from_addr"] == "vendor@example.com"
        assert entries[0]["rule_name"] == "Logistik"

    def test_learn_roundtrip_two_runs(self, mock_client, tmp_path, make_envelope):
        """Complete learning cycle across two run() calls (TST-05):
        run 1 classifies via AI and learns the sender; after reloading
        learned.yaml (simulating a main() startup), run 2 matches the sender
        via the tier-1 substring rule — without another classify() call."""
        state_path = tmp_path / "state.json"
        learned_path = tmp_path / "learned.yaml"

        rule = Rule(
            name="Shopping",
            target_folder="INBOX.Shopping",
            ai_description="Einkaeufe",
        )
        config = _make_config(rules=[rule])
        mock_client.list_folders.return_value = [
            ([], b".", "INBOX"),
            ([], b".", "INBOX.Shopping"),
        ]

        # --- Run 1: AI match + learning ---
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )
        envelope1 = make_envelope(from_="shop@store.com", subject="Ihre Bestellung")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope1}}

        with patch(
            "imap_dispatcher.runner.mistral.classify",
            return_value=("INBOX.Shopping", "Shopping"),
        ) as mock_classify_1:
            run(
                mock_client,
                config,
                state_path,
                ai_enabled=True,
                mistral_client=MagicMock(),
                learned_path=learned_path,
            )

        mock_classify_1.assert_called_once()
        mock_client.move.assert_called_once_with([101], "INBOX.Shopping")

        # --- Between runs: simulate a main() startup ---
        learned_entries = learned.load_learned(learned_path)
        learned.merge_into_rules(config.rules, learned_entries)

        # --- Run 2: learned sender matches tier 1, no more AI call ---
        mock_client.move.reset_mock()
        mock_client.search.reset_mock()
        mock_client.fetch.reset_mock()
        envelope2 = make_envelope(from_="shop@store.com", subject="Zweite Bestellung")
        mock_client.search.return_value = [102]
        mock_client.fetch.return_value = {102: {b"ENVELOPE": envelope2}}

        with patch("imap_dispatcher.runner.mistral.classify") as mock_classify_2:
            run(
                mock_client,
                config,
                state_path,
                ai_enabled=True,
                mistral_client=MagicMock(),
                learned_path=learned_path,
            )

        mock_classify_2.assert_not_called()
        mock_client.move.assert_called_once_with([102], "INBOX.Shopping")

    def test_sort_existing_skip_rule_prevents_llm_call(
        self, mock_client, tmp_path, make_envelope
    ):
        """run_sort_existing(): skip rule (tier 2) blocks the AI call (tier 3) —
        confirms the 3-tier flow end-to-end (D-07)."""
        envelope = make_envelope(from_="noreply@known-skip.example.com")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        skip_rule = Rule(
            name="known-skip",
            skip=True,
            from_contains=["noreply@known-skip"],
        )
        ai_rule = Rule(
            name="Rechnungen",
            target_folder="INBOX.Rechnungen",
            ai_description="Rechnungen",
        )
        config = _make_config(rules=[ai_rule], skip_rules=[skip_rule])

        with patch("imap_dispatcher.runner.mistral.classify") as mock_classify:
            run_sort_existing(mock_client, config, ai_enabled=True, mistral_client=MagicMock())

        mock_classify.assert_not_called()
        mock_client.move.assert_not_called()

    def test_sort_existing_learn_hook_fires(self, mock_client, tmp_path, make_envelope):
        """run_sort_existing(): learn_sender() hook fires after an AI match — a lean
        test without a second run, the full cycle is proven in run() (D-05)."""
        envelope = make_envelope(from_="new-vendor@example.com", subject="Neue Lieferung")
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}
        mock_client.list_folders.return_value = [
            ([], b".", "INBOX"),
            ([], b".", "INBOX.Logistik"),
        ]

        rule = Rule(
            name="Logistik",
            target_folder="INBOX.Logistik",
            ai_description="Pakete",
        )
        config = _make_config(rules=[rule])
        learned_path = tmp_path / "learned.yaml"

        with patch(
            "imap_dispatcher.runner.mistral.classify",
            return_value=("INBOX.Logistik", "Logistik"),
        ), patch("imap_dispatcher.runner.learned.learn_sender") as mock_learn_sender:
            run_sort_existing(
                mock_client, config, ai_enabled=True, mistral_client=MagicMock(),
                learned_path=learned_path,
            )

        mock_learn_sender.assert_called_once()
        call_args = mock_learn_sender.call_args[0]
        assert call_args[0] == learned_path
        assert call_args[1] is rule
        assert call_args[2] == "new-vendor@example.com"
        assert call_args[3] is False


# ---------------------------------------------------------------------------
# TestRunFeedbackIntegration — feedback-loop wiring in run() (FBK-01..FBK-04)
# ---------------------------------------------------------------------------


class TestRunFeedbackIntegration:
    """Integration tests for the feedback-scan hook in run() (Phase 10)."""

    def test_run_feedback_scan_reselects_inbox(self, mock_client, tmp_path):
        """Feedback scan selects other folders (list_recent_message_ids) -> INBOX
        must be reselected afterward, before the tier-1/2/3 loop continues
        (RESEARCH.md Pitfall 1)."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )
        tracking_path = tmp_path / "feedback_tracking.json"
        learned_path = tmp_path / "learned.yaml"

        save_tracked(
            tracking_path,
            [
                TrackedMove(
                    message_id="<still-there@example.com>",
                    rule_name="Logistik",
                    from_addr="tracking@zalando.de",
                    target_folder="INBOX.Logistik",
                    moved_at=datetime.now().isoformat(timespec="seconds"),
                ),
            ],
        )

        config = _make_config()

        envelope = MagicMock()
        envelope.message_id = b"<still-there@example.com>"

        def search_side_effect(criteria):
            if criteria[0] == "SINCE":
                return [555]
            if criteria[0] == "UID":
                return []  # no new messages in INBOX
            return []

        mock_client.search.side_effect = search_side_effect

        def fetch_side_effect(uids, items):
            if uids == [555]:
                return {555: {b"ENVELOPE": envelope}}
            return {}

        mock_client.fetch.side_effect = fetch_side_effect

        run(
            mock_client,
            config,
            state_path,
            learned_path=learned_path,
            tracking_path=tracking_path,
        )

        call_folders = [call.args[0] for call in mock_client.select_folder.call_args_list]
        assert call_folders[-1] == config.inbox
        assert "INBOX.Logistik" in call_folders

    def test_run_tracks_ki_move(self, mock_client, tmp_path, make_envelope):
        """run(): tier-3 AI match calls feedback.track_move() -> tracking file
        contains an entry with the message ID of the classified mail."""
        state_path = tmp_path / "state.json"
        state_path.write_text(
            json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8"
        )
        learned_path = tmp_path / "learned.yaml"
        tracking_path = tmp_path / "feedback_tracking.json"

        envelope = make_envelope(
            from_="neu@example.com",
            subject="Rechnung Nr. 123",
            message_id=b"<ki-test@example.com>",
        )
        mock_client.search.return_value = [101]
        mock_client.fetch.return_value = {101: {b"ENVELOPE": envelope}}

        rule = Rule(
            name="Rechnungen",
            target_folder="INBOX.Rechnungen",
            ai_description="Rechnungen und Quittungen",
        )
        config = _make_config(rules=[rule])

        with patch(
            "imap_dispatcher.runner.mistral.classify",
            return_value=("INBOX.Rechnungen", "Rechnungen"),
        ):
            run(
                mock_client,
                config,
                state_path,
                ai_enabled=True,
                mistral_client=MagicMock(),
                learned_path=learned_path,
                tracking_path=tracking_path,
            )

        assert tracking_path.exists()
        tracked = load_tracked(tracking_path)
        assert len(tracked) == 1
        assert tracked[0].message_id == "<ki-test@example.com>"


# ---------------------------------------------------------------------------
# TestMain — main() retry-loop tests
# ---------------------------------------------------------------------------


class TestMain:
    """main() retry behavior with a mocked IMAPClient and time.sleep."""

    def _write_config(self, tmp_path: Path) -> Path:
        """Write a YAML config file with valid test values to tmp_path."""
        state_file = str(tmp_path / "state.json")
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            f"host: imap.example.com\n"
            f"username: test@example.com\n"
            f"password: secret\n"
            f"state_file: {state_file}\n",
            encoding="utf-8",
        )
        return config_path

    @patch("imap_dispatcher.runner.time.sleep")
    @patch("imap_dispatcher.runner.run")
    @patch("imap_dispatcher.runner.IMAPClient")
    def test_main_success(self, mock_imap_cls, mock_run, mock_sleep, tmp_path):
        """Successful run -> return 0, no sleep."""
        config_path = self._write_config(tmp_path)

        result = main(str(config_path), dry_run=False)

        assert result == 0
        mock_run.assert_called_once()
        mock_sleep.assert_not_called()

    @patch("imap_dispatcher.runner.time.sleep")
    @patch("imap_dispatcher.runner.IMAPClient")
    def test_main_permanent_error(self, mock_imap_cls, mock_sleep, tmp_path):
        """LoginError (permanent error) -> return 1, no retry (sleep not called)."""
        config_path = self._write_config(tmp_path)

        mock_client = MagicMock()
        mock_client.login.side_effect = LoginError("authentication failed")
        mock_imap_cls.return_value.__enter__.return_value = mock_client

        result = main(str(config_path), dry_run=False)

        assert result == 1
        mock_sleep.assert_not_called()

    @patch("imap_dispatcher.runner.time.sleep")
    @patch("imap_dispatcher.runner.IMAPClient")
    def test_main_transient_all_fail(self, mock_imap_cls, mock_sleep, tmp_path):
        """Transient errors on all 4 attempts -> return 1, sleep 3x with [5, 15, 45]."""
        config_path = self._write_config(tmp_path)

        mock_client = MagicMock()
        mock_client.login.side_effect = Exception("connection timeout")
        mock_imap_cls.return_value.__enter__.return_value = mock_client

        result = main(str(config_path), dry_run=False)

        assert result == 1
        assert mock_sleep.call_count == 3
        mock_sleep.assert_any_call(5)
        mock_sleep.assert_any_call(15)
        mock_sleep.assert_any_call(45)

    @patch("imap_dispatcher.runner.time.sleep")
    @patch("imap_dispatcher.runner.run")
    @patch("imap_dispatcher.runner.IMAPClient")
    def test_main_transient_then_success(
        self, mock_imap_cls, mock_run, mock_sleep, tmp_path
    ):
        """First attempt fails, second attempt succeeds -> return 0, sleep(5)."""
        config_path = self._write_config(tmp_path)

        mock_client = MagicMock()
        # First login call: exception; second: success
        mock_client.login.side_effect = [Exception("temporary failure"), None]
        mock_imap_cls.return_value.__enter__.return_value = mock_client

        result = main(str(config_path), dry_run=False)

        assert result == 0
        mock_sleep.assert_called_once_with(5)
