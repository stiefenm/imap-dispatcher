from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from imapclient import IMAPClient

from imap_dispatcher import imap_ops
from imap_dispatcher.config import Config
from imap_dispatcher.learned import load_learned, save_learned
from imap_dispatcher.match import Rule

log = logging.getLogger(__name__)

MAX_AGE_DAYS = 7  # D-04


@dataclass
class TrackedMove:
    message_id: str
    rule_name: str
    from_addr: str
    target_folder: str
    moved_at: str  # ISO timestamp


def load_tracked(path: Path) -> list[TrackedMove]:
    """Load the tracking file. Missing/corrupted file -> empty list (graceful degradation)."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError) as e:
        log.warning(
            "Tracking file '%s' is corrupted — reinitializing: %s", path, e
        )
        return []
    if not isinstance(data, list):
        return []
    return [TrackedMove(**item) for item in data if isinstance(item, dict)]


def save_tracked(path: Path, entries: list[TrackedMove]) -> None:
    """Write all tracking entries atomically (pattern from state.py/learned.py, mode 0o600).

    0o600 instead of 0o644 (state.json), since entries contain from_addr (T-10-03).
    """
    data = json.dumps([asdict(e) for e in entries], indent=2)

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


def prune_expired(
    entries: list[TrackedMove], now: datetime | None = None
) -> list[TrackedMove]:
    """Remove entries older than MAX_AGE_DAYS (D-04)."""
    now = now or datetime.now()
    cutoff = now - timedelta(days=MAX_AGE_DAYS)
    return [e for e in entries if datetime.fromisoformat(e.moved_at) >= cutoff]


def track_move(
    path: Path,
    message_id: str,
    rule_name: str,
    from_addr: str,
    target_folder: str,
    dry_run: bool,
) -> None:
    """Track a moved message for later correction detection.

    Guard (Pitfall 4): messages without a Message-ID are not tracked (no
    reliable identifier). Dry-run suppresses the write
    (Pitfall 5, [DRY-RUN] [CORRECTION] log).
    """
    if not message_id:
        return

    if dry_run:
        log.info(
            "[DRY-RUN] [CORRECTION] Would create tracking entry for '%s' -> '%s'.",
            from_addr,
            target_folder,
        )
        return

    try:
        entries = load_tracked(path)
        entries.append(
            TrackedMove(
                message_id=message_id,
                rule_name=rule_name,
                from_addr=from_addr,
                target_folder=target_folder,
                moved_at=datetime.now().isoformat(timespec="seconds"),
            )
        )
        save_tracked(path, entries)
    except Exception as e:
        log.warning(
            "Tracking entry for '%s' could not be written: %s",
            from_addr,
            e,
        )


def _apply_correction(
    learned_path: Path,
    entry: TrackedMove,
    found_folder: str,
    folder_to_rule: dict[str, Rule],
    inbox: str,
) -> None:
    """Apply the three-way correction: relearn, NONE/skip (D-02), or unlearn.

    T-10-02: only mutate entries that match the tracking entry's from_addr
    AND rule_name exactly (no poisoning of unrelated entries).
    """
    if not entry.from_addr:
        return

    learned_entries = load_learned(learned_path)
    matching = next(
        (
            e
            for e in learned_entries
            if e.from_addr == entry.from_addr and e.rule_name == entry.rule_name
        ),
        None,
    )

    if found_folder in folder_to_rule:
        new_rule = folder_to_rule[found_folder]
        if matching is not None:
            matching.corrected_from_rule = matching.rule_name
            matching.rule_name = new_rule.name
            save_learned(learned_path, learned_entries)
        log.info(
            "[CORRECTION] Rule relearned: '%s' from '%s' to '%s'.",
            entry.from_addr,
            entry.rule_name,
            new_rule.name,
        )
    elif found_folder == inbox:
        if matching is not None:
            matching.corrected_from_rule = matching.rule_name
            matching.rule_name = "NONE (Skip)"
            matching.is_skip = True
            save_learned(learned_path, learned_entries)
        log.info(
            "[CORRECTION] NONE classification: '%s' stays in INBOX from now on (was '%s').",
            entry.from_addr,
            entry.rule_name,
        )
    else:
        if matching is not None:
            learned_entries.remove(matching)
            save_learned(learned_path, learned_entries)
        log.info(
            "[CORRECTION] Rule removed: '%s' (was '%s', now in unmapped folder '%s').",
            entry.from_addr,
            entry.rule_name,
            found_folder,
        )


def scan_for_corrections(
    client: IMAPClient,
    config: Config,
    tracking_path: Path,
    learned_path: Path,
    existing_folders: set[str],
    dry_run: bool,
) -> None:
    """Check tracked messages for manual corrections (FBK-01..FBK-04).

    Batched-per-folder presence check (Pitfall 2): exactly one
    SELECT + SEARCH SINCE + FETCH ENVELOPE per target folder, instead of one
    per tracking entry. The expensive folder-by-folder search (D-05) only
    runs once absence is confirmed.
    """
    entries = load_tracked(tracking_path)
    entries = prune_expired(entries)
    if not entries:
        save_tracked(tracking_path, entries)
        return

    folder_to_rule = {r.target_folder: r for r in config.rules if r.target_folder}
    ignored_folders = set(config.feedback_ignore_folders)

    by_folder: dict[str, list[TrackedMove]] = {}
    for entry in entries:
        by_folder.setdefault(entry.target_folder, []).append(entry)

    since = date.today() - timedelta(days=MAX_AGE_DAYS)
    surviving: list[TrackedMove] = []

    for target_folder, group in by_folder.items():
        present_ids = imap_ops.list_recent_message_ids(client, target_folder, since)
        for entry in group:
            if entry.message_id in present_ids:
                surviving.append(entry)
                continue

            search_scope = existing_folders - {entry.target_folder}
            found_folder = imap_ops.find_message_across_folders(
                client, search_scope, entry.message_id
            )

            if found_folder is None:
                log.debug(
                    "Message (Message-ID '%s', rule '%s') no longer found in any "
                    "folder — tracking entry discarded, no learned.yaml change.",
                    entry.message_id,
                    entry.rule_name,
                )
                continue

            if found_folder in ignored_folders:
                log.info(
                    "[CORRECTION] Folder '%s' is ignored (feedback_ignore_folders): '%s' "
                    "(rule '%s') carries no classification signal — no learned.yaml change.",
                    found_folder,
                    entry.from_addr,
                    entry.rule_name,
                )
                continue

            if dry_run:
                log.info(
                    "[DRY-RUN] [CORRECTION] Would apply correction for '%s': '%s' -> '%s'.",
                    entry.from_addr,
                    entry.rule_name,
                    found_folder,
                )
                surviving.append(entry)
                continue

            _apply_correction(learned_path, entry, found_folder, folder_to_rule, config.inbox)

    save_tracked(tracking_path, surviving)
