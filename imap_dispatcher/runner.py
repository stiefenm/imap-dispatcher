from __future__ import annotations

import logging
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from imapclient import IMAPClient, SocketTimeout
from imapclient.exceptions import (
    CapabilityError,
    IllegalStateError,
    InvalidCriteriaError,
    LoginError,
)

from imap_dispatcher.config import Config, load_config
from imap_dispatcher.state import State
from imap_dispatcher import feedback
from imap_dispatcher import imap_ops
from imap_dispatcher import learned
from imap_dispatcher import mistral
from imap_dispatcher.match import decode_subject, extract_addresses, extract_display_names

log = logging.getLogger(__name__)

RETRY_DELAYS = [5, 15, 45]
PERMANENT_ERRORS = (LoginError, CapabilityError, IllegalStateError, InvalidCriteriaError)

_logging_configured = False


def setup_logging(log_file: str) -> None:
    global _logging_configured
    if _logging_configured:
        return
    _logging_configured = True
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(formatter)
    root.addHandler(stdout_handler)

    if log_file:
        try:
            file_handler = RotatingFileHandler(
                log_file, maxBytes=1_048_576, backupCount=3
            )
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)
        except (OSError, PermissionError) as e:
            print(
                f"Warning: log file '{log_file}' not writable: {e}",
                file=sys.stderr,
            )


def run(
    client: IMAPClient,
    config: Config,
    state_path: Path,
    dry_run: bool = False,
    ai_enabled: bool = False,
    mistral_client=None,
    learned_path: Path | None = None,
    tracking_path: Path | None = None,
) -> None:
    """Run one filter pass. Client is supplied via dependency injection."""
    state = State.load(state_path)
    current_uidvalidity = imap_ops.select_inbox(client, config.inbox)

    # First run: don't sort the whole inbox retroactively, start at the
    # current highest UID instead.
    if state.uidvalidity is None:
        log.info("First run — initializing state without retroactive sorting.")
        highest = imap_ops.search_all(client)
        state.uidvalidity = current_uidvalidity
        state.last_uid = max(highest) if highest else 0
        state.save(state_path)
        return

    # UIDVALIDITY reset (REF-03): reinitialize state and stop immediately.
    if state.uidvalidity != current_uidvalidity:
        log.warning(
            "UIDVALIDITY changed (%s -> %s) — state is being reset, "
            "no retroactive sorting.",
            state.uidvalidity,
            current_uidvalidity,
        )
        highest = imap_ops.search_all(client)
        state.uidvalidity = current_uidvalidity
        state.last_uid = max(highest) if highest else 0
        state.save(state_path)
        return

    existing_folders = imap_ops.get_existing_folders(client)
    message_uids, response = imap_ops.fetch_new_envelopes(client, state.last_uid)

    # Feedback scan (D-06): runs on every normal filter pass, even without new
    # mail. The scan may select other folders — INBOX must be reselected
    # afterward before the tier 1/2/3 loop continues (Pitfall 1).
    if tracking_path is not None:
        feedback.scan_for_corrections(
            client, config, tracking_path, learned_path, existing_folders, dry_run
        )
        imap_ops.select_inbox(client, config.inbox)

    if not message_uids:
        log.info("No new messages (since UID %d).", state.last_uid)
        return

    log.info(
        "Checking %d new message(s) since UID %d.",
        len(message_uids),
        state.last_uid,
    )

    moves: dict[str, list[int]] = {}
    highest_processed = state.last_uid

    for uid, data in response.items():
        highest_processed = max(highest_processed, uid)
        envelope = data[b"ENVELOPE"]

        # Tier 1: substring rules — first matching rule wins.
        matched = False
        for rule in config.rules:
            if rule.matches(envelope):
                matched = True
                if rule.target_folder not in existing_folders:
                    log.warning(
                        "Target folder '%s' does not exist — skipped "
                        "(rule '%s')",
                        rule.target_folder,
                        rule.name,
                    )
                    break
                if dry_run:
                    log.info(
                        "[DRY-RUN] Rule '%s' matches UID %d ('%s') -> %s",
                        rule.name,
                        uid,
                        decode_subject(envelope.subject),
                        rule.target_folder,
                    )
                else:
                    log.info(
                        "Rule '%s' matches UID %d ('%s') -> %s",
                        rule.name,
                        uid,
                        decode_subject(envelope.subject),
                        rule.target_folder,
                    )
                moves.setdefault(rule.target_folder, []).append(uid)
                if rule.mark_seen and not dry_run:
                    client.add_flags(uid, [b"\\Seen"])
                break  # first matching rule wins
        if matched:
            continue

        # Tier 2: skip rules — prevent the LLM call for known senders.
        skipped = False
        for rule in config.skip_rules:
            if rule.matches(envelope):
                log.info(
                    "Skip rule '%s' matches UID %d — no LLM call",
                    rule.name,
                    uid,
                )
                skipped = True
                break
        if skipped:
            continue

        # Tier 3: AI classification, only if Mistral was reachable at startup.
        if ai_enabled:
            from_addrs = extract_addresses(envelope.from_)
            from_names = extract_display_names(envelope.from_)
            subject = decode_subject(envelope.subject)
            has_unsub, snippet = imap_ops.fetch_body_context(client, uid)
            target_folder, rule_name = mistral.classify(
                mistral_client,
                config.ai.model,
                from_addrs[0] if from_addrs else "",
                from_names[0] if from_names else "",
                subject,
                config.rules,
                existing_folders,
                has_unsubscribe=has_unsub,
                body_snippet=snippet,
                private_domains=config.private_domains,
                language=config.ai_language,
            )
            if target_folder:
                if target_folder not in existing_folders:
                    log.warning(
                        "Target folder '%s' does not exist — skipped "
                        "(rule '%s')",
                        target_folder,
                        rule_name,
                    )
                else:
                    if dry_run:
                        log.info(
                            "[DRY-RUN] [AI] Would move UID %d to '%s'",
                            uid,
                            target_folder,
                        )
                    else:
                        log.info(
                            "Rule '%s' [AI] matches UID %d ('%s') -> %s",
                            rule_name,
                            uid,
                            subject,
                            target_folder,
                        )
                        moves.setdefault(target_folder, []).append(uid)
                    if learned_path is not None:
                        matched_rule = next(
                            (
                                r
                                for r in config.rules
                                if r.name == rule_name and r.target_folder == target_folder
                            ),
                            None,
                        )
                        if matched_rule is not None:
                            from_addr = from_addrs[0] if from_addrs else ""
                            learned.learn_sender(learned_path, matched_rule, from_addr, dry_run)
                            if tracking_path is not None:
                                message_id = (
                                    " ".join(envelope.message_id.decode("utf-8", errors="replace").split())
                                    if envelope.message_id
                                    else None
                                )
                                if message_id:
                                    feedback.track_move(
                                        tracking_path, message_id, rule_name,
                                        from_addr, target_folder, dry_run,
                                    )
            else:
                log.info("No AI classification found for UID %d.", uid)

    if not dry_run:
        if moves:
            sorted_batches = sorted(moves.items(), key=lambda item: min(item[1]))
            for i, (folder, uids) in enumerate(sorted_batches):
                imap_ops.move_messages(client, uids, folder)
                if i + 1 < len(sorted_batches):
                    state.last_uid = min(sorted_batches[i + 1][1]) - 1
                else:
                    state.last_uid = highest_processed
                state.save(state_path)
                log.info("State updated: last_uid=%d", state.last_uid)
        else:
            state.last_uid = highest_processed
            state.save(state_path)
            log.info("State updated: last_uid=%d", state.last_uid)
    else:
        for folder, uids in moves.items():
            log.info(
                "[DRY-RUN] Would move %d message(s) to '%s'.",
                len(uids),
                folder,
            )
        if moves:
            log.info("[DRY-RUN] Summary:")
            total = 0
            for folder, uids in moves.items():
                log.info("  %d message(s) -> '%s'", len(uids), folder)
                total += len(uids)
            log.info(
                "  %d message(s) total. No changes made.",
                total,
            )
        else:
            log.info(
                "[DRY-RUN] No messages to move. "
                "No changes made."
            )


def run_sort_existing(
    client: IMAPClient,
    config: Config,
    dry_run: bool = False,
    ai_enabled: bool = False,
    mistral_client=None,
    learned_path: Path | None = None,
    limit: int | None = None,
    tracking_path: Path | None = None,
) -> None:
    """Check all existing INBOX mail against the rules and sort it."""
    imap_ops.select_inbox(client, config.inbox)
    existing_folders = imap_ops.get_existing_folders(client)
    all_uids = imap_ops.search_all(client)

    if not all_uids:
        log.info("INBOX is empty.")
        return

    if limit is not None:
        all_uids = all_uids[-limit:]
        log.info(
            "Checking the last %d message(s) in INBOX (--limit %d).",
            len(all_uids),
            limit,
        )
    else:
        log.info("Checking %d existing message(s) in INBOX.", len(all_uids))

    moves: dict[str, list[int]] = {}
    batch_size = 50
    processed = 0
    total_uids = len(all_uids)
    for i in range(0, len(all_uids), batch_size):
        batch = all_uids[i : i + batch_size]
        response = client.fetch(batch, ["ENVELOPE"])
        for uid, data in response.items():
            envelope = data[b"ENVELOPE"]
            matched = False
            for rule in config.rules:
                if rule.matches(envelope):
                    matched = True
                    if rule.target_folder not in existing_folders:
                        log.warning(
                            "Target folder '%s' does not exist — skipped "
                            "(rule '%s')",
                            rule.target_folder,
                            rule.name,
                        )
                        break
                    moves.setdefault(rule.target_folder, []).append(uid)
                    if rule.mark_seen and not dry_run:
                        client.add_flags(uid, [b"\\Seen"])
                    break

            if not matched and ai_enabled:
                skipped = False
                for rule in config.skip_rules:
                    if rule.matches(envelope):
                        log.info(
                            "Skip rule '%s' matches UID %d — no LLM call",
                            rule.name,
                            uid,
                        )
                        skipped = True
                        break

                if not skipped:
                    from_addrs = extract_addresses(envelope.from_)
                    from_names = extract_display_names(envelope.from_)
                    subject = decode_subject(envelope.subject)
                    has_unsub, snippet = imap_ops.fetch_body_context(client, uid)
                    if dry_run:
                        unsub_tag = " [UNSUB]" if has_unsub else ""
                        kw_tag = " kw=[" + snippet + "]" if snippet else ""
                        log.info(
                            "[DRY-RUN] UID %d '%s' <%s> subj='%s'%s%s",
                            uid,
                            from_names[0] if from_names else "",
                            from_addrs[0] if from_addrs else "",
                            subject,
                            unsub_tag,
                            kw_tag,
                        )
                    target_folder, rule_name = mistral.classify(
                        mistral_client,
                        config.ai.model,
                        from_addrs[0] if from_addrs else "",
                        from_names[0] if from_names else "",
                        subject,
                        config.rules,
                        existing_folders,
                        has_unsubscribe=has_unsub,
                        body_snippet=snippet,
                        private_domains=config.private_domains,
                        language=config.ai_language,
                    )
                    if target_folder:
                        if target_folder not in existing_folders:
                            log.warning(
                                "Target folder '%s' does not exist — skipped "
                                "(rule '%s')",
                                target_folder,
                                rule_name,
                            )
                        else:
                            if dry_run:
                                log.info(
                                    "[DRY-RUN] [AI] -> %s",
                                    target_folder,
                                )
                            else:
                                log.info(
                                    "Rule '%s' [AI] matches UID %d ('%s') -> %s",
                                    rule_name,
                                    uid,
                                    subject,
                                    target_folder,
                                )
                            moves.setdefault(target_folder, []).append(uid)
                            if learned_path is not None:
                                matched_rule = next(
                                    (
                                        r
                                        for r in config.rules
                                        if r.name == rule_name
                                        and r.target_folder == target_folder
                                    ),
                                    None,
                                )
                                if matched_rule is not None:
                                    from_addr = from_addrs[0] if from_addrs else ""
                                    learned.learn_sender(
                                        learned_path, matched_rule, from_addr, dry_run
                                    )
                                    if tracking_path is not None and not dry_run:
                                        message_id = (
                                            " ".join(envelope.message_id.decode("utf-8", errors="replace").split())
                                            if envelope.message_id
                                            else None
                                        )
                                        if message_id:
                                            feedback.track_move(
                                                tracking_path, message_id, rule_name,
                                                from_addr, target_folder, dry_run,
                                            )

            processed += 1
            if ai_enabled and (processed % 10 == 0 or processed == total_uids):
                log.info(
                    "AI sorting: %d/%d messages processed",
                    processed,
                    total_uids,
                )

    if not moves:
        log.info("No existing messages match the rules.")
        return

    total = sum(len(uids) for uids in moves.values())

    if dry_run:
        log.info("[DRY-RUN] Summary of existing mail:")
        for folder, uids in moves.items():
            log.info("  %d message(s) -> '%s'", len(uids), folder)
        log.info(
            "  %d message(s) total. No changes made.", total
        )
    else:
        for folder, uids in moves.items():
            imap_ops.move_messages(client, uids, folder)
        log.info("%d existing message(s) sorted.", total)


def main(config_path: str = "config.yaml", dry_run: bool = False,
         sort_existing: bool = False, sort_existing_ai: bool = False,
         limit: int | None = None) -> int:
    """Entry point: load config, establish IMAP connection, start filter pass."""
    config = load_config(Path(config_path))
    setup_logging(config.log_file)
    state_path = Path(config.state_file)
    timeout = SocketTimeout(connect=30, read=120)

    # Load learned sender rules and merge them into the rules in memory
    # (LRN-01), so tier 1 already matches learned senders without an LLM
    # call. is_skip entries (Phase 10, D-02) go into config.skip_rules
    # instead of config.rules.
    learned_path = Path(config_path).parent / "learned.yaml"
    learned_entries = learned.load_learned(learned_path)
    tracking_path = Path(config_path).parent / "feedback_tracking.json"
    merged_count = learned.merge_into_rules(config.rules, learned_entries, skip_rules=config.skip_rules)
    if merged_count > 0:
        log.info("Loaded %d learned rule(s) from %s.", merged_count, learned_path)

    ai_enabled = False
    mistral_client = None
    has_ai_rules = any(rule.ai_description for rule in config.rules)
    if has_ai_rules and config.ai.api_key:
        from mistralai.client import Mistral
        mistral_client = Mistral(api_key=config.ai.api_key, timeout_ms=30_000)
        ai_enabled = mistral.health_check(mistral_client, config.ai.model)

    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            with IMAPClient(config.host, ssl=True, timeout=timeout) as client:
                client.login(config.username, config.password)
                if sort_existing_ai:
                    if not ai_enabled:
                        log.warning(
                            "AI unavailable — falling back to substring "
                            "rules only for --sort-existing-ai"
                        )
                    run_sort_existing(
                        client, config, dry_run, ai_enabled=ai_enabled,
                        mistral_client=mistral_client,
                        learned_path=learned_path, limit=limit,
                        tracking_path=tracking_path,
                    )
                elif sort_existing:
                    run_sort_existing(client, config, dry_run,
                                     mistral_client=mistral_client,
                                     learned_path=learned_path, limit=limit)
                else:
                    run(
                        client, config, state_path, dry_run,
                        ai_enabled=ai_enabled, mistral_client=mistral_client,
                        learned_path=learned_path,
                        tracking_path=tracking_path,
                    )
                return 0
        except PERMANENT_ERRORS as e:
            log.error("Permanent error (no retry): %s", e)
            return 1
        except Exception as e:
            if attempt < len(RETRY_DELAYS):
                delay = RETRY_DELAYS[attempt]
                log.warning(
                    "Attempt %d/%d failed: %s — next attempt in %ds",
                    attempt + 1,
                    len(RETRY_DELAYS) + 1,
                    e,
                    delay,
                )
                time.sleep(delay)
            else:
                log.error(
                    "All %d attempts failed. Last error: %s",
                    len(RETRY_DELAYS) + 1,
                    e,
                )
                return 1
    return 1
