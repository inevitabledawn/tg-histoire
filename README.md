# Histoire

A self-hosted personal Telegram archive project. Each instance is intended to serve one explicitly configured owner, with no centralized message processing or telemetry.

## Status

Planning only. This repository contains the [original project concept](telegram-private-archive-concept.md) in Russian. No bot, installation workflow, or security audit exists yet. The repository is private; a public release and its license remain future decisions.

## Planned scope

- Archive messages and captions from selected personal chats through Telegram business bot connections.
- Preserve edit history and notify the owner about edits and deletions.
- Enforce owner and connection authorization at every access boundary.
- Add optional ordinary media storage, quotas, retention, and explicit archive deletion.

The proposed stack is Python, aiogram, long polling, SQLite, and Docker Compose. Dependencies and supported Telegram capabilities must be verified before implementation.

## Milestones

1. Personal prototype: text, revisions, deletion events, strict owner checks, and self-hosted installation.
2. Reliable archive: media, storage limits, cleanup, crash recovery, and backups.
3. Public release: installation and upgrade documentation, security tests, independent review, license, and vulnerability reporting process.

## Privacy and limits

Never commit bot tokens, credentials, message exports, databases, media, or backups. Local data belongs outside tracked source files; common runtime paths are excluded by `.gitignore`.

The planned bot cannot recover messages it never saved. Secret chats, groups, channels, and guaranteed capture of one-time media are outside the initial scope. Full archive completeness and end-to-end encryption are not promised. See the concept for the proposed threat model and data lifecycle.
