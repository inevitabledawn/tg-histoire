# Personal account fleet prototype

This experimental controller manages separate l’histoire processes for your own Telegram
accounts. Each archive keeps its existing single-owner authorization and storage format.
The prototype is local and opt-in. It has not been deployed or verified with a live head bot.

## Design

A dedicated head bot accepts commands only from the primary owner's direct private chat.
It sends small requests over a private Unix socket to a local supervisor. The supervisor
accepts only `status`, `start`, `stop`, and `restart` for aliases listed in a local TOML file.
Telegram input cannot select paths, execute shell commands, or change the registry.

Each account uses a different archive bot token, owner ID, configuration, and data directory.
The registry rejects shared bot identities, duplicate owners, overlapping archive directories,
and credentials stored inside managed data directories. Use a third, separate token for the
head bot. Each account's backup recipient and recovery key should also be independent.

The head receives labels, process/health state, disk usage, and storage budget. Its protocol
has no message search, export, media retrieval, purge, or backup operations. Stop and restart
buttons require a one-use confirmation that expires after 60 seconds. No instances start
automatically. Repeated start requests do not create duplicate processes.

## Try it locally

Use a disposable setup with synthetic messages first. From the repository root:

```sh
cp -R examples/fleet config.local.fleet
chmod 700 config.local.fleet
```

Edit the three owner IDs: the head owner is your primary account; each instance owner is the
account that will connect its archive bot. Create `head.token`, `personal.token`, and
`second.token` inside `config.local.fleet` using an editor. Put one bot token in each file,
then restrict their permissions:

```sh
chmod 600 config.local.fleet/*.token config.local.fleet/*.toml
```

Enable Business/Secretary Mode for the two archive bots and connect each through Telegram's
Chat Automation settings. The head bot does not need a business connection. Do not reuse a
bot token from an already-running installation or change an existing archive's owner.

Start the supervisor in one terminal:

```sh
uv run --locked python -m histoire.fleet_prototype.control serve \
  --config config.local.fleet/fleet.toml
```

Start the head in another:

```sh
uv run --locked python -m histoire.fleet_prototype.head \
  --config config.local.fleet/head.toml
```

From the primary account, send `/accounts` to the head bot. Each account gets start, stop,
and restart buttons. Refresh to obtain current status. A running process with missing or
stale health is shown as starting/unhealthy, not healthy.

The same restricted interface is available locally without a head token:

```sh
uv run --locked python -m histoire.fleet_prototype.control ctl \
  --socket config.local.fleet/control/control.sock status
uv run --locked python -m histoire.fleet_prototype.control ctl \
  --socket config.local.fleet/control/control.sock start personal
```

Local CLI stop/restart commands act immediately; confirmation applies to the Telegram UI.
Press Ctrl+C in the head to stop the interface. Press Ctrl+C in the supervisor to stop its
children gracefully. Stopping the head alone leaves archive processes running. The supervisor
never adopts or signals a process launched by another supervisor or operator.

## Verification

The tests exercise two actual subprocesses with synthetic SQLite archives and local health
files, without contacting Telegram. They verify independent start/restart/stop, duplicate-start
prevention, shutdown, Unix socket permissions, malformed requests, shared-resource rejection,
owner/private-chat checks, and confirmation expiry/replay protection. Telegram updates are
fed through the real aiogram dispatcher with only the network transport substituted.

```sh
uv run --locked pytest tests/test_fleet_prototype.py -ra
```

## Limits before production

All prototype processes run as the same OS user. Separate directories and a narrow protocol
are not an OS security boundary: a compromised head process with that user's privileges could
read the other files directly. Production use needs separate users or containers, read-only
mounts, and a narrowly privileged supervisor. No Docker socket or arbitrary shell endpoint is
provided here.

There is no automatic restart policy or recovery/adoption after a supervisor crash. After an
abrupt supervisor exit, children may still be running; inspect them locally before restarting.
A failed process reports an error without forwarding logs or credentials to Telegram. Slow
operations are serialized, and this prototype supports at most ten instances. Unix socket
paths must fit the OS limit; use a short control directory path.

Changing instance configuration requires restarting the supervisor. Keep the registry and
local configuration trusted and private. The controller does not import or merge archives,
move ownership, manage backup keys, or change Telegram connection permissions.
