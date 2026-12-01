<p align="center">
  <img src="assets/brand/histoire-transparent.png" width="240" alt="l’histoire, written on a parchment scroll">
</p>

<h1 align="center">l’histoire</h1>

<p align="center">A personal Telegram archive, on your own server.</p>

<p align="center">
  <a href="docs/operations.md"><img src="https://img.shields.io/badge/self--hosted-Docker_Compose-8B6239?style=flat-square" alt="Self-hosted with Docker Compose"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square" alt="Python 3.13"></a>
  <a href="docs/implementation-status.md"><img src="https://img.shields.io/badge/status-early_development-B58A52?style=flat-square" alt="Early development"></a>
</p>

<p align="center">
  <a href="#getting-started">Get started</a> ·
  <a href="docs/operations.md">Documentation</a> ·
  <a href="SECURITY.md">Security</a> ·
  <a href="CONTRIBUTING.md">Contribute</a>
</p>

l’histoire saves messages from the private chats your Telegram Business connection allows it
to access. It keeps saved revisions and can notify you when a message changes or disappears.
You can search the archive, export it, and choose how long to keep it.

Each installation belongs to one owner. The archive lives in SQLite and optional local media
files. There is no hosted l’histoire service, telemetry, or public web interface.

## What it does

- Saves incoming business messages and captions, with edit history and deletion records.
- Sends edit and deletion notifications to your private bot chat. Full saved text is optional.
- Downloads ordinary photos, videos, voice messages, video notes, stickers (static, animated, and video), and documents when enabled.
- Captures view-once (self-destructing) media when you reply to it before opening.
- Searches saved revisions and exports them as paginated JSONL.
- Applies retention and storage limits, with explicit pause, resume, and purge controls.
- Creates encrypted offline backups with `age`; restores stay paused until you resume them.

The owner's own edits and the installation bot's private chat are excluded. l’histoire starts
with new eligible events: connecting it does not import your old chat history.

## Several accounts, one bot

An experimental [multi-account mode](docs/multi-account.md) lets your own accounts share
one bot while keeping separate archives. Each account accesses only its own data.
The normal single-account setup below remains available.

## Getting started

You need a Linux server with Docker Compose, a Telegram bot connected to your Telegram
Business account, and your numeric Telegram user ID. Telegram-side permissions determine
which chats the bot can access.

```sh
git clone https://github.com/inevitabledawn/tg-histoire.git
cd tg-histoire
cp config.example.toml config.local.toml
```

Set `owner_id` in `config.local.toml`. Save your bot token in `secrets/bot-token` using an
editor, and make the token and configuration readable by container UID/GID `10001` without
making the token world-readable. The [installation guide](docs/operations.md#docker-setup)
explains the file permissions.

Once those files are ready:

```sh
docker compose build
docker compose up -d
docker compose exec histoire histoire status --config /config/config.toml
```

Open your bot's private chat and send `/start`. Keep one running instance per bot.

Defaults are 30-day retention, a 1 GiB storage budget, event-only notifications, and media
downloads off. Owner-facing bot messages are in Russian; documentation is in English.

## Everyday use

| Command | Purpose |
| --- | --- |
| `/status` | Check capture, cleanup, and delivery status |
| `/search QUERY` | Find saved text and captions |
| `/history REVISION_ID` | Read versions of a message from a search result |
| `/export` | Download a page of saved revisions as JSONL |
| `/settings` or `/menu` | Open account-local settings with inline buttons |
| `/settings own_deletions off` | Silence deletion alerts for messages authored by this account |
| `/settings notifications full_text` | Include saved text in future notifications |
| `/settings media on` | Save future supported attachments |
| `/settings retention forever` | Disable age-based expiry; the storage budget still applies |
| `/chats` | List observed chats |
| `/purge all` | Request a confirmation before deleting the archive |

The [command reference](docs/operations.md#owner-commands) covers per-chat controls,
notification modes, export pagination, and confirmation behavior.

## Privacy and limits

Your server stores plaintext while it is running. Use an encrypted filesystem and protect
host access, the bot token, and backup keys. Encrypted backups do not encrypt the live archive.

l’histoire cannot recover content it never saved. Secret chats, groups and channels are outside
its scope. Disappearing-message timers are not honoured and view-once media is best effort: it
needs the reply flow in [view-once capture](docs/view-once-capture.md) before the message is
opened. Telegram delivery gaps and server downtime can leave gaps in the archive. Notifications
can occasionally be duplicated after an ambiguous network failure.

Purging local data does not remove notifications or exports already sent to Telegram, or
copies in old backups. Review [security boundaries](SECURITY.md) before using real conversations.

## Documentation

| Guide | Contents |
| --- | --- |
| [Installation and operation](docs/operations.md) | Configuration, commands, storage, backups, and upgrades |
| [Server operations](docs/server-operations.md) | Monitoring and optional service automation |
| [Moving servers](docs/server-migration.md) | Migration and rollback without two active pollers |
| [Architecture](docs/architecture.md) | Ingestion, storage, authorization, and cleanup |
| [Implementation status](docs/implementation-status.md) | Current behavior and verification limits |
| [View-once capture](docs/view-once-capture.md) | Reply-based capture, invariants, and limits |
| [Security remediation](docs/security-remediation-2026-11-07.md) | Findings, fixes, and regression checks |

## Development

The project uses Python 3.13, aiogram, and standard-library SQLite. Dependencies are pinned
in `uv.lock`. With Python 3.13 and uv 0.13.4 installed:

```sh
uv sync --locked
uv run --locked pytest
uv run --locked ruff check .
uv run --locked mypy
uv build
```

Tests use synthetic messages and fake Telegram transports. Install `age` and `age-keygen`
to run the encryption round trip. Container verification is opt-in; see
[CONTRIBUTING.md](CONTRIBUTING.md) for the exact command and pull request guidelines.

Own-message deletion filtering uses the saved sender, not the deletion actor (Telegram does not provide it). Messages archived before schema 6 have no saved sender and retain their existing notification behavior. The setting is per account and defaults to `on`.

## License

GNU AGPL-3.0, see [LICENSE](LICENSE). Running your own installation creates no obligations;
anyone offering a modified version over a network has to publish its source. Telegram and the
Bot API remain Telegram's, and view-once capture relies on behavior outside the documented API.
