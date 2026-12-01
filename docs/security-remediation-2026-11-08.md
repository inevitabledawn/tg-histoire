# Security remediation — 2026-11-08

> Subsequent verification: the container check and a three-account container run now pass.
> See [three-account verification](three-account-verification.md); live acceptance remains pending.

Both findings from the [manual audit](security-audit-2026-11-08.md) are fixed locally.
This record concerns the working tree, not a deployed or published release.

## AUDIT-01: unavailable unbound connection

`AccountRouter` now propagates `ConnectionUnavailable` when the inner cache returns its
unbound unavailable sentinel. The outer cache handles that documented exception as a
negative authorization result rather than rejecting an invalid successful response.
The poller can acknowledge the ignored event and continue with the next permitted update.
A previously bound connection still retains its owner binding and is persisted as disabled.

The regression uses the real polling engine, router, and account storage with a fake
Telegram transport. It verifies both unbound and previously bound unavailable connections,
continued capture of the next allowed update, the final polling offset, and disabled state.

## AUDIT-02: connection replay across account counts

The router no longer replaces connection events with generic ignored events. Both runtime
paths preserve the original normalized event identity for receipts. The account runtime
independently rechecks connection access and supplies fresh verified state to storage;
that state cannot change the original receipt identity or be attached to another connection.
A replay still updates independently verified authorization before duplicate detection,
so an old enabled event cannot re-enable a connection that has since been revoked.

For existing prototype archives, storage recognizes only the exact old
`IgnoredEvent("connection_verified")` marker, including its event type, outcome and reason,
with a freshly verified connection event for the configured owner and an existing matching
owner binding. It upgrades that receipt's identity in the same transaction and returns a
duplicate result. It does not replay the event mutation. Normal mismatched identities still
raise `IdentityConflict`. No schema change or archive reset is required.

Tests cover both one-to-two and two-to-one account transitions, new and old receipt formats,
revocation between runs, unrelated receipt conflicts, and mismatched verified connection IDs.

## Verification

The new regressions failed against the original implementation before the fixes.
Post-fix checks:

- `pytest -ra --tb=short`: 243 passed, 1 skipped.
- `ruff check src tests docs/security-audit-2026-11-08/reproduce.py`: passed.
- `mypy src/histoire`: passed, 20 source files.
- `git diff --check`: passed.
- `uvx --from uv==0.13.4 uv build --no-sources`: wheel and source distribution built.

Targeted regression command:

```sh
.venv/bin/pytest tests/test_security_regressions.py -q
```

All nine cases use synthetic data and no Telegram credentials. The original audit snapshot
and historical reproducer remain unchanged as evidence of the pre-fix state; do not use
that reproducer as a post-fix success check.

The Docker test remains skipped because the local daemon is unavailable. No live Telegram
acceptance run, running-bot migration, deployment, commit, or push was performed. Shared
process/token trust, cache TTL, global storage backpressure, and the multi-account deployment
limitations documented in the original audit still apply. These fixes close the two findings;
they do not establish absence of all possible vulnerabilities.
