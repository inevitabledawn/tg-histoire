# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

"""Opt-in local Docker smoke test, using only an isolated disposable volume."""

import os
import subprocess
import uuid

import pytest


def test_nonroot_readonly_container_persists_archive() -> None:
    image = os.environ.get("HISTOIRE_TEST_IMAGE")
    if not image:
        pytest.skip("Set HISTOIRE_TEST_IMAGE after building the local image")
    volume = "histoire-test-" + uuid.uuid4().hex
    subprocess.run(["docker", "volume", "create", volume], check=True, capture_output=True)
    script = """
import asyncio, os, sqlite3, sys, subprocess
from pathlib import Path
from histoire.storage import Storage
from histoire.events import MessageEvent
assert os.getuid()==10001
status = dict(line.split(":", 1) for line in
              Path('/proc/self/status').read_text().splitlines() if ":" in line)
assert int(status['CapEff'].strip(), 16) == 0
assert status['NoNewPrivs'].strip() == '1'
assert sqlite3.sqlite_version_info >= (3, 54, 1)
for executable in ('mount', 'umount', 'nsenter', 'infocmp'):
    assert not Path('/usr/bin', executable).exists()
assert not list(Path('/usr').glob('**/systemd-homed'))
assert not list(Path('/usr').glob('**/Archive/Tar.pm'))
assert not any(p.stat().st_mode & 0o6000 for p in Path('/usr').rglob('*') if p.is_file())
assert subprocess.check_output([
    "/usr/local/bin/python", "-c",
    "import importlib.util; print(importlib.util.find_spec('pip'))"
], text=True).strip()=="None"
try:
    Path('/app/probe').write_text('no')
except OSError:
    pass
else:
    raise AssertionError('root filesystem is writable')
async def run():
    async with Storage(Path('/data/archive.db'),1,2) as store:
        if sys.argv[1]=='first':
            await store.call(store.verify_connection,'c',1,True,100)
            await store.call(store.apply,MessageEvent(1,'c',3,1,100,100),100)
            await store.call(store.transaction,lambda db:store.select_chat('c',3,100))
            await store.call(store.apply,MessageEvent(2,'c',3,2,101,101,text='synthetic'),101)
        text=await store.call(lambda:store.db.execute('SELECT text FROM revisions').fetchone()[0])
        assert text=='synthetic'
        result=await store.call(lambda:store.db.execute('PRAGMA integrity_check').fetchone()[0])
        assert result=='ok'
asyncio.run(run())
"""
    try:
        for phase in ("first", "restart"):
            result = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    "--pids-limit=64",
                    "--memory=256m",
                    "--tmpfs",
                    "/tmp:size=16m",
                    "-v",
                    volume + ":/data",
                    "--entrypoint",
                    "python",
                    image,
                    "-c",
                    script,
                    phase,
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert result.returncode == 0, result.stderr
    finally:
        subprocess.run(["docker", "volume", "rm", volume], check=True, capture_output=True)
