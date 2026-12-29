from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import AsyncIterator

from b2t.models import ProgressSnapshot
from b2t.tasks import TaskService


_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


async def event_stream(service: TaskService, task_ids: list[str]) -> AsyncIterator[str]:
    """Replay and follow a batch using one database cursor and one wake-up event."""
    loop = asyncio.get_running_loop()
    changed = asyncio.Event()
    pending = set(task_ids)
    cursor = 0

    def notify(_snapshot: ProgressSnapshot) -> None:
        # A worker can still hold a copy of this callback after disconnect.
        with suppress(RuntimeError):  # Event loop already closed
            loop.call_soon_threadsafe(changed.set)

    # Subscribe before reading history. A notification during replay only
    # triggers another read, so overlapping live events cannot be duplicated.
    for tid in pending:
        service.add_listener(tid, notify)
    try:
        while pending:
            changed.clear()
            events = await asyncio.to_thread(service.database.progress_events_after, list(pending), cursor)
            if not events:
                try:
                    await asyncio.wait_for(changed.wait(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                continue

            for event in events:
                cursor = event["id"]
                if event["status"] in _TERMINAL_STATUSES:
                    pending.discard(event["task_id"])
                yield f"event: progress\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
    finally:
        for tid in task_ids:
            service.remove_listener(tid, notify)
