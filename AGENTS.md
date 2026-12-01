# Agent notes

Read [CONTRIBUTING.md](CONTRIBUTING.md) before changing code. Python 3.13 with uv; the
checks are `uv run --locked pytest -ra`, `uv run --locked ruff check .` and
`uv run --locked mypy`.

## Protected: view-once (self-destructing) capture — TOS gray zone

Telegram does not hand self-destructing media to a business bot. Histoire saves it only when
the owner replies to the message before opening it: the reply re-delivers the hidden media in
`reply_to_message`. This relies on Telegram behavior that the Bot API documents only in
passing, so the feature is deliberately small and inert.

- Spec, invariants and test map: [docs/view-once-capture.md](docs/view-once-capture.md).
- Every touch point carries a `TOS-GRAY` comment; grep for it before editing shared media code.
- Do not move it into the general media path or add Telegram calls (forward, copy, re-upload)
  without live verification. Keep dedupe, the `urgent` download priority and the
  no-`reply_to_message` early exit.
- If Telegram changes the behavior, degrade quietly: still archive the reply, skip the media.

## Everything else

Capture behavior, storage format and authorization changes are worth discussing before a large
change. Keep unrelated cleanup out of a pull request. Schema changes need a migration plus
existing-installation and backup-version tests. Do not point tests at a live bot or a real
archive.
