# Manual security audit — 2026-11-08

> Follow-up: both findings below have local fixes and regression coverage. See
> [the remediation record](security-remediation-2026-11-08.md). This report and its
> snapshot describe the original, pre-fix state; the historical reproduction script
> is intended for that state and is not a post-fix verification command.

**Verdict: do not label the current multi-account build a final release yet.**
Two reproducible availability/correctness defects remain open. No cross-account archive
read or owner-command bypass was demonstrated in the reviewed paths and synthetic tests.
This is a manual working-tree audit, not a guarantee that no vulnerabilities exist.

## Target and authority

Base HEAD: `a23fec2ece6a6e4bd9398cc0d5800bb08edb6955`, plus the current uncommitted runtime,
configuration, CLI, multi-account router, tests, and previously untracked fleet prototype.
The source snapshot hashes are in [the snapshot manifest](security-audit-2026-11-08/snapshot.json).
The earlier dirty changes were preserved. This audit adds evidence and a report only;
it does not fix the findings, commit, push, deploy, or switch running bots.

Codex Security and Daybreak were not used for this manual audit. Local private configuration,
credentials, sessions, real correspondence, archives, and production services were excluded.
Network reads were limited to public package vulnerability metadata and its documentation.
Reproductions use synthetic IDs, temporary directories, and fake Telegram transports.

## Findings

### AUDIT-01 — P2 / medium: unavailable unbound connection terminates ingestion

**Status:** confirmed locally; open. **Impact:** availability of the shared bot.

`AccountRouter.get_business_connection` at `src/histoire/multi.py:44` uses an inner
`ConnectionCache`. If Telegram reports `ConnectionUnavailable`, that cache returns a disabled
sentinel with `owner_id=0`. For a connection without an existing local binding, the router
passes the sentinel to its outer connection cache. That cache rejects owner zero in
`src/histoire/access.py` with `AccessError("invalid_connection_response")`.

The poller retries SQLite and transient Telegram failures, but does not catch this error.
`run_accounts` propagates the failed polling task and cancels the other account tasks.
The offset has not advanced, so a restart can encounter the same update again.

**Prerequisite:** a queued business event or connection update whose connection has no
local binding and is unavailable through the connection lookup. This can arise during a
backlog/revocation race or a connection lookup rejected by Telegram. The synthetic test proves
the exception path; it does not establish that an arbitrary external user can reliably force
Telegram to produce this state. There is no demonstrated data disclosure.

**Reproduction:** run the accompanying offline script. Its first case calls the actual router
with a transport raising `ConnectionUnavailable`; it asserts the unexpected `AccessError`.
The runtime propagation and cancellation are visible in `runtime.py:255-274`.

**Required correction:** preserve an unavailable result across the nested cache boundary
without representing it as an invalid successful response. Ignore an unbound unavailable
connection safely; retain cancellation/disabled-state handling for previously bound accounts.
Add an end-to-end test that continues processing another account after this event.

### AUDIT-02 — P2 / medium: changing account count can break replay recovery

**Status:** confirmed locally; open. **Impact:** availability after account configuration changes.

`run_accounts` chooses a different apply path when the configured account count is one
(`src/histoire/runtime.py:212`). A single-account connection update is stored with the original
`ConnectionEvent` identity. With multiple accounts, `AccountRouter.apply` converts the same
update into `IgnoredEvent("connection_verified")` (`src/histoire/multi.py:91`).

If a connection update was committed before a shutdown but not yet acknowledged by the next
poll, it is legitimately delivered again. Adding a second account before restarting causes
the first account's existing receipt to conflict with the new event identity. Storage raises
`IdentityConflict("update_identity_conflict")`, stopping ingestion rather than recognizing a
replay. The receipt is retained across restart; merely restarting does not resolve the conflict.
The reverse account-count transition has the same identity mismatch by source inspection;
the executable reproduction covers one to two accounts.

**Prerequisites:** an unacknowledged committed connection update and an account-count change
between runs. No attacker or stolen credentials are required. No archive disclosure was found.

**Reproduction:** the script commits a `ConnectionEvent` through the actual single-account
runtime component, closes it, reopens the database with two account components and the router,
then replays the exact same event and asserts `IdentityConflict`.

**Required correction:** keep receipt identity derived from the original normalized update
independently of account count. Keep verified connection state separate from receipt identity;
do not restore trust in stale update payloads just to make identities match. Test both
one-to-two and two-to-one transitions, including an old database with existing receipts.

## Coverage and evidence

| Surface | Inspection and checks | Result / limit |
| --- | --- | --- |
| Owner controls | `access`, `commands`, `storage`, `runtime`, `multi`; sender/private-chat/owner checks and callbacks | No demonstrated command bypass; explicit account allowlist and per-owner destination remain enforced |
| Account separation | Separate DB identities, connection bindings, cache invalidation, matching chat/message IDs, media, export, search, purge nonces, replay | Existing isolation tests pass; two failure paths above are not covered by the original suite |
| Telegram transport | Update normalization, API error handling, polling offsets, file URLs, redirects, upload limits, sanitized errors | No demonstrated SSRF or token-bearing error leak; live Telegram behavior not exercised |
| Storage and queries | SQLite transactions, parameter binding, capture windows, owner edits, receipts, bounded search/export | No demonstrated SQL injection or cross-account query; local DB/filesystem are trusted |
| Media and notifications | Queue caps, byte limits, reservations, reauthorization, purge barrier, retry/delivery destinations | Existing synthetic tests pass, including revocation, expiry, recovery, and deletion media |
| Purge and retention | Hashed expiring one-use confirmations, scope checks, cleanup jobs, restore pauses | Existing tests pass; deletion is logical and excludes prior Telegram copies/backups |
| Backup and restore | Encrypted round trip, schema allowlist, traversal/symlinks, sparse/oversized tar metadata, streaming budget, deadlines | Tests pass with real local `age`; no real archive opened |
| Fleet prototype | Registry allowlist, command dispatch, subprocess arguments, process ownership, owner UI checks, local socket permissions | Read-only review and existing tests; same OS user is trusted; prototype is still packaged |
| Configuration and deployment | Strict TOML/IDs, token file handling, locks, Docker/Compose, CI, host backup/health scripts | No demonstrated secret publication; server configuration and container runtime remain unverified |
| Dependencies | Release-specific PyPI vulnerability metadata for 30 registry packages from `uv.lock`, plus hatchling and uv | 32/32 checked, zero reported advisories at audit time; not a malware/source audit or OS CVE scan |
| Repository secret checks | Common Telegram/GitHub/AWS tokens, private-key headers, age private keys; current nonignored text and reachable Git-history text blobs | 86 current files and 73 historical blobs checked, zero pattern matches; no entropy or binary/image metadata audit |
| Packaging | Fresh source distribution and wheel; private-path exclusions and ignore probes | 77 sdist entries, 29 wheel entries; no matching private paths; five ignore probes pass |

The dependency lookup used the release-specific endpoint described in the
[PyPI JSON API documentation](https://docs.pypi.org/api/json/#get-a-release).
Full package names, versions, status, and returned advisory lists are in
[dependencies.json](security-audit-2026-11-08/dependencies.json).
Installed versions matched 29 lockfile packages available on this platform; the
platform-specific package absent here was still included in the advisory lookup.

Verification executed:

- `PATH=/tmp/histoire-tools:$PATH .venv/bin/pytest -ra --tb=short`: **234 passed, 1 skipped**.
- `.venv/bin/ruff check src tests`: passed.
- `.venv/bin/mypy src/histoire`: passed, 20 source files.
- `git diff --check`: passed.
- `uvx --from uv==0.13.4 uv build --no-sources`: source distribution and wheel built.
- Both audit reproductions: confirmed the expected defects, using no credentials or network.

The container test was skipped because no local Docker daemon was available. The Docker CLI
exists, but its configured socket does not. Existing CI configuration is not evidence of a
successful run for this uncommitted snapshot.

## Reproduce the findings

From the project root with its existing environment:

```sh
.venv/bin/python docs/security-audit-2026-11-08/reproduce.py
```

Expected current output:

```text
AUDIT-01 confirmed: unavailable unbound connection raises uncaught AccessError
AUDIT-02 confirmed: replay after adding second account raises IdentityConflict
```

This script asserts the **presence of defects**, not their remediation. After a fix, replace
these assertions with regression tests for successful safe continuation. It stores no real
Telegram information and removes its temporary databases on exit.

## Accepted boundaries and release follow-ups

- One token, process, and host user can access all configured archives. This design provides
  application-level separation for one person's accounts, not isolation for unrelated customers.
- Revocation remains bounded by the cache TTL without a delivered connection update. An already
  initiated external send cannot be recalled. Telegram and the host administrator are trusted.
- Storage pressure deliberately pauses the shared poller, including Telegram control commands.
  This is documented in operations; SQLite free pages do not immediately shrink the database.
  Extended pauses can lose Telegram events after upstream retention expires.
- The multi-account implementation is still a local prototype. Shipped Compose health checks,
  host backup, and host monitoring target the single-account configuration. They require an
  explicit multi-account deployment plan before treating this as a finished server release.
- `SECURITY.md` still describes one owner per installation; update it when promoting the new
  mode. Preserve the distinction between per-account archives and the shared trust boundary.
- No live two-account acceptance test, container isolation test, deployed-host review, GitHub
  permissions review, OS image vulnerability scan, dependency-source audit, or load test was
  completed here. Pattern-based secret checks cannot prove the absence of all secrets.

Close AUDIT-01 and AUDIT-02, add regression coverage, then run container and live acceptance
checks before calling the multi-account version final. A private development push is a
separate publication decision, not evidence that these findings are resolved.
