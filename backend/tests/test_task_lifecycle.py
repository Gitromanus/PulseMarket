"""Жизненный цикл задания: пауза не должна оставлять «фантомные» claim'ы."""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.database import Database  # noqa: E402


def test_pause_clears_claims_and_resume_restarts_numbering() -> None:
    async def scenario() -> None:
        db = Database(Path(tempfile.mkdtemp(prefix="pf-task-")) / "test.db")
        await db.connect()
        try:
            task = await db.create_task(query="q", sku="111", target_runs=1)
            claimed = await db.claim_task("thread-1")
            assert claimed and claimed["id"] == task["id"]

            assert await db.set_task_paused(task["id"], True)
            row = await db.get_task(task["id"])
            assert row and row["status"] == "paused"
            assert row["active_claims"] == 0, row

            await db.update_task(task["id"], {"target_runs": 2})
            assert await db.resume_task(task["id"])
            next_claim = await db.claim_task("thread-2")
            assert next_claim and next_claim["id"] == task["id"]
            assert next_claim["run_no"] == 1, next_claim
        finally:
            await db.close()

    asyncio.run(scenario())


def test_completed_run_keeps_task_paused() -> None:
    async def scenario() -> None:
        db = Database(Path(tempfile.mkdtemp(prefix="pf-task-")) / "test.db")
        await db.connect()
        try:
            task = await db.create_task(query="q", sku="222", target_runs=2)
            claimed = await db.claim_task("thread-1")
            assert claimed
            assert await db.set_task_paused(task["id"], True)

            await db.complete_task(task["id"], position=5, cart=0, likes=0)
            row = await db.get_task(task["id"])
            assert row and row["status"] == "paused", row
            assert row["done_runs"] == 1

            assert await db.resume_task(task["id"])
            row = await db.get_task(task["id"])
            assert row and row["status"] == "pending", row
        finally:
            await db.close()

    asyncio.run(scenario())
