# Contributing

Bug reports, documentation fixes, and focused pull requests are welcome. Discuss changes
to capture behavior, storage format, or authorization before building a large feature.
l’histoire serves one owner per installation; changes should preserve that boundary.

## Local setup

Use Python 3.13 and uv 0.13.4. CI runs native tests on 3.13.11 and the production
container on 3.13.18. Install `age` and `age-keygen` for encrypted backup tests.

```sh
uv sync --locked
uv run --locked pytest -ra
uv run --locked ruff check .
uv run --locked mypy
uv build
```

To include the Docker test, start a local Docker daemon and run:

```sh
docker build -t histoire:test .
HISTOIRE_TEST_IMAGE=histoire:test uv run --locked pytest -ra
```

The container test creates a disposable volume and removes it afterward. It uses synthetic
content, no network, and no bot token. Other tests use temporary directories and fake Telegram
transports. Do not point tests at an existing archive or a live bot.

## Pull requests

Explain the problem, what changes for the user, and how you checked it. Keep unrelated
cleanup in a separate change. Add a regression test when fixing behavior, especially at
an authorization, retention, filesystem, or restore boundary.

Use English for code, comments, and documentation. Bot responses are currently in Russian.
Update the operator guide when changing commands or configuration. Schema changes need a
migration and tests for existing installations and supported backup versions.

View-once capture depends on Telegram behavior outside the documented API. Read
[docs/view-once-capture.md](docs/view-once-capture.md) and leave the `TOS-GRAY` blocks intact
unless you have live evidence that the behavior changed.

## Reporting bugs

Include the commit or version, installation method, expected behavior, and a small
reproduction. Use invented messages and identifiers. Remove tokens, personal information,
chat contents, and filesystem paths that identify someone from logs and screenshots.
Never attach a real database, media archive, backup key, or private configuration.

For a vulnerability, follow [SECURITY.md](SECURITY.md) before opening a public issue.
