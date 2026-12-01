# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

import asyncio
import subprocess
import sys
from pathlib import Path

from histoire.events import MessageEvent
from histoire.storage import Storage


def test_process_crash_before_and_after_commit(tmp_path: Path) -> None:
    async def setup() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            await store.call(store.verify_connection, "c", 1, True, 100)
            await store.call(store.apply, MessageEvent(1, "c", 3, 1, 100, 100), 100)
            await store.call(store.transaction, lambda db: store.select_chat("c", 3, 100))

    asyncio.run(setup())
    script = """
import asyncio, os, sys
from pathlib import Path
from histoire.storage import Storage
from histoire.events import MessageEvent
async def run():
    store = await Storage(Path(sys.argv[1])/'archive.db',1,2).open()
    if sys.argv[2]=='before':
        def crash(db):
            db.execute("INSERT INTO receipts VALUES(2,99,'test','identity',101,'ignored',NULL)")
            os._exit(17)
        await store.call(store.transaction,crash)
    else:
        await store.call(store.apply,MessageEvent(2,'c',3,2,101,101,text='committed'),101)
        os._exit(18)
asyncio.run(run())
"""
    for phase, code in [("before", 17), ("after", 18)]:
        result = subprocess.run(
            [sys.executable, "-c", script, str(tmp_path), phase], capture_output=True
        )
        assert result.returncode == code

    async def verify() -> None:
        async with Storage(tmp_path / "archive.db", 1, 2) as store:
            assert (
                await store.call(
                    lambda: store.db.execute(
                        "SELECT COUNT(*) FROM receipts WHERE update_id=99"
                    ).fetchone()[0]
                )
                == 0
            )
            replay = await store.call(
                store.apply, MessageEvent(2, "c", 3, 2, 101, 101, text="committed"), 102
            )
            assert replay.outcome == "duplicate"
            assert (
                await store.call(
                    lambda: store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
                )
                == 1
            )

    asyncio.run(verify())
