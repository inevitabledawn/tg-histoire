# Security and publication review — 2026-11-08

## Decision

**Do not make the existing repository public yet.** No demonstrated owner-control bypass,
cross-account disclosure, or published archive/token was found in the reviewed paths.
This does not establish that the software is free of vulnerabilities.

Publication blockers are:

1. Two historical commits contain a personal, non-noreply email address. Changing repository
   visibility would expose that history. The address is deliberately omitted here. Prepare a
   new repository from the reviewed source snapshot, or separately authorize a complete
   history cleanup. Do not force-push or rewrite the existing repository as an incidental fix.
2. Raw scans still report **47 High, 74 Medium and 65 Low package findings** on both
   architectures, with zero Critical or Python-package findings. The 11 distinct High CVEs
   have now been individually assessed below: three fixed, three with the vulnerable
   component absent, and five conditionally mitigated in the supported nonroot deployment.
   The last five are not upstream fixes and must not be described as patched libraries.
   Publication must preserve these qualifications and the enforced deployment restrictions.
3. No license has been selected. This is a release/legal decision, not a vulnerability.
   Public source without an appropriate license is not the intended open-source release.
4. A fresh public-candidate commit and its GitHub CI run do not exist yet. Local verification
   applies to this working tree, not automatically to a future uploaded revision.

No commit, push, history rewrite, license selection, or visibility change was performed.
Daybreak and Codex Security scanning were not used.

## Changes made during this review

- Added an instance-specific ingress deny rule below the existing higher-priority IAP SSH
  allow rule and above broad default-network rules. A fresh IAP connection succeeded after
  the change. Other instances were not assigned the new target tag.
- Updated both Docker stages to the same official Python 3.13.18 / Debian 13 image, pinned
  by OCI index digest. Installed available distribution updates in the runtime stage.
- Removed the unused system pip installation and its vendored packages from the final image.
  Application dependencies remain in the separate locked virtual environment. A container
  regression verifies system pip is absent while the bot still runs and persists data.
- Extended ignore rules for encrypted backups, age identities, private-key containers,
  common credential filenames, and session sidecars. Ignore rules do not remove files
  already committed and do not replace secret scanning.
- Corrected current schema/restore and multi-account deployment documentation.
- Deployed the scanned native AMD64 image after encrypted backup and a stopped-writer
  recovery copy. The schema and account preferences were preserved; the service became
  healthy with zero container restarts. The initial hardening image ID was
  `sha256:4cf08186108aa7f7de86ca3a59652f06c64aeced8e1fbeb45feb7da8c66b6752`.
  A subsequent scheduled-backup run created and uploaded three encrypted account backups.
  All three local account stores and the host monitoring service passed their health checks;
  this does not substitute for the outstanding live acceptance run on the third account.

The base-image change addresses the old SQLite version. Debian documents the old
[CVE-2025-7458 affected range](https://security-tracker.debian.org/tracker/CVE-2025-7458).
The other Critical warning in the old Bookworm scan was
[CVE-2023-45853](https://security-tracker.debian.org/tracker/CVE-2023-45853), whose vulnerable
MiniZip contribution is not built into the affected Bookworm zlib binary. That warning was
not evidence of a reachable bot exploit. Raw scanner severity was not treated as a substitute
for reviewing applicability.

## Verification and evidence

| Surface | Result and scope |
| --- | --- |
| Owner controls and menus | Sender equals configured owner, chat equals owner and is private, no Business context; callback owner and closed action/value vocabulary checked. Cross-owner, malformed, inaccessible-context and replay tests pass. |
| Account routing | Explicit owner allowlist, independent owner/bot-bound databases; connection ownership is independently checked with Telegram. Tests cover colliding IDs, unauthorized owners, replay and revocation. |
| Archive access | Owner-only search/history/export, parameterized values, allowlisted SQL identifiers, bounded query/output work, connection/scope/retention checks and external-action serialization. |
| Media and notifications | Generated flat paths, symlink rejection, bounded downloads, no redirect following, per-owner delivery, repeated authorization and privacy checks. |
| Backup/restore | Real age encryption tests, bounded plaintext/tar/manifest handling, exact executable-schema validation, integrity/foreign-key checks, and restored capture paused. The backup recipient does not authenticate the author of a backup. |
| Tests | 280 passed with the newly built local container and real age tools; zero skipped. Ruff and mypy pass. |
| Python dependencies | Release-specific PyPI metadata checked for 32 locked/build-tool versions; zero published advisories returned at review time. This is not a dependency-source or malware audit. |
| Static scan | Bandit 1.9.4 reported 23 candidates. SQL interpolation uses fixed clauses or allowlisted names with bound values; subprocess calls use argument arrays; assertions enforce internal invariants, not owner authentication. No exploitable finding was validated from these candidates. |
| Secrets | Gitleaks 8.30.1 and an independent pattern/exact-identifier check covered current publishable files and fetched reachable history. Gitleaks candidates were a SHA-256 source manifest entry and a test expression beside a synthetic key path, not credentials. No real token/key match was validated. |
| Privacy | No known configured account IDs, server/project identifiers, machine-home paths, archive files or secret-key patterns in the candidate. PNG metadata checks found no text/EXIF chunks. Personal email remains in Git commit metadata, as noted above. This was not a general steganography or natural-language PII guarantee. |
| GitHub surfaces | Repository remains private. Six Actions logs plus issue/PR-comment/release metadata checked with bounded secret/known-ID patterns; no matches. No stored Actions artifacts were listed. |
| GitHub CI | Existing main revision has successful CI. The latest failed run belongs to a separate unmerged Dependabot Python 3.15 branch and failed the container import test; it is not evidence that this working tree passed CI. |
| Distribution | Fresh wheel and source distribution inspected; no private configuration, archive, session, key or backup paths found. A separate source candidate is prepared without `.git`. |
| Server | UID/GID 10001, read-only root, all capabilities dropped, no-new-privileges, no published application ports, read-only token/config mounts. Archive directories/files have no group/world access; three databases pass integrity and foreign-key checks. Two accounts are connected; the third remains unconnected. |
| Cloud backup | Bucket public-access prevention enforced, uniform access enabled, no public IAM members. Runtime identity has metric-write access and bucket-scoped object creation plus verification permissions. No project administrator role was observed for that identity. |

The dependency check follows the [PyPI JSON API](https://docs.pypi.org/api/json/).
GitHub explicitly warns that visibility changes expose
[Actions history and logs](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility).

## Residual OS findings

### Follow-up: individual assessment and remediation

The follow-up native AMD64 image was deployed successfully after encrypted backup, with
archive/schema/preferences preserved and a healthy service with zero restarts:
`sha256:82f0f4116e753ad3c6d16c2438cb90b44e908dd3d19cddf4ef6722c940209c4e`.
The post-upgrade scheduled job created and uploaded three encrypted account backups;
all account-store health checks and host monitoring passed afterward.

The hardened candidate uses Debian's `libsqlite3-0` **3.54.1-2**, which loads as SQLite
**3.54.1** in Python. It is downloaded in a separate build stage from Debian's signed sid
indexes with an exact package version. Only that package is installed in the Debian 13
runtime; sid repositories are not copied into the final image. Package inventory comparison
confirmed SQLite was the only package version changed. Both ARM64 and AMD64 packages require
`libc6 >= 2.38`, satisfied by the existing runtime. This is a deliberately maintained package
override, not a switch to a rolling-release OS; remove the override when a suitable stable
security update is available, after repeating these checks.

| CVE | Disposition for the hardened image | Evidence and limit |
| --- | --- | --- |
| CVE-2026-119373 | Fixed | SQLite 3.54.1-2 replaces the affected library; upstream fix is in 3.54.0. |
| CVE-2026-119374 | Fixed | Same library replacement; Python's actual loaded version is asserted in container tests. |
| CVE-2026-119379 | Fixed | Same library replacement, including the session changeset fix. |
| CVE-2025-69720 | Vulnerable component removed | The flaw is in the `infocmp` executable, which is removed. ncurses libraries remain installed. |
| CVE-2026-16742 | Vulnerable component absent | `systemd-homed` is absent; `libsystemd0` and `libudev1` alone do not provide the affected service. |
| CVE-2026-9538 | Vulnerable component absent | Perl's `Archive/Tar.pm` is absent. Application backups use Python tarfile and age, not Perl Archive::Tar. |
| CVE-2026-76642 | Conditionally mitigated | Removed mount/umount entry points; nonroot, zero capabilities and no-new-privileges prevent the described privileged mount path. libmount remains installed, not patched. |
| CVE-2026-78408 | Conditionally mitigated | Removed `nsenter`; no privileged operator invocation is part of the deployment. Related package metadata remains. |
| CVE-2026-78409 | Conditionally mitigated | Removed mount entry points and denied mount privileges. The underlying package is not declared fixed. |
| CVE-2026-78410 | Conditionally mitigated | Removed mount entry points and all SUID/SGID bits under `/usr`; no privileged fstab mount path in the supported runtime. |
| CVE-2026-54369 | Conditionally mitigated | libacl remains because Debian core utilities depend on it. The application has no privileged ACL caller; UID 10001, zero capabilities, no-new-privileges and read-only root are enforced. This is not a library patch. |

Upstream applicability and fixed-version evidence:
[SQLite FTS5 merge](https://security-tracker.debian.org/tracker/CVE-2026-119373),
[SQLite secure delete](https://security-tracker.debian.org/tracker/CVE-2026-119374),
[SQLite changesets](https://security-tracker.debian.org/tracker/CVE-2026-119379),
[ncurses infocmp](https://security-tracker.debian.org/tracker/CVE-2025-69720),
[systemd-homed](https://security-tracker.debian.org/tracker/CVE-2026-16742),
[Perl Archive::Tar](https://security-tracker.debian.org/tracker/CVE-2026-9538),
[mount hooks](https://security-tracker.debian.org/tracker/CVE-2026-76642),
[nsenter](https://security-tracker.debian.org/tracker/CVE-2026-78408),
[mount subdirectories](https://security-tracker.debian.org/tracker/CVE-2026-78409),
[bind mounts](https://security-tracker.debian.org/tracker/CVE-2026-78410),
[libacl](https://security-tracker.debian.org/tracker/CVE-2026-54369).

Trivy 0.76.2 still reports the same raw counts: its Debian 13 advisory matching flags even
installed SQLite 3.54.1-2 against the unresolved Debian 13 status, while Debian's source
tracker records that exact sid version as fixed. Executable removal also does not remove
source-package inventory records. No ignore rules, advisory database edits or inventory
record deletion were used to hide findings. The table is a manual, image-specific assessment,
not a claim of zero scanner findings. Remaining Medium/Low advisories were not all individually
reassessed in this follow-up.

Validation: 280 host-driven tests passed with the new production image; 279 tests also passed
inside a Linux test derivative using the same installed application and SQLite, including real
age encryption/restoration. The excluded Docker smoke test was run separately against the
unaltered production image. Native AMD64 tests independently checked SQLite persistence,
removed components, absent SUID/SGID bits, UID 10001, zero effective capabilities and
no-new-privileges. The test derivative adds only locked developer tools and age; it is not
published or deployed. Synthetic subprocess tests require executable temporary files and
sufficient scratch space; those test-only mounts do not relax production Compose settings.

These dispositions apply only to the tested container with its supplied restrictions.
Privileged/root containers, extra capabilities, writable system files, host-executable mounts,
or direct host Python installations require their own assessment. Merely running an updated
Python package outside this image does not update the host SQLite library.

## Security baseline, not certification

The control checklist below is informed by the relevant subjects of
[OWASP ASVS 5.0](https://asvs.owasp.org/), adapted to a Telegram polling bot. This is not a
complete ASVS assessment, an ASVS level claim, an ISO/SOC certification, or a penetration-test
certificate. Web browser/session requirements are not automatically applicable to this app.

| Control goal | Implemented control | Remaining trust or limit |
| --- | --- | --- |
| Authentication | Telegram delivers authenticated user identities over TLS; local configuration explicitly names owners. | Telegram account security/2FA and token custody are operator responsibilities. |
| Authorization | Owner/private-chat checks, account routing, verified connection ownership, per-account archives. | Shared process/token/OS user is not an isolation boundary between unrelated customers. |
| Secret handling | External token files, restrictive modes, read-only mounts, no credentials in image or normal errors. | Host root and the bot process can read required credentials. |
| Data protection | Restricted local files, encrypted offline backups, owner-only disclosure, safe default event-only mode. | Live SQLite/media are plaintext to the host/process; Telegram notifications and exports are external copies. |
| Input/file handling | Parameterized SQL, identifier allowlists, size/time/queue limits, generated paths, safe restore validation. | Underlying Python/SQLite/OS parsers remain part of the trusted computing base. |
| Supply chain | Locked dependencies, SHA-pinned Actions/base image, limited CI permissions, reproducible test commands. | Apt security updates are resolved at build time; record the final image ID and inventory. Upstream compromise is not ruled out. |
| Operations | Nonroot container, default-deny ingress, IAP access, health/backup monitoring, recoverable upgrades. | Full host-kernel audit, every cloud IAM edge and alert delivery were not independently tested here. |

## Remaining human/live checks

- Complete a three-account live acceptance run; the unconnected profile is not validated by
  synthetic tests. Do not infer live isolation from passing local tests alone.
- Choose the publication path that does not expose private Git metadata and choose a license.
- Review and accept or resolve residual OS advisories against the actual release image.
- Enable/check the intended public repository's reporting and protection settings and run CI
  on the exact candidate commit before publication. Feature availability must be verified.

An encrypted disk or cloud-provider encryption at rest does not protect plaintext from a
compromised running process or host administrator. No review can promise that no future
compromise is possible. Keep the repository private while the stated release conditions
remain unsatisfied.
