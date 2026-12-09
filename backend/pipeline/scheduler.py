"""Single-flight job runner, SSE event broker, and periodic/webhook triggers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from typing import Any

from backend.core.config import AppConfig
from backend.core.db import Database
from backend.core.models import JobRecord, JobStatus, MediaCategory
from backend.pipeline.engine import LogCallback, PipelineOrchestrator


class JobAlreadyRunningError(RuntimeError):
    """Raised when a job is triggered while another pipeline job holds the single-flight lock."""


class JobEventBroker:
    """In-memory pub/sub queue broadcasting job logs and completion events to SSE subscribers."""

    def __init__(self) -> None:
        self._subscribers: dict[int, list[asyncio.Queue[dict[str, Any] | None]]] = {}

    def subscribe(self, job_id: int) -> asyncio.Queue[dict[str, Any] | None]:
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._subscribers.setdefault(job_id, []).append(q)
        return q

    def unsubscribe(self, job_id: int, q: asyncio.Queue[dict[str, Any] | None]) -> None:
        subs = self._subscribers.get(job_id)
        if subs and q in subs:
            subs.remove(q)
        if subs == []:
            self._subscribers.pop(job_id, None)

    async def publish(self, job_id: int, event: dict[str, Any] | None) -> None:
        for q in list(self._subscribers.get(job_id, [])):
            await q.put(event)

    async def stream(self, job_id: int, db: Database) -> AsyncIterator[dict[str, Any]]:
        """Yield existing persisted logs first, then stream live events until job completion."""
        q = self.subscribe(job_id)
        last_id = 0
        try:
            for existing in db.list_job_logs(job_id):
                last_id = existing.id or last_id
                yield {"event": "log", "id": last_id, "level": existing.level, "message": existing.message}

            job = db.get_job(job_id)
            if job is not None and job.status in (JobStatus.COMPLETED, JobStatus.FAILED):
                yield {"event": "done", "status": job.status.value, "summary": job.summary_json}
                return

            while True:
                evt = await q.get()
                if evt is None:
                    break
                yield evt
                if evt.get("event") == "done":
                    break
        finally:
            self.unsubscribe(job_id, q)


JobRunner = Callable[[int, LogCallback], Awaitable[dict[str, Any] | None]]


class PipelineScheduler:
    """Coordinates single-flight background jobs, webhooks, and optional interval scans."""

    def __init__(
        self,
        orchestrator: PipelineOrchestrator,
        db: Database,
        config: AppConfig,
        *,
        broker: JobEventBroker | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.db = db
        self.config = config
        self.broker = broker or JobEventBroker()
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        return self._lock.locked()

    async def run_job(self, job_type: str, runner: JobRunner, *, dry_run: bool = False) -> JobRecord:
        """Execute a pipeline job under the single-flight lock with DB + SSE logging."""
        if self._lock.locked():
            raise JobAlreadyRunningError("Another scan/sync/import job is already running")

        async with self._lock:
            job = self.db.create_job(job_type, dry_run=dry_run)
            assert job.id is not None
            job_id = job.id

            async def log_cb(level: str, message: str) -> None:
                rec = self.db.append_job_log(job_id, level, message)
                await self.broker.publish(
                    job_id,
                    {"event": "log", "id": rec.id, "level": level, "message": message},
                )

            try:
                summary = await runner(job_id, log_cb)
                finished = self.db.finish_job(job_id, JobStatus.COMPLETED, summary)
                await self.broker.publish(
                    job_id,
                    {"event": "done", "status": JobStatus.COMPLETED.value, "summary": summary},
                )
                assert finished is not None
                return finished
            except Exception as exc:
                err_summary = {"error": str(exc)}
                await log_cb("ERROR", str(exc))
                finished = self.db.finish_job(job_id, JobStatus.FAILED, err_summary)
                await self.broker.publish(
                    job_id,
                    {"event": "done", "status": JobStatus.FAILED.value, "summary": err_summary},
                )
                raise

    async def trigger_webhook_scan(self, category: MediaCategory | None = None) -> JobRecord:
        """Trigger an immediate scan (+ auto-approved sync) from downloader webhooks."""

        async def _runner(job_id: int, log_cb: LogCallback) -> dict[str, Any]:
            cats = [category] if category else None
            scan_res = await self.orchestrator.scan(categories=cats, auto_sync=True, log_cb=log_cb)
            sync_res = await self.orchestrator.sync(
                categories=cats,
                dry_run=False,
                only_unsynced=True,
                log_cb=log_cb,
            )
            return {"scan": scan_res.model_dump(), "sync": sync_res.model_dump(exclude={"plans"})}

        return await self.run_job("webhook_scan", _runner)

    async def start(self) -> None:
        if self.config.scan_interval_minutes <= 0 or self._task is not None:
            return

        async def _loop() -> None:
            interval_sec = max(self.config.scan_interval_minutes * 60, 60)
            while True:
                await asyncio.sleep(interval_sec)
                if not self.is_running:
                    with suppress(Exception):
                        await self.trigger_webhook_scan()

        self._task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
