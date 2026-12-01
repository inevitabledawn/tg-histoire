# Pre-publication security and privacy check — 2026-11-13

## Decision

**Do not change the existing repository to public yet.** The shallow review did not validate a new exploitable application vulnerability or a real published token/key/archive leak. Two historical commits expose a personal non-noreply author/committer email. A visibility change would publish that metadata. The address is intentionally omitted from this report.

This review does not authorize publication, history rewriting, license selection, credential rotation, or changes to GitHub settings.

## Blocking and pending items

1. **Historical personal email:** confirmed in commits `86e0d58cca41` and `7b5205d2115e`. Options are a fresh repository from a reviewed snapshot, separately authorized complete history cleanup, or the owner's explicit acceptance that this address becomes public. Ignore rules do not remove committed metadata. No rewrite was performed.
2. **Exact public revision not prepared:** this checkout contains substantial pre-existing dirty/untracked work; GitHub main is older than the deployed working-tree bundle. No new public-candidate commit and successful CI run cover this exact state. Select the intended files, recheck the immutable candidate and run its CI before publication. Do not stage all local files blindly.
3. **License absent:** no LICENSE file or GitHub license is present. This is a release/legal decision, not a vulnerability. Select an appropriate license if an open-source release is intended.
4. **Runtime OS advisories not refreshed:** the earlier report records residual system-package findings and conditional mitigations. This check refreshed Python advisory checks only. Do not represent the current deployed image as free of OS CVEs; the earlier image scan is historical, and container rebuilds change the package inventory.

## Scope and measured evidence

| Check | Result |
| --- | --- |
| Current candidate | 117 tracked plus nonignored untracked files, including docs, tests, prototypes, examples and artwork. Ignored credentials/runtime directories were excluded. |
| Git history | 4 locally reachable commits across all local refs, 76 unique blobs. No full reflog/unreachable-object audit or remote deleted-branch audit. |
| Gitleaks 8.30.1 | Current files and reachable history scanned with full redaction. Current: 2 candidates; history: 2 candidates in two commits. All manually classified as false positives below. |
| Independent privacy checks | No match for configured account IDs, selected deployment identifiers, private key/token formats or personal home paths in the candidate/history file contents. Personal email found in Git commit metadata as above. No text/EXIF PNG chunks found. These checks are pattern-based, not a complete natural-language PII/steganography audit. |
| Python advisories | Fresh Trivy filesystem scan of uv.lock: 0 vulnerabilities. Fresh release-specific PyPI metadata for 32 locked/build-tool versions: 0 reported advisories, 0 lookup errors. This is not a malware/source audit or an OS-image scan. |
| Distributions | Fresh uv build succeeded. Wheel: 32 files; sdist: 84 files. No private configuration/archive/session/key/backup paths or inspected secret/home-path patterns detected. Source candidates were separately checked for known deployment identifiers. |
| Regression checks | `.venv/bin/pytest tests/test_security_regressions.py tests/test_multi.py tests/test_backup.py tests/test_media.py tests/test_notifications.py`: 91 passed, 1 skipped (age encryption tooling unavailable). |
| GitHub surfaces | Repository remains private. All 6 listed Actions run logs checked; 0 stored artifacts listed. Issue/issue-comment/PR-review-comment/release metadata checked within 100 items per endpoint. No real secret or known deployment/account identifier matched. Runner and Dependabot workspace home paths are infrastructure paths, not the operator's home directory. |
| Git hygiene | No sensitive configuration/session/key/database filenames tracked; git diff --check passed. Raw tool reports remain in ignored private operator storage. |

### False-positive classification

- `docs/security-audit-2026-11-08/snapshot.json:15`: SHA-256 fingerprint of a source file, not a credential.
- `tests/test_backup.py:374` (current) and line 353 in historical revisions: synthetic restore test using a temporary key pathname, not a real key.
- Generic `/home/...` hits in Actions logs: GitHub runner and Dependabot updater checkout paths. They do not identify the operator's local machine.

## Shallow source and configuration review

Reviewed private owner-control checks, callback dispatch, account routing, per-account authorization refresh, media and notification eligibility, generated media paths and no-follow upload access, bounded restore/tar handling, local fleet socket permissions, subprocess argument handling, container restrictions and CI permissions. No new owner-control bypass, cross-account disclosure, shell injection or restore traversal was validated in these selected paths. This is a bounded review, not exhaustive per-file coverage.

Existing controls include private owner-only bot commands, verified business connection ownership, independent account stores, authorization checks around media delivery, bounded downloads and restore processing, flat generated media names, private filesystem permissions, nonroot/read-only deployment, dropped capabilities and no-new-privileges, no published application port, and read-only Actions permissions.

Known limits remain: live archives are plaintext; host administrator and bot token are trusted; connection revocation has bounded cache delay; notifications can duplicate after ambiguous failures; age encryption does not authenticate who produced a backup. Preserve these disclosures.

## GitHub hygiene and unverified surfaces

Main has no branch protection. The existing unmerged Dependabot Python 3.15 PR has a failed container check and conflicts with the Python 3.13 project constraint. Neither was changed in this audit.

The private-vulnerability-reporting endpoint returned 404 and security feature metadata was unavailable/null. Those responses do not establish enabled protection. Secret scanning/push protection/private reporting must be verified when the repository plan and visibility support them. No settings were enabled or disabled.

This audit did not refresh production firewall/IAM/bucket ACLs, perform a live Telegram exploit/round trip, run an external penetration test, rescan the deployed OS image, validate Git LFS or unreachable Git objects, or certify third-party dependencies. Six current run logs and the listed metadata endpoints do not cover all possible GitHub surfaces (for example Discussions or release-asset contents). The result applies to the reviewed local snapshot and current accessible history, not future edits or a future published commit.

## Private evidence

Redacted scanner reports, privacy/dependency summaries, GitHub surface results, package inventories and a SHA-256 snapshot are retained under ignored `config.local.final-security/`. They must not be staged or published. No secrets or personal email values were copied into this public-safe summary.
