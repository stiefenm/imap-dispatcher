"""Tests for load_config — config validation and success paths."""

from __future__ import annotations

from textwrap import dedent

import pytest

from imap_dispatcher.config import DEFAULT_PRIVATE_DOMAINS, load_config


def _write_yaml(tmp_path, content: str):
    """Helper: write a YAML string to tmp_path / config.yaml."""
    path = tmp_path / "config.yaml"
    path.write_text(dedent(content), encoding="utf-8")
    return path


class TestLoadConfigErrors:
    """Error paths: SystemExit + stderr check (D-06, D-07, D-08)."""

    def test_file_not_found(self, tmp_path, capsys):
        with pytest.raises(SystemExit):
            load_config(tmp_path / "nope.yaml")

        err = capsys.readouterr().err
        assert "not found" in err

    def test_empty_yaml(self, tmp_path, capsys):
        path = _write_yaml(tmp_path, "")

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "empty" in err or "invalid" in err

    def test_missing_host(self, tmp_path, capsys):
        path = _write_yaml(tmp_path, """\
            username: test@example.com
            password: secret
            rules:
              - name: Newsletter
                target_folder: INBOX.Newsletter
                from_contains:
                  - "newsletter@"
        """)

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "'host' missing" in err

    def test_missing_multiple_fields(self, tmp_path, capsys):
        path = _write_yaml(tmp_path, """\
            rules:
              - name: Newsletter
                target_folder: INBOX.Newsletter
                from_contains:
                  - "newsletter@"
        """)

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "'host' missing" in err
        assert "'username' missing" in err
        assert "'password' missing" in err

    def test_rule_no_matching_criteria(self, tmp_path, capsys):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            rules:
              - name: Leer
                target_folder: INBOX.Leer
        """)

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "no matching criteria" in err

    def test_unknown_rule_key(self, tmp_path, capsys):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            rules:
              - name: Newsletter
                target_folder: INBOX.Newsletter
                from_contains:
                  - "newsletter@"
                typo_key: oops
        """)

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "unknown key" in err

    def test_skip_key_rejected_in_rules_section(self, tmp_path, capsys):
        """WR-05 regression: 'skip' inside rules: (rather than skip_rules:) must
        be rejected as an unknown key, not silently create a target_folder-less
        matched rule that swallows mail."""
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            rules:
              - name: Accidental
                from_contains:
                  - "spam@"
                skip: true
        """)

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "unknown key" in err
        assert "skip" in err

    def test_rules_not_list(self, tmp_path, capsys):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            rules: "not a list"
        """)

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "must be a list" in err

    def test_unsupported_ai_provider(self, tmp_path, capsys):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            ai:
              provider: openai
            rules:
              - name: Invoices
                target_folder: INBOX.Invoices
                ai_description: "invoices and receipts"
        """)

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "unsupported ai provider" in err

    def test_unsupported_ai_provider_without_ai_description_warns_not_silent(
        self, tmp_path, caplog
    ):
        """WR-02 regression: an invalid ai.provider must be diagnosed even when no
        rule uses ai_description yet, not silently accepted."""
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            ai:
              provider: openai
            rules:
              - name: Newsletter
                target_folder: INBOX.Newsletter
                from_contains:
                  - "newsletter@"
        """)

        with caplog.at_level("WARNING", logger="imap_dispatcher.config"):
            config = load_config(path)

        assert config.ai.provider == "openai"
        assert any("openai" in record.message for record in caplog.records)

    def test_feedback_ignore_folders_not_a_list(self, tmp_path, capsys):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            feedback_ignore_folders: "INBOX.WIP"
        """)

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "feedback_ignore_folders" in err

    def test_feedback_ignore_folders_with_empty_entry(self, tmp_path, capsys):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            feedback_ignore_folders:
              - INBOX.WIP
              - ""
        """)

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "feedback_ignore_folders" in err

    def test_private_domains_and_feedback_ignore_errors_reported_together(
        self, tmp_path, capsys
    ):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            private_domains: "not a list"
            feedback_ignore_folders: "also not a list"
        """)

        with pytest.raises(SystemExit):
            load_config(path)

        err = capsys.readouterr().err
        assert "private_domains" in err
        assert "feedback_ignore_folders" in err


class TestLoadConfigValid:
    """Success paths: valid config without SystemExit."""

    def test_valid_config(self, tmp_path):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            rules:
              - name: Newsletter
                target_folder: INBOX.Newsletter
                from_contains:
                  - "newsletter@"
        """)

        config = load_config(path)

        assert config.host == "imap.example.com"
        assert config.username == "test@example.com"
        assert config.password == "secret"
        assert len(config.rules) == 1
        assert config.rules[0].name == "Newsletter"
        assert config.rules[0].target_folder == "INBOX.Newsletter"
        assert config.rules[0].from_contains == ["newsletter@"]

    def test_valid_config_defaults(self, tmp_path):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
        """)

        config = load_config(path)

        assert config.inbox == "INBOX"
        assert config.state_file == "state.json"
        assert config.log_file == ""
        assert config.rules == []


class TestAIBlockParsing:
    """`ai:` config block parsing (D-09) and top-level ai_language/private_domains (D-01/D-02)."""

    def test_ai_block_parses(self, tmp_path):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            ai:
              provider: mistral
              api_key: sk-yaml
              model: mistral-medium-latest
        """)

        config = load_config(path)

        assert config.ai.provider == "mistral"
        assert config.ai.api_key == "sk-yaml"
        assert config.ai.model == "mistral-medium-latest"

    def test_ai_block_absent_yields_defaults(self, tmp_path):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
        """)

        config = load_config(path)

        assert config.ai.provider == "mistral"
        assert config.ai.api_key == ""
        assert config.ai.model == "mistral-small-latest"

    def test_ai_language_and_private_domains_defaults(self, tmp_path):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
        """)

        config = load_config(path)

        assert config.ai_language == "en"
        assert config.private_domains == DEFAULT_PRIVATE_DOMAINS

    def test_ai_language_and_private_domains_parse(self, tmp_path):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            ai_language: de
            private_domains:
              - example.org
              - example.net
        """)

        config = load_config(path)

        assert config.ai_language == "de"
        assert config.private_domains == ["example.org", "example.net"]

    def test_feedback_ignore_folders_default_empty(self, tmp_path):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
        """)

        config = load_config(path)

        assert config.feedback_ignore_folders == []

    def test_feedback_ignore_folders_parse(self, tmp_path):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: test@example.com
            password: secret
            feedback_ignore_folders:
              - INBOX.WIP
              - Trash
        """)

        config = load_config(path)

        assert config.feedback_ignore_folders == ["INBOX.WIP", "Trash"]


class TestEnvOverlay:
    """Env-var overlay (GEN-04, D-04/D-05/D-06): precedence and empty-value fall-through."""

    def test_imap_password_env_overrides_yaml(self, tmp_path, monkeypatch):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: u@example.com
            password: from-yaml
        """)
        monkeypatch.setenv("IMAP_PASSWORD", "from-env")

        config = load_config(path)

        assert config.password == "from-env"

    def test_mistral_api_key_env_fills_missing_yaml_key(self, tmp_path, monkeypatch):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: u@example.com
            password: pw
            ai:
              provider: mistral
        """)
        monkeypatch.setenv("MISTRAL_API_KEY", "sk-test")

        config = load_config(path)

        assert config.ai.api_key == "sk-test"

    def test_mistral_api_key_env_without_ai_block(self, tmp_path, monkeypatch):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: u@example.com
            password: pw
        """)
        monkeypatch.setenv("MISTRAL_API_KEY", "sk-test")

        config = load_config(path)

        assert config.ai.api_key == "sk-test"
        assert config.ai.provider == "mistral"

    def test_empty_imap_password_env_falls_through_to_yaml(self, tmp_path, monkeypatch):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: u@example.com
            password: from-yaml
        """)
        monkeypatch.setenv("IMAP_PASSWORD", "")

        config = load_config(path)

        assert config.password == "from-yaml"

    def test_env_only_password_passes_validation(self, tmp_path, monkeypatch):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: u@example.com
        """)
        monkeypatch.setenv("IMAP_PASSWORD", "from-env")

        config = load_config(path)

        assert config.password == "from-env"

    def test_imap_host_env_overrides_yaml(self, tmp_path, monkeypatch):
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: u@example.com
            password: pw
        """)
        monkeypatch.setenv("IMAP_HOST", "imap.env-example.com")

        config = load_config(path)

        assert config.host == "imap.env-example.com"

    def test_null_provider_does_not_crash(self, tmp_path, monkeypatch):
        """CR-01 regression: 'provider:' with no value parses to None in YAML."""
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: u@example.com
            password: pw
            ai:
              provider:
        """)
        monkeypatch.setenv("MISTRAL_API_KEY", "sk-test")

        config = load_config(path)

        assert config.ai.api_key == "sk-test"

    def test_non_string_provider_does_not_crash(self, tmp_path, monkeypatch):
        """CR-01 regression: a non-string 'provider' scalar must not crash the env overlay."""
        path = _write_yaml(tmp_path, """\
            host: imap.example.com
            username: u@example.com
            password: pw
            ai:
              provider: 123
        """)
        monkeypatch.setenv("MISTRAL_API_KEY", "sk-test")

        config = load_config(path)

        assert config.ai.api_key == "sk-test"
