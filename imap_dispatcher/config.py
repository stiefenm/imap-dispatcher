from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from imap_dispatcher.match import Rule

log = logging.getLogger(__name__)

KNOWN_KEYS = {
    "host", "username", "password", "inbox", "state_file", "log_file",
    "rules", "skip_rules", "ai", "ai_language", "private_domains",
    "feedback_ignore_folders",
}

DEFAULT_PRIVATE_DOMAINS = [
    "gmail.com", "googlemail.com",
    "outlook.com", "hotmail.com", "live.com",
    "yahoo.com", "icloud.com", "me.com",
    "proton.me", "protonmail.com",
    "aol.com", "mail.com",
]

_ENV_OVERRIDES = {
    "IMAP_HOST": "host",
    "IMAP_USERNAME": "username",
    "IMAP_PASSWORD": "password",
}


@dataclass
class AIConfig:
    provider: str = "mistral"
    api_key: str = ""
    model: str = "mistral-small-latest"


@dataclass
class Config:
    host: str
    username: str
    password: str
    inbox: str = "INBOX"
    state_file: str = "state.json"
    log_file: str = ""
    rules: list[Rule] = field(default_factory=list)
    skip_rules: list[Rule] = field(default_factory=list)
    ai: AIConfig = field(default_factory=AIConfig)
    ai_language: str = "en"
    private_domains: list[str] = field(default_factory=lambda: list(DEFAULT_PRIVATE_DOMAINS))
    feedback_ignore_folders: list[str] = field(default_factory=list)


def _apply_env_overrides(data: dict) -> dict:
    """Overlay env-var secrets onto the raw YAML dict (env wins over YAML, D-06).

    Truthiness check on env values so an exported-but-empty env var falls
    through to the YAML value (Pitfall 4).
    """
    for env_name, key in _ENV_OVERRIDES.items():
        value = os.environ.get(env_name)
        if value:
            data[key] = value
    raw_ai = data.get("ai")
    provider = raw_ai.get("provider") if isinstance(raw_ai, dict) else None
    if not isinstance(provider, str) or not provider:
        provider = "mistral"
    api_key = os.environ.get(f"{provider.upper()}_API_KEY")
    if api_key:
        if not isinstance(raw_ai, dict):
            raw_ai = {}
        raw_ai["api_key"] = api_key
        data["ai"] = raw_ai
    return data


def load_config(path: Path) -> Config:
    """Load YAML, warn on unknown keys, validate config."""
    if not path.exists():
        print("Config error:", file=sys.stderr)
        print(f"  - Config file not found: {path}", file=sys.stderr)
        sys.exit(1)

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except PermissionError:
        print("Config error:", file=sys.stderr)
        print(f"  - Config file not readable (check permissions): {path}", file=sys.stderr)
        sys.exit(1)

    if not isinstance(data, dict):
        print("Config error:", file=sys.stderr)
        print("  - Config file is empty or has an invalid format", file=sys.stderr)
        sys.exit(1)

    data = _apply_env_overrides(data)

    for key in data:
        if key not in KNOWN_KEYS:
            log.warning("Unknown config key: '%s' (typo?)", key)

    KNOWN_RULE_KEYS = {
        "name", "target_folder", "from_contains", "from_name_contains",
        "subject_contains", "to_contains", "mark_seen", "ai_description", "skip",
    }
    # "skip" is only meaningful (and only set) via skip_rules: — a "skip: true"
    # inside rules: would silently produce a target_folder-less matched rule
    # that swallows mail without classifying it further (WR-05). Reject it as
    # an unknown key in the rules: section instead.
    KNOWN_RULE_KEYS_PLAIN = KNOWN_RULE_KEYS - {"skip"}
    valid_rules = _parse_raw_rules(data.get("rules", []), "rules", KNOWN_RULE_KEYS_PLAIN)
    valid_skip_rules = _parse_raw_rules(data.get("skip_rules", []), "skip_rules", KNOWN_RULE_KEYS)

    rules = [Rule(**r) for r in valid_rules]
    skip_rules = [Rule(**{**r, "skip": True}) for r in valid_skip_rules]

    raw_ai = data.get("ai", {})
    if raw_ai and isinstance(raw_ai, dict):
        KNOWN_AI_KEYS = {"provider", "api_key", "model"}
        for k in raw_ai:
            if k not in KNOWN_AI_KEYS:
                log.warning("Unknown ai config key: '%s' (typo?)", k)
        ai_defaults = AIConfig()
        ai = AIConfig(
            provider=raw_ai.get("provider", ai_defaults.provider),
            api_key=raw_ai.get("api_key", ai_defaults.api_key),
            model=raw_ai.get("model", ai_defaults.model),
        )
    else:
        ai = AIConfig()

    ai_language = data.get("ai_language", "en")

    raw_private_domains = data.get("private_domains")
    private_domains_error = None
    if raw_private_domains is None:
        private_domains = list(DEFAULT_PRIVATE_DOMAINS)
    elif isinstance(raw_private_domains, list) and all(
        isinstance(d, str) for d in raw_private_domains
    ):
        private_domains = raw_private_domains
    else:
        private_domains = list(DEFAULT_PRIVATE_DOMAINS)
        private_domains_error = "'private_domains' must be a list of domain strings"

    raw_feedback_ignore_folders = data.get("feedback_ignore_folders")
    feedback_ignore_folders_error = None
    if raw_feedback_ignore_folders is None:
        feedback_ignore_folders = []
    elif isinstance(raw_feedback_ignore_folders, list) and all(
        isinstance(f, str) and f.strip() for f in raw_feedback_ignore_folders
    ):
        feedback_ignore_folders = raw_feedback_ignore_folders
    else:
        feedback_ignore_folders = []
        feedback_ignore_folders_error = (
            "'feedback_ignore_folders' must be a list of non-empty folder-name strings"
        )

    config = Config(
        host=data.get("host", ""),
        username=data.get("username", ""),
        password=data.get("password", ""),
        inbox=data.get("inbox", "INBOX"),
        state_file=data.get("state_file", "state.json"),
        log_file=data.get("log_file", ""),
        rules=rules,
        skip_rules=skip_rules,
        ai=ai,
        ai_language=ai_language,
        private_domains=private_domains,
        feedback_ignore_folders=feedback_ignore_folders,
    )
    extra_errors = [
        e for e in (private_domains_error, feedback_ignore_folders_error) if e
    ]
    _validate(config, extra_errors=extra_errors)
    return config


LIST_RULE_KEYS = {"from_contains", "from_name_contains", "subject_contains", "to_contains"}


def _parse_raw_rules(raw_list, section_name: str, known_keys: set[str]) -> list[dict]:
    """Validate the raw rule list from YAML: check type, collect unknown keys.

    Exits with code 1 on errors (same behavior as load_config()).
    """
    if not isinstance(raw_list, list):
        print("Config error:", file=sys.stderr)
        print(f"  - '{section_name}' must be a list", file=sys.stderr)
        sys.exit(1)
    errors: list[str] = []
    valid_rules: list[dict] = []
    for i, r in enumerate(raw_list):
        if not isinstance(r, dict):
            errors.append(f"Rule #{i+1} ({section_name}) is not a valid YAML mapping")
            continue
        unknown = set(r.keys()) - known_keys
        for k in sorted(unknown):
            errors.append(
                f"Rule '{r.get('name', f'#{i+1}')}': unknown key '{k}' (typo?)"
            )
        rule_valid = not unknown
        for k in sorted(LIST_RULE_KEYS & set(r.keys())):
            value = r[k]
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                errors.append(
                    f"Rule '{r.get('name', f'#{i+1}')}': '{k}' must be a YAML list "
                    "of strings (not a single string)"
                )
                rule_valid = False
        if rule_valid:
            valid_rules.append(r)
    if errors:
        print("Config error:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        sys.exit(1)
    return valid_rules


def _validate(config: Config, extra_errors: list[str] | None = None) -> None:
    """Collect all config errors and print them together. Exits with code 1."""
    errors: list[str] = list(extra_errors or [])

    if not config.host:
        errors.append("'host' missing (required)")
    if not config.username:
        errors.append("'username' missing (required)")
    if not config.password:
        errors.append("'password' missing (required)")

    if config.ai.provider != "mistral":
        if any(rule.ai_description for rule in config.rules):
            errors.append(
                f"unsupported ai provider '{config.ai.provider}' (supported: mistral)"
            )
        else:
            log.warning(
                "Unsupported ai provider '%s' configured (supported: mistral)",
                config.ai.provider,
            )

    for rule in config.rules + config.skip_rules:
        if not rule.name:
            errors.append("A rule has no name (required)")
        if not rule.skip and not rule.target_folder:
            errors.append(f"Rule '{rule.name}': 'target_folder' missing (required)")
        has_matchers = bool(
            rule.from_contains or rule.from_name_contains or rule.subject_contains or rule.to_contains
        )
        if rule.skip:
            if not has_matchers:
                errors.append(
                    f"Rule '{rule.name}': no matching criteria defined"
                )
        elif not (has_matchers or rule.ai_description):
            errors.append(
                f"Rule '{rule.name}': no matching criteria defined"
            )

    state_parent = Path(config.state_file).parent.resolve()
    if not state_parent.exists():
        errors.append(
            f"'state_file' directory does not exist: {state_parent}"
        )
    elif not os.access(state_parent, os.W_OK):
        errors.append(
            f"'state_file' directory not writable: {state_parent}"
        )

    if config.log_file:
        log_parent = Path(config.log_file).parent
        if str(log_parent) != ".":
            if not log_parent.exists():
                log.warning(
                    "Log directory does not exist: %s — stdout only",
                    log_parent,
                )
            elif not os.access(log_parent, os.W_OK):
                log.warning(
                    "Log directory not writable: %s — stdout only",
                    log_parent,
                )

    if errors:
        print("Config error:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        sys.exit(1)
