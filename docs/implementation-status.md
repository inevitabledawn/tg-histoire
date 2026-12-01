# Implementation status

l’histoire is a single-owner Telegram Business archive. The implemented package includes:

- Owner-only private-chat controls and independently verified business connections.
- Automatic capture of accessible private chats, edit history and deletion notifications.
- Owner-only search, history and paginated JSONL export.
- Optional bounded media downloads, disk quotas, retention and confirmed purge.
- SQLite schema migrations, replay receipts, crash recovery and encrypted offline backups.
- Non-root Docker packaging and optional Google Cloud backup/health examples.

Installation-specific history, archive counts, identity and provider/billing records are kept
outside the public documentation. Follow [operations](operations.md), [server operations](server-operations.md)
and [migration](server-migration.md) for deployment procedures.

The [security audit](security-audit-2026-11-07.md) records the pre-fix findings. The
[remediation report](security-remediation-2026-11-07.md) records subsequent changes and fresh
verification. Historical test runs do not certify the current source or a particular host.

This is not a multi-user hosted service. Historical recovery of messages never captured is not
supported. View-once media is captured only through the reply flow described in
[view-once capture](view-once-capture.md). Local storage is plaintext, purge is logical,
backups/delivered Telegram messages can retain copies, and ambiguous delivery may duplicate a
notification. Public release and GitHub configuration are separate from local implementation.
