# Contributing to imap-dispatcher

Thanks for your interest in contributing! This document covers the workflow for
setting up a development environment, running the test suite, and submitting
changes. For general installation and usage, see the [README](README.md).

## Development setup

```bash
git clone https://github.com/stiefenm/imap-dispatcher.git
cd imap-dispatcher

python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

This installs the package in editable mode along with the `dev` extra
(`pytest`, `pytest-mock`). See the README's [Quick Start](README.md#quick-start)
and [Configuration](README.md#configuration) sections for general setup and
config details — they are not repeated here.

## Running the tests

```bash
python -m pytest
```

141 tests, fully offline — no mailbox, no API key, no network needed. The
suite mocks the IMAP connection and the AI provider, so it runs the same way
locally and in CI.

## Testing against a real mailbox (optional)

If you want to exercise the dispatcher end-to-end against a live IMAP server:

```bash
cp config.example.yaml config.yaml
chmod 600 config.yaml
# edit config.yaml: host, username, password, rules ...
```

- Use a **dedicated test mailbox** — never your primary/main account.
- Always start with `--dry-run`: nothing is moved, actions are only logged.
- Secrets can also be provided via environment variables instead of the YAML
  file: `IMAP_PASSWORD` and `MISTRAL_API_KEY` (env overrides YAML when set).
- Never commit `config.yaml` to a Git repo — it contains your mail password
  in plain text.

## Submitting changes

- For larger changes, open an issue first to discuss the approach.
- Pull requests must pass CI (pytest on Python 3.10–3.14).
- Follow the existing code style: stdlib `logging`, `dataclasses`, English
  log/error messages.
- Update `CHANGELOG.md` under the appropriate [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
  category (Added / Changed / Fixed / etc.).
