# Historical deployment acceptance — 2026-11-05

The original installation-specific ledger is retained in private operator records. It is not
part of the public distribution and must not be used as evidence for another user's deployment.

For a new installation, record privately: exact image digest and runtime versions, source
provenance, non-root/read-only restrictions, network permissions, persistence across restart,
off-host encrypted backup and a successful restore rehearsal. Check health and missing-host
alerts separately. Do not publish account identifiers, billing details or archive statistics.

The current source verification and unresolved environment limits are documented in the
[security remediation report](security-remediation-2026-11-07.md). Live Telegram feature tests
require a deliberately selected test account/chat. Synthetic tests are not live acceptance.
