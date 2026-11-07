# Manual security review — 2026-11-07

> Historical pre-fix findings. All findings below have local fixes and regression coverage;
> see [remediation and current verification](security-remediation-2026-11-07.md).
> Original observations below describe the audited pre-fix snapshot, not current behavior.

Superseded by the [expanded security and publication audit](security-audit-2026-11-07.md).
Its separate build-tool review found vulnerable uv outside the lockfile-only advisory check below.

## Verdict and scope

One medium-severity authorization-freshness finding was reproduced locally. No critical or
high-severity finding was confirmed in this review. This is a bounded manual source review,
not a guarantee of security or an external certification. Daybreak and Codex Security scan
tools were not invoked. No application fix, deployment, bot message, or real archive access
was performed. Existing working-tree changes were preserved.

Reviewed application modules, SQL migrations, tests, package pins, Docker/Compose files,
deployment scripts and systemd units. The existing 2026-11-05 review informed regression
checks; its historical live-deployment claims were not revalidated. The OS administrator,
local configuration and process identity remain trusted. Telegram event contents, remote
media metadata and operator-supplied backup bundles cross input boundaries.

## M-01 — Medium: media finalization accepts expired connection authorization

Status: open. Confidence: high for local behavior; remote Telegram revocation was simulated.

Locations: `src/histoire/media.py:251`, `:208`, `:225`, `:279`; `_valid` at `:116`.

Prerequisites: media capture is enabled, a pending file belongs to an initially authorized
connection, and that connection is revoked while a job crosses its cached verification TTL.
Media is disabled by default. The race also exists with the default 60-second TTL when the
job starts near the end of an existing cache entry's lifetime.

`run_once` authorizes once before the download. Chunk checks, pre-rename checks and `_finish`
check database scope/settings but never the age of connection verification and never refresh
it. The shared barrier prevents update ingestion from applying a disconnect during the job.
Consequently the file can be downloaded and permanently marked `ready` after the configured
verification window has elapsed. Previously issued file access is not assumed to be revoked
by Telegram at precisely the same instant as the business connection.

Synthetic reproduction used the existing `MediaTests` fixture and fake transport, with only
temporary storage and four synthetic bytes:

1. Enqueue a media job and prime a 60-second `ConnectionCache` at `NOW - 59`.
2. At `get_file`, set the fake connection to revoked and await 1.1 seconds.
3. Complete the fake stream and run the real worker through finalization.
4. Inspect the media row and explicitly request fresh authorization at `NOW + 2`.

Observed: `state=ready`, `actual_size=4`, one connection lookup before the final explicit
check, and fresh authorization `False`. A separate run with a one-second TTL and a newly
looked-up connection reproduced the same result.

Impact: new local media retention beyond the authorization freshness boundary. This did not
demonstrate disclosure to another Telegram user, access to arbitrary chats, or an unbounded
download. The worker has a 55-second operation timeout. Already stored content is intentionally
retained after disconnect under the ordinary retention policy; this finding concerns new
finalization after expired verification.

Recommendation: refresh expired connection evidence during downloads and immediately before
finalization, persist the refreshed authorization result, and cancel/clean the staged file on
revocation. Check freshness again after awaited work; reuse the notification worker's existing
freshness approach. Add a regression test with a nearly expired default-TTL cache entry.
An in-flight remote request cannot be retroactively undone, but its result need not be retained.

## Verification and coverage limits

- `uv run --locked pytest -ra`: **207 passed, 2 skipped**, 6.85 seconds. Skips: real age round
  trip because age tools were unavailable on PATH; container test because no test image was set.
- Two isolated media-authorization reproductions confirmed M-01; no real Telegram calls.
- OSV `/v1/querybatch`: 30 public PyPI package/version pairs from `uv.lock`, zero returned
  advisories. Only public package coordinates were submitted, no source or private data.
  This does not cover the container OS, Python runtime advisories or unknown vulnerabilities.
- Existing tests exercise owner/chat gates, SQL query boundaries, retention floors, notification
  authorization expiry, hostile backup members, filesystem paths, quotas and recovery.
- Storage-pressure blocking of Telegram commands is explicitly documented in `docs/operations.md`;
  it was treated as an existing operational limitation, not a newly discovered vulnerability.
- No production host/IAM/firewall inspection, live revocation test, container rebuild, or independent
  cryptographic audit. Plaintext local storage and the trust implications of unsigned backup
  provenance remain documented design limits.

Only this report was added to the repository. Application code was not changed.
