# Security and publication audit — 2026-11-07

> Historical pre-fix findings. All findings below have local fixes and regression coverage;
> see [remediation and current verification](security-remediation-2026-11-07.md).
> Original observations below describe the audited pre-fix snapshot, not current behavior.

## Verdict

**Not ready for publication as a security-reviewed release.** The audit found one build-tool
dependency with a high-severity upstream advisory, two medium-severity application findings,
and one low-severity publication privacy finding. All remain open. No critical application
exploit, cross-owner archive disclosure, or secret credential exposure was confirmed.

l’histoire is a single-owner, self-hosted Telegram Business archive. This audit assumes one
process, one private local data directory, and one explicitly configured owner per installation.
It does not assess a shared multi-user service. Publishing source must not change those boundaries.

This report supersedes the narrower `security-review-2026-11-07.md`. The earlier zero-advisory
result covered `uv.lock` packages, not the separately pinned Docker build tool. That distinction
matters: the build tool is vulnerable.

## Scope and authority

Manual source review, targeted adversarial reproductions, local static analysis, full available
tests, package artifact inspection, dependency advisory checks, and read-only GitHub settings
inspection. No Daybreak or Codex Security scan tool was invoked. No source code was uploaded to
a scanning service. OSV received public package names and versions only. Secret scanning disabled
credential verification. No live Telegram send, production archive access, deployment, commit,
push, visibility change, or repository settings mutation was performed.

The checkout has substantial pre-existing untracked application code. Reviewing only Git's
tracked diff would miss the application. Local HEAD is
`7b5205d2115ea0e124b5b1e429028eef2e29d1d9`; the reviewed source/config/test inventory contains
50 files. Its canonical JSON path-to-SHA256 manifest digest is
`767309aedbad82f77b3063288fe88e5ec17e243b15a6c3ba0f52b697612ca488`.
Reports and generated build artifacts are outside that source manifest.

Threat boundaries:

- Outsiders and correspondents can supply Telegram messages, labels and media metadata.
  Only the configured owner's direct private bot chat may control or query the archive.
- Telegram API identity and HTTPS transport are trusted; cached connection permissions have
  a configured freshness limit. Revocation inside that window is a documented residual risk.
- Downloaded bytes are untrusted data, never executable input. Paths must be generated locally.
- An operator can restore a malicious or replaced backup. Knowledge of the public age recipient
  permits encryption, not proof that the trusted backup process created the input.
- The host administrator, same-UID process, local configuration, bot token and active owner account
  are trusted. Host compromise and concurrent same-UID filesystem replacement are outside scope.
- Public packaging must exclude private deployment state, credentials, correspondence and backups.

## Must fix before release

### F-01 — High upstream severity: vulnerable uv pinned in the build path

**Location:** `Dockerfile:3`; `docs/operations.md:50` recommends the same old version.

**Problem:** the builder installs `uv==0.9.26`, then uses it to resolve/install build material.
This version predates fixes for compromised certificate-authority trust and wheel path handling.
Updating Python in the base image does not update uv's independent bundled certificate store.

**Evidence:** a separate OSV query for `uv` 0.9.26 returned three GHSA records and a PYSEC record.
The primary upstream advisories confirm:

| Advisory | Upstream severity | Fixed version | Required attack condition |
| --- | --- | --- | --- |
| [GHSA-hq85-5cpj-mr62](https://github.com/astral-sh/uv/security/advisories/GHSA-hq85-5cpj-mr62) | High | 0.13.4 | Network interception using compromised CA trust with uv's default bundled certificates |
| [GHSA-4gg8-gxpx-9rph](https://github.com/astral-sh/uv/security/advisories/GHSA-4gg8-gxpx-9rph) | Moderate | 0.11.15 | Installation of a malicious wheel with an escaping entry-point name |
| [GHSA-pjjw-68hj-v9mw](https://github.com/astral-sh/uv/security/advisories/GHSA-pjjw-68hj-v9mw) | Low | 0.11.6 | Installation and later removal of a malicious wheel with escaping RECORD entries |

The high rating is upstream severity, not a claim of a demonstrated remote exploit against the
running bot. Lockfile hashes constrain replacement of locked artifacts; no malicious locked
package or actual interception was demonstrated. The build stage and native developer setup
are the affected surfaces; uv is not intentionally copied into the runtime stage.

**Smallest fix:** pin a tested patched uv version in the Dockerfile and development instructions,
then rebuild and validate the resulting image. Version 0.13.4 is the minimum satisfying these
three advisories and returned no OSV advisories at audit time. Do not use a floating `latest`.

**If left open:** new users reproduce a build environment with publicly documented security
defects even though the application lockfile advisory check passes.

### F-02 — Medium: hostile SQLite schema bypasses restore's mandatory pause

**Locations:** `src/histoire/backup.py:111`, `:260`, `:275`; startup policy binding in
`src/histoire/storage.py:171`.

**Problem:** `_validate_schema` checks the schema version and an installation row, not the actual
schema objects. Restore opens the supplied SQLite database and performs policy updates with
attacker-provided triggers still enabled. Hashes in the same attacker-created manifest do not
authenticate its contents. `integrity_check` and foreign-key checks do not reject valid triggers.

**Reproduction:** create a synthetic schema-5 database with this additional trigger:

```sql
CREATE TRIGGER unpause_restored AFTER UPDATE OF paused ON capture_policy
BEGIN
    UPDATE capture_policy SET paused=0 WHERE singleton=1;
END;
```

Generate a disposable age key, create an encrypted bundle with the public recipient, and pass
it through the real `restore_backup`. The restore succeeds, leaves the trigger in place and
writes `RESTORED.txt`, but `capture_policy.paused` is zero. Opening the restored database and
feeding a synthetic authorized message without any resume command stores a new revision.

Observed results: `restore_succeeded=true`, `global_paused=0`, `retained_triggers=1`,
`message_without_resume=applied`, `new_revisions=1`. Real age 1.3.2 encryption/decryption was
used; all keys, archives and messages were disposable synthetic fixtures. No Telegram network
operation was involved.

A second probe replaced the installation table with a recursive SQL view in a 4 KiB database.
Schema validation ran the view without a query budget; the harness terminated its subprocess
after two seconds. This is supporting evidence for the same unvalidated-schema boundary,
not a separate counted finding or a measured production outage.

**Impact and conditions:** an operator must restore an attacker-controlled/replaced bundle and
then start it with the matching installation identity. The claimed pause-before-resume guarantee
can be bypassed; the offline recovery process can also consume CPU on supplied SQL. This does
not demonstrate arbitrary native code execution, theft of the age key, or encryption failure.

**Smallest coherent fix:** reject unexpected schema objects before querying application-defined
tables or applying writes; the supported schemas require no user-defined triggers or views.
Validate table/column/constraint structure against supported migrations and put a bounded SQL
budget around validation. Assert the restored pause/cancellation postconditions. Add hostile
trigger/view regression cases. `trusted_schema=OFF` alone is not a replacement for rejecting
these ordinary SQL triggers.

**If left open:** a successful restore message cannot be trusted to mean that capture remains
paused until the owner explicitly resumes it.

### F-03 — Medium: media finalization uses expired connection evidence

**Locations:** `src/histoire/media.py:251`, `:208`, `:225`, `:279`; `_valid` at `:116`.
This is the earlier report's M-01, retained here under the full audit numbering.

**Problem:** `run_once` authorizes before downloading. Its subsequent chunk, rename and commit
checks use database policy but do not refresh or check the age of connection authorization.
The shared barrier also keeps ingestion from applying a disconnect during the download.

**Reproduction:** enqueue synthetic media, prime the default 60-second cache at `NOW - 59`,
revoke the fake connection during `get_file`, wait 1.1 seconds, and return four bytes. The real
worker saves the file with `state=ready`; an explicit fresh authorization returns false.
Only one connection lookup occurred before the final explicit refresh. This was reproduced
again during the expanded audit. A one-second-TTL variant reproduced it in the earlier pass.

**Impact and conditions:** media must be enabled and a job must cross the cached authorization
expiry. New media can be retained after that freshness boundary. The 55-second worker timeout
still bounds the operation; this is not an indefinite download or a cross-owner disclosure.
Retention of content already archived before disconnect is a separate documented behavior.

**Smallest fix:** refresh expired authorization during downloads and before finalization,
persist revocation and clean staged files on denial. Recheck freshness after awaited work,
following the existing notification-worker pattern. Add the nearly-expired default-TTL case.

**If left open:** the configured connection TTL does not bound new media retention as intended.

### F-04 — Low security severity, publication blocker: private deployment details ship

**Locations:** `docs/server-migration.md:36`, `:134`; `docs/server-operations.md:64`;
`docs/deployment-acceptance-2026-11-05.md:18` and surrounding deployment records.

**Problem:** prospective public documents contain an actual cloud project identifier, account
trial/billing details, archive aggregate counts, live installation preferences and topology.
The built `histoire-0.1.0.tar.gz` includes all three deployment documents. These values are not
credentials, but publishing them exposes private operational information unnecessarily.

**Evidence:** redacted path/line scanning of the candidate publication tree, manual review of
the documents, and inspection of the actual built source archive. The wheel did not contain
these deployment documents. Neither artifact contained private-runtime paths by the checked
filename patterns; this is not a claim that every possible secret format can be recognized.

**Smallest fix:** keep the real deployment ledger outside the public repository; replace examples
with neutral placeholders and retain generic operational guidance. Define the intended source
distribution contents, rebuild, and inspect both distributions before release. Review history
after staging the exact public tree, rather than assuming `.gitignore` sanitizes documentation.

**If left open:** a normal repository publication or source-package release discloses details of
the maintainer's private installation. No token/key rotation is indicated by this finding alone.

## Coverage and verification

| Surface | Review and checks | Result / boundary |
| --- | --- | --- |
| Owner controls and archive reads | `access`, `commands`, `archive`, `events`, `telegram`; wrong owner/chat/business context, query parameters, pagination, TTL checks | Existing negative tests pass; no cross-owner disclosure confirmed |
| Ingestion and state | `storage`, `runtime`, migrations 001–005; replay receipts, composite identities, commit ordering, owner-edit exclusion, schema upgrades | Existing crash/replay/migration tests pass |
| Notifications | `notifications`; mode ceiling, post-query reauthorization, retries, per-part checkpoints, cleanup barrier | Existing expiry/revocation tests pass; in-flight remote-send ambiguity remains |
| Media and filesystem | `media`, `filesystem`, `quota`, transport file handling; generated paths, no-follow opens, URL restrictions, redirects, actual byte limits, reservations | Existing tests pass; F-03 reproduced |
| Retention and purge | `maintenance`; nonce binding/expiry, durable pause, capture floors, cascades, cleanup retry, restart | Existing tests pass, including prior retention-resurrection regression |
| Backup/recovery | `backup`, CLI; age round trip, byte/member bounds, traversal/link rejection, integrity, pause | Existing tests pass; new trigger and SQL-view probes expose F-02 |
| Container/deploy | Dockerfile, both Compose files, backup shell script, host observer, systemd units | Static review and synthetic deploy tests pass; fresh container execution blocked |
| Dependency supply chain | OSV package/version queries; Python and aiohttp primary advisories; separate build-tool review | Lockfile packages clean in database; F-01 is outside that lockfile result |
| Publication | Candidate files, Git blobs, image metadata, built wheel/sdist, read-only GitHub settings | F-04; setup and release verification gates below |

Commands/results:

- `PATH=/tmp/histoire-tools:$PATH uv run --locked pytest -ra`: **208 passed, 1 skipped**,
  6.29 seconds. Only the opt-in container test was skipped. The temporary PATH entry pointed
  to already-installed age/age-keygen 1.3.2; it did not change global configuration.
- `uv run --locked ruff check .`: pass. `uv run --locked mypy`: pass, 16 source files.
- `uv build`: wheel and sdist built successfully. Each contains all five SQL migrations.
  The inspected wheel has 25 entries; the source archive has 69 entries at build time.
- `bash -n deploy/backup.sh`: pass. Synthetic backup-failure and host-observer tests pass.
- Bandit 1.9.2 scanned `src` and `deploy`: 3,239 lines, no scan errors, 27 candidates reviewed.
  SQL string assembly used constant fragments/allowlisted names and bound user values;
  subprocesses used argument arrays with operator-trusted executable/configuration inputs;
  URL warnings concerned fixed destinations; assertions were internal invariants. These
  generic warnings did not establish additional exploitable findings.
- detect-secrets 1.5.0 ran locally with `--no-verify` on candidate text files. One entropy match
  was the literal migration-path placeholder, not a credential. Additional credential-pattern
  scanning covered the initial 68-file publication inventory and all three reachable historical
  Git blobs. No secret credential was confirmed. Ignored runtime secrets and archives were not read.
- Seven PNG files contain C2PA provenance chunks. Inspection found generator/provenance markers,
  not a demonstrated private prompt, account credential or correspondence leak. No image metadata
  was removed. This was metadata inspection, not a cryptographic verification of C2PA signatures.
- All 30 public package/version pairs in `uv.lock` returned no OSV advisories. A separate
  hatchling 1.33.0 query was clean. The separately pinned uv result is F-01; it must not be
  combined into a misleading overall “zero vulnerabilities” result.
- The locked aiohttp 3.14.5 is outside the affected ranges in the reviewed primary
  [response-parser](https://github.com/aio-libs/aiohttp/security/advisories/GHSA-cq5v-8q36-5273),
  [resource-consumption](https://github.com/aio-libs/aiohttp/security/advisories/GHSA-2g87-pp6c-29x5),
  [multipart](https://github.com/aio-libs/aiohttp/security/advisories/GHSA-9xw5-w5jj-pvcg) and
  [connector-pool](https://github.com/aio-libs/aiohttp/security/advisories/GHSA-6cjc-53gc-5rqm) advisories.
  This is advisory coverage, not an audit of all dependency source code.

## GitHub and release gates

Read-only GitHub API results: repository private, default branch `main`, no rulesets,
`main` reported “Branch not protected”, zero workflows. Actions are enabled with all actions
allowed; default workflow token permission is `read`, and workflows cannot approve pull requests.
`security_and_analysis` was null, so secret-scanning/push-protection status is **unknown**, not
confirmed enabled or disabled. No public repository settings were changed.

Before accepting a public release:

1. Fix F-01 through F-04 and add focused regression tests for F-02/F-03.
2. Create the public documentation set and explicit distribution contents. Check the exact staged
   tree, full intended publication history and final artifacts for secrets/private state again.
3. Set up security reporting (`SECURITY.md` and a usable private reporting channel), choose the
   license, and add CI for tests/lint/types/build/dependency and secret checks. These are release
   setup requirements, not invented application vulnerabilities.
4. Protect the release/default branch with appropriate required checks; keep workflow permissions
   minimal, pin third-party actions, and avoid privileged execution of untrusted pull-request code.
   Verify the actual security-feature availability after public-repository setup.
5. Build and test the exact release image with its pinned patched Python/uv versions. Inspect image
   contents/history and OS-package advisories, then run the isolated non-root/read-only persistence
   test and backup/restore rehearsal. Record the image digest and runtime versions.

## Unverified and accepted limits

The local test interpreter was Python **3.13.11**, OpenSSL 3.5.4 and SQLite 3.50.4. The Dockerfile
pins Python **3.13.18**, whose [official security release](https://www.python.org/downloads/release/python-31318/)
includes later fixes. An isolated request for 3.13.18 failed because the installed uv could not
find/download it. No global tool configuration was changed to hide this mismatch.

Docker CLI was available but its daemon socket was absent. No fresh image build, Linux runtime
test, image-layer inspection, or container OS vulnerability inventory was obtained. Historical
container/server results are not substituted for these missing current checks. This is an explicit
release verification blocker, not a failed application regression test.

No production IAM/firewall/backup-store inspection, live Telegram abuse/revocation test, live
end-user flow, or external penetration test was performed. Dependency internals, cryptographic
implementations and the host operating system were not exhaustively audited. No finite audit
proves absence of vulnerabilities.

Documented design limits remain: plaintext archive on the running host; logical rather than
physical erasure; old backups and delivered Telegram messages survive local purge; bounded
authorization caching; at-least-once notification delivery; polling/commands can stop under quota
pressure; public-key encryption does not authenticate backup origin. The quota pause and retained
backup copies were not relabeled as newly discovered defects.

Only audit documentation and local diagnostic/build artifacts were added or updated during this
audit. Runtime source, dependencies, Git history and remote settings were not changed.
