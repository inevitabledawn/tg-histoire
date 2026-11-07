# GitHub setup

Apply these settings when publishing the prepared repository. Local files do not enable
GitHub features or change repository visibility.

## Repository profile

- Description: `A self-hosted Telegram Business archive with edit history, search, and encrypted backups.`
- Topics: `telegram`, `telegram-bot`, `telegram-business`, `self-hosted`, `archive`, `python`, `sqlite`, `privacy`.
- Keep Issues enabled. Disable the unused Wiki; documentation lives beside the source.
- Use `assets/brand/histoire-white.png` for the social preview if desired. GitHub repositories
  do not have a separate avatar setting; the README uses the transparent artwork.

## Automation and access

1. Publish the chosen license and confirm the private reporting contact in `SECURITY.md`.
2. Push the reviewed source and wait for CI. Confirm the encrypted backup and container
   tests ran, rather than skipped.
3. Require the `Tests, lint, and container` status check on `main`, disallow force pushes
   and branch deletion, and require pull requests. For a solo maintainer, do not require
   an approval from a second person unless another reviewer is available.
4. Keep workflow token permissions read-only. Disable Actions approval of pull requests.
5. Enable private vulnerability reporting when available, dependency alerts, and supported
   secret scanning/push protection. Verify their enabled state in GitHub after changing it.
6. Confirm Dependabot recognizes the Actions, uv, and Docker manifests. Its pull requests
   still need review; no automatic merge is configured.

Before changing visibility, inspect the exact commit and reachable Git history for private
files. Include only the final artwork in `assets/brand`; keep the earlier artwork candidates
local. Never stage `config.local.*`, secrets, runtime data, exports, or backups.

The CI action revisions were checked against the official
[checkout releases](https://github.com/actions/checkout/releases) and
[setup-uv releases](https://github.com/astral-sh/setup-uv/releases).
[GitHub's supported ecosystems](https://docs.github.com/en/code-security/reference/supply-chain-security/supported-ecosystems-and-repositories)
includes uv for Dependabot. No package or container publishing job is configured.
