"""Server-Sent Events formatting and async job streaming helpers."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from backend.core.db import Database
from backend.pipeline.scheduler import PipelineScheduler


def format_sse_event(evt: dict[str, Any]) -> str:
    """Format a broker event dict into a valid SSE message block."""
    event_name = str(evt.get("event") or "message")
    lines = [f"event: {event_name}"]
    if evt.get("id") is not None:
        lines.append(f"id: {evt['id']}")
    payload = json.dumps(evt, ensure_ascii=False)
    lines.append(f"data: {payload}")
    return "\n".join(lines) + "\n\n"


async def stream_job_sse(job_id: int, scheduler: PipelineScheduler, db: Database) -> AsyncIterator[str]:
    """Yield formatted SSE events for an active or finished pipeline job."""
    async for evt in scheduler.broker.stream(job_id, db):
        yield format_sse_event(evt)
