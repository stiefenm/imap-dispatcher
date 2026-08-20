from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from imap_dispatcher.match import Rule

log = logging.getLogger(__name__)


@dataclass
class LearnedEntry:
    rule_name: str
    from_addr: str
    learned_at: str
    is_skip: bool = False              # NEW (D-02, Phase 10): "stays in INBOX from now on"
    corrected_from_rule: str = ""      # NEW (D-08, Phase 10): original rule before correction


def load_learned(path: Path) -> list[LearnedEntry]:
    """Load learned.yaml. Missing/corrupted file -> empty list (graceful degradation)."""
    if not path.exists():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, PermissionError, UnicodeDecodeError) as e:
        log.warning("learned.yaml '%s' is corrupted or unreadable: %s", path, e)
        return []

    if data is None:
        return []
    if not isinstance(data, list):
        log.warning("learned.yaml '%s' has no list format — ignored.", path)
        return []

    entries: list[LearnedEntry] = []
    for i, raw in enumerate(data):
        if not isinstance(raw, dict):
            log.warning("learned.yaml entry #%d is not a mapping — skipped.", i + 1)
            continue
        try:
            entries.append(
                LearnedEntry(
                    rule_name=raw["rule_name"],
                    from_addr=raw["from_addr"],
                    learned_at=raw.get("learned_at", ""),
                    is_skip=raw.get("is_skip", False),
                    corrected_from_rule=raw.get("corrected_from_rule", ""),
                )
            )
        except (KeyError, TypeError, ValueError) as e:
            log.warning("learned.yaml entry #%d invalid (%s) — skipped.", i + 1, e)
            continue
    return entries


def save_learned(path: Path, entries: list[LearnedEntry]) -> None:
    """Write all entries atomically to learned.yaml (pattern from state.py, mode 0o600).

    is_skip/corrected_from_rule are only serialized when they deviate from the
    default — keeps old, manually reviewable entries clean (Pitfall 3).
    """
    raw = []
    for entry in entries:
        item = {
            "rule_name": entry.rule_name,
            "from_addr": entry.from_addr,
            "learned_at": entry.learned_at,
        }
        if entry.is_skip:
            item["is_skip"] = True
        if entry.corrected_from_rule:
            item["corrected_from_rule"] = entry.corrected_from_rule
        raw.append(item)
    data = yaml.safe_dump(raw, allow_unicode=True, default_flow_style=False, sort_keys=False)

    tmp = path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(path)


def merge_into_rules(
    rules: list[Rule],
    entries: list[LearnedEntry],
    skip_rules: list[Rule] | None = None,
) -> int:
    """Merge learned entries into the matching rules in-memory. Returns the number of merges.

    Entries with unknown rule_name are skipped without error (D-Review:
    manually editing/deleting learned.yaml is a feature, not a bug).

    is_skip entries (Phase 10, D-02) are not merged into config.rules —
    instead they collect in a synthetic skip rule that is appended to
    skip_rules (if provided).
    """
    count = 0
    learned_skip_addrs: list[str] = []
    for entry in entries:
        if entry.is_skip:
            if entry.from_addr not in learned_skip_addrs:
                learned_skip_addrs.append(entry.from_addr)
            count += 1
            continue
        rule = next((r for r in rules if r.name == entry.rule_name), None)
        if rule is None:
            log.debug(
                "learned.yaml entry for unknown rule '%s' skipped.",
                entry.rule_name,
            )
            continue
        if entry.from_addr not in rule.from_contains:
            rule.from_contains.append(entry.from_addr)
            log.debug(
                "Learned sender '%s' merged into rule '%s'.",
                entry.from_addr,
                entry.rule_name,
            )
        count += 1
    if learned_skip_addrs and skip_rules is not None:
        skip_rules.append(
            Rule(name="Learned Skip (NONE)", skip=True, from_contains=learned_skip_addrs)
        )
    return count


def learn_sender(path: Path, rule: Rule, from_addr: str, dry_run: bool) -> None:
    """Learn a sender address after a successful AI classification (LRN-01, LRN-03).

    Guards (D-09, Dedup, D-03): empty addresses are never learned (poisoning
    protection), already-learned addresses are not written twice, dry-run
    suppresses every write.
    """
    if not from_addr or not from_addr.strip():
        log.info(
            "No sender to learn (empty address) — rule '%s' skipped.",
            rule.name,
        )
        return

    if from_addr in rule.from_contains:
        return

    if dry_run:
        log.info(
            "[DRY-RUN] [AI] Would learn sender '%s' for rule '%s'.",
            from_addr,
            rule.name,
        )
        return

    try:
        entries = load_learned(path)
        entries.append(
            LearnedEntry(
                rule_name=rule.name,
                from_addr=from_addr,
                learned_at=datetime.now().isoformat(timespec="seconds"),
            )
        )
        save_learned(path, entries)
    except Exception as e:
        log.warning(
            "Sender '%s' for rule '%s' could not be learned: %s",
            from_addr,
            rule.name,
            e,
        )
        return

    rule.from_contains.append(from_addr)
    log.info(
        "[AI] Rule '%s': from_contains += '%s' learned.",
        rule.name,
        from_addr,
    )


def format_review(entries: list[LearnedEntry], rules: list[Rule]) -> str:
    """Human-readable overview of all learned entries (--review-learned, LRN-04)."""
    if not entries:
        return "Learned sender rules (learned.yaml):\nNo learned entries."

    folder_by_rule = {rule.name: rule.target_folder for rule in rules}
    lines = ["Learned sender rules (learned.yaml):"]
    for entry in entries:
        target_folder = "INBOX (Skip)" if entry.is_skip else folder_by_rule.get(entry.rule_name, "?")
        date_part = entry.learned_at.split("T")[0] if entry.learned_at else "?"
        line = f"  {entry.from_addr}  -> {entry.rule_name} ({target_folder})  [{date_part}]"
        if entry.corrected_from_rule:
            line += f" [corrected from '{entry.corrected_from_rule}']"
        lines.append(line)
    lines.append(f"{len(entries)} entries total.")
    return "\n".join(lines)
