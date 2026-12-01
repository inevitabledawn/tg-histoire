# GitHub setup

The repository is public from 2026-12-01 under the GNU AGPL-3.0. These settings follow from
that; local files do not enable GitHub features by themselves.

Deployment is not part of this repository. A private companion repository runs the deploy
workflow, so no host, SSH key, or registry credential lives here.

## Repository profile

- Description: `l’histoire — a self-hosted Telegram Business archive with edit history, search, and encrypted backups.`
- Topics: `telegram`, `telegram-bot`, `telegram-business`, `self-hosted`, `archive`, `python`, `sqlite`, `privacy`.
- Keep Issues enabled. Disable the unused Wiki; documentation lives beside the source.
- Use `assets/brand/histoire-white.png` for the social preview if desired. GitHub repositories
  do not have a separate avatar setting; the README uses the transparent artwork.

## Automation and access

1. `LICENSE` is AGPL-3.0-only; keep private vulnerability reporting enabled for `SECURITY.md`.
2. Require the `Tests, lint, and container` status check on `main`, disallow force pushes
   and branch deletion, and require pull requests. For a solo maintainer, do not require
   an approval from a second person unless another reviewer is available.
3. Keep workflow token permissions read-only. Disable Actions approval of pull requests.
4. Keep dependency alerts, secret scanning, and push protection enabled, and verify their
   state after any settings change.
5. Dependabot recognises the Actions, uv, and Docker manifests. Its pull requests still need
   review; no automatic merge is configured.

The CI action revisions were checked against the official
[checkout releases](https://github.com/actions/checkout/releases),
[setup-uv releases](https://github.com/astral-sh/setup-uv/releases) and
[gitleaks releases](https://github.com/gitleaks/gitleaks-action/releases).
[GitHub's supported ecosystems](https://docs.github.com/en/code-security/reference/supply-chain-security/supported-ecosystems-and-repositories)
includes uv for Dependabot. No package or container publishing job is configured.

Never stage `config.local.*`, secrets, runtime data, exports, backups, or early artwork
candidates (`assets/branding/`).
