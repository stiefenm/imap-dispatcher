# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed
- Declare support for Python 3.14: added the 3.14 trove classifier and extended the CI matrix to 3.10–3.14. `requires-python` stays `>=3.10`.

## [2.1.0] - 2026-09-02

### Added
- `feedback_ignore_folders` config option: folders whose contents carry no classification signal for the feedback loop (e.g. a personal work-in-progress folder or `Trash`). A tracked mail found there is discarded from tracking with no `learned.yaml` change, taking precedence over the existing re-learn/skip/un-learn outcomes.

## [2.0.0] - 2026-08-20

Initial public release.

_Prior 1.x versions were internal-only: a substring-rule IMAP dispatcher
without AI classification._

### Added
- Three-tier matching: substring rules → skip rules → AI classification (first matching rule wins)
- AI classification via the Mistral API (`provider: mistral`, default model `mistral-small-latest`), with `ai_language` (`en` | `de`) and graceful degradation to substring-only matching when the AI provider is unreachable
- Auto-learning: successful AI classifications persist the sender as a `from_contains` rule in `learned.yaml`
- Feedback loop: manual corrections to sorted mail are detected and re-learn, skip, or un-learn the affected sender rule, tracked over a 7-day window
- CLI flags: `--dry-run`, `--sort-existing`, `--sort-existing-ai`, `--limit`, `--review-learned`, `--version`
- Environment-variable secrets: `IMAP_HOST`, `IMAP_USERNAME`, `IMAP_PASSWORD`, `MISTRAL_API_KEY` (take precedence over `config.yaml`)
- `private_domains` config option with sensible freemail defaults, excluding personal-domain senders from AI classification
- UID-based state tracking, safe for use alongside other IMAP clients (e.g. Thunderbird) polling the same mailbox in parallel
- systemd `oneshot` service and timer units with security hardening for unattended scheduling
- Installable console script `imap-dispatcher` via `pip install .` (Python 3.10+)
