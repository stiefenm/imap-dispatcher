"""Tests for State.load() and State.save() — TST-02."""

from __future__ import annotations

import json
import logging

from imap_dispatcher.state import State


class TestStateLoad:
    """State.load() scenarios: missing file, valid JSON, corrupt, missing keys."""

    def test_load_missing_file(self, tmp_path):
        state = State.load(tmp_path / "nonexistent.json")

        assert state.uidvalidity is None
        assert state.last_uid == 0

    def test_load_valid_state(self, tmp_path):
        path = tmp_path / "state.json"
        path.write_text(json.dumps({"uidvalidity": 42, "last_uid": 100}), encoding="utf-8")

        state = State.load(path)

        assert state.uidvalidity == 42
        assert state.last_uid == 100

    def test_load_corrupt_file(self, tmp_path, caplog):
        path = tmp_path / "state.json"
        path.write_text("not json{{{", encoding="utf-8")

        with caplog.at_level(logging.WARNING):
            state = State.load(path)

        assert state.uidvalidity is None
        assert state.last_uid == 0
        assert any("corrupted" in msg for msg in caplog.messages)

    def test_load_missing_keys(self, tmp_path):
        path = tmp_path / "state.json"
        path.write_text(json.dumps({}), encoding="utf-8")

        state = State.load(path)

        assert state.uidvalidity is None
        assert state.last_uid == 0


class TestStateSave:
    """State.save() scenarios: JSON content, atomic write, roundtrip, UIDVALIDITY change."""

    def test_save_creates_json(self, tmp_path):
        path = tmp_path / "state.json"
        State(uidvalidity=42, last_uid=100).save(path)

        data = json.loads(path.read_text(encoding="utf-8"))

        assert data["uidvalidity"] == 42
        assert data["last_uid"] == 100

    def test_save_atomic_no_tmp_remains(self, tmp_path):
        path = tmp_path / "state.json"
        State(uidvalidity=1, last_uid=1).save(path)

        assert not path.with_suffix(".tmp").exists()

    def test_roundtrip(self, tmp_path):
        path = tmp_path / "state.json"
        original = State(uidvalidity=42, last_uid=100)
        original.save(path)

        loaded = State.load(path)

        assert loaded.uidvalidity == original.uidvalidity
        assert loaded.last_uid == original.last_uid

    def test_uidvalidity_change(self, tmp_path):
        path = tmp_path / "state.json"
        State(uidvalidity=100, last_uid=50).save(path)
        State(uidvalidity=200, last_uid=0).save(path)

        loaded = State.load(path)

        assert loaded.uidvalidity == 200
        assert loaded.last_uid == 0
