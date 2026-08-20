from __future__ import annotations

import argparse
from pathlib import Path

from imap_dispatcher import __version__, learned
from imap_dispatcher.config import load_config
from imap_dispatcher.runner import main


def cli() -> None:
    parser = argparse.ArgumentParser(
        prog="imap-dispatcher",
        description="Rule-based IMAP mail dispatcher with AI classification",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=__version__,
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        metavar="PATH",
        help="Path to config.yaml (default: config.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Only log moves, do not execute them",
    )
    parser.add_argument(
        "--sort-existing",
        action="store_true",
        help="Check all existing INBOX mail against the rules and sort it",
    )
    parser.add_argument(
        "--sort-existing-ai",
        action="store_true",
        help=(
            "Like --sort-existing, but including AI classification for mail "
            "without a substring match (opt-in, slower due to ~2.6s per mail)"
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Process only the last N mails (for --sort-existing / --sort-existing-ai)",
    )
    parser.add_argument(
        "--review-learned",
        action="store_true",
        help="Show learned sender rules (audit)",
    )
    args = parser.parse_args()

    if args.review_learned:
        config = load_config(Path(args.config))
        learned_path = Path(args.config).parent / "learned.yaml"
        entries = learned.load_learned(learned_path)
        print(learned.format_review(entries, config.rules))
        raise SystemExit(0)

    raise SystemExit(
        main(
            config_path=args.config,
            dry_run=args.dry_run,
            sort_existing=args.sort_existing,
            sort_existing_ai=args.sort_existing_ai,
            limit=args.limit,
        )
    )


if __name__ == "__main__":
    cli()
