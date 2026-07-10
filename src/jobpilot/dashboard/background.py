"""In-process background task queue + event bus (PLAN.md §14.2).

Long actions (tailor, prefill) run in a worker thread so the event loop stays
responsive; progress is published to any SSE subscribers on /events.
"""

from __future__ import annotations

import asyncio
import queue
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Task:
    id: str
    kind: str
    job_id: int
    status: str = "queued"  # queued | running | done | error
    message: str = ""
    result: Any = None
    error: str | None = None


@dataclass
class EventBus:
    """Fan-out of dicts to every subscribed asyncio queue."""

    _subscribers: list[asyncio.Queue] = field(default_factory=list)
    _loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q in self._subscribers:
            self._subscribers.remove(q)

    def publish(self, event: dict) -> None:
        """Callable from a worker thread: hops onto the event loop safely."""
        if self._loop is None:
            return
        for q in list(self._subscribers):
            self._loop.call_soon_threadsafe(q.put_nowait, event)


class TaskQueue:
    def __init__(self, bus: EventBus, workers: int = 1):
        self.bus = bus
        self.tasks: dict[str, Task] = {}
        self._q: queue.Queue = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        for _ in range(workers):
            t = threading.Thread(target=self._worker, daemon=True)
            t.start()
            self._threads.append(t)

    def submit(self, kind: str, job_id: int, fn: Callable[[Task], Any]) -> Task:
        task = Task(id=uuid.uuid4().hex[:12], kind=kind, job_id=job_id)
        self.tasks[task.id] = task
        self._q.put((task, fn))
        self.bus.publish({"type": "task.queued", "task_id": task.id, "kind": kind, "job_id": job_id})
        return task

    def progress(self, task: Task, message: str) -> None:
        task.message = message
        self.bus.publish({"type": "task.progress", "task_id": task.id,
                          "job_id": task.job_id, "message": message})

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                task, fn = self._q.get(timeout=0.25)
            except queue.Empty:
                continue
            task.status = "running"
            self.bus.publish({"type": "task.started", "task_id": task.id,
                              "kind": task.kind, "job_id": task.job_id})
            try:
                task.result = fn(task)
                task.status = "done"
                self.bus.publish({"type": "task.done", "task_id": task.id, "kind": task.kind,
                                  "job_id": task.job_id, "result": task.result})
            except Exception as exc:
                task.status = "error"
                # Surface the type and message, never a traceback (§2 secrets hygiene).
                task.error = f"{type(exc).__name__}: {exc}"[:300]
                self.bus.publish({"type": "task.error", "task_id": task.id, "kind": task.kind,
                                  "job_id": task.job_id, "error": task.error})
            finally:
                self._q.task_done()

    def shutdown(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=1)
