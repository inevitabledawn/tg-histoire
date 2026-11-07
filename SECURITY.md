# Security

## Reporting a vulnerability

Do not post exploit details, credentials, or private archive content in a public issue.

If the repository's Security tab offers **Report a vulnerability**, use it to send a private
report. If that option is unavailable, open an issue asking for a private reporting channel.
Include no vulnerability details in that initial request. Wait for a private channel before
sending a reproduction.

A useful report includes the affected commit or version, prerequisites, expected and actual
behavior, and a minimal reproduction using synthetic data. Describe what an attacker could
read, change, or prevent. Never send a real archive, bot token, or backup private key.

## Supported code

Security fixes target the current `main` branch. Histoire is in early development and does
not maintain separate long-term support branches. Back up your archive before upgrading and
follow the [upgrade instructions](docs/operations.md#restore-and-upgrade).

## Boundaries

Each installation has one configured owner. Owner commands and archive reads belong in that
owner's private bot chat. Business connection permissions and local capture settings restrict
which conversations can be saved. Connection checks use a bounded cache, so a remote
revocation may not take effect until the cached verification expires.

The host administrator, filesystem, bot token, owner account, and Telegram are trusted.
The live SQLite database and media files are plaintext. Use encrypted storage and restrict
host access. Offline `age` backups are encrypted, but anyone who knows the public recipient
can create an encrypted bundle: encryption alone does not identify its author.

Local purges do not erase notifications or exports already sent to Telegram, external
backups, or filesystem snapshots. Logical deletion is not guaranteed physical erasure.

## Verification

The [remediation report](docs/security-remediation-2026-11-07.md) records local findings,
fixes, tests, and remaining limits. Automated checks use synthetic data. They do not certify
an operator's deployment or guarantee complete message capture.
