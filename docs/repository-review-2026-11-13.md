# Repository and deployment review — 2026-11-13

## Deployment

The user authorized deployment of deleted-sticker support to the existing installation. A curated source bundle excluded secrets, private configuration and runtime data. Native image build, installed-source hash verification and synthetic WEBP/TGS/WEBM adapter checks passed.

Release: `stickers-d5c907fff823`. The deployment made an encrypted scheduled backup and a private stopped-writer rollback snapshot. All three account databases migrated from schema 6 to 7. Before restarting capture, checks confirmed unchanged archive table fingerprints, identity bindings, settings and sequence state, plus SQLite quick_check and foreign keys. The running image matches the release and reached healthy with zero restarts. Post-deploy backup/monitoring verification passed: three encrypted account backups were created and uploaded, all accounts returned healthy, host monitoring succeeded, and the container restart count stayed zero.

This deployment does not establish a real deleted-sticker Telegram round trip. The GitHub main branch has not been updated with the wider local implementation; the server runs the curated working-tree bundle. Private host identifiers, archive data and recovery locations are intentionally omitted.

## GitHub checks

- Repository remains private; Issues enabled, Wiki disabled, expected topics present.
- Main has no branch protection. No settings were changed.
- Open Dependabot PR #2 proposes a Python 3.15 Docker image; the project requires Python >=3.13,<3.14. Its CI has a failed container persistence test. This is a pre-existing open PR, not a deployed change. No merge or closure performed.
- Local `git diff --check` passed. Existing unrelated modified/untracked work was preserved.

## Prepared design lookup

The published README header matches the local header and the prepared `config.local.release-audit/candidate/README.md` header. Git blob hashes of both final `assets/brand` PNGs match GitHub. The accepted ivory avatar is already represented by these final assets. Earlier untracked candidates were preserved; their old candidate notes do not establish a new approved design.

No distinct ready unpublished repository design was found in the checked project files, branches or stash list. The user was asked for its path or branch. Design publication remains pending that identification; no replacement artwork was invented.
