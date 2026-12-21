"""One FIFO worker per local viewer. Jobs have no dependency on an HTTP connection."""

from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from time import monotonic
from uuid import UUID, uuid4

from fastapi import HTTPException

LIFETIME = 86400
ACTIVE = {"queued", "running", "pausing"}


class Paused(Exception):
    pass


@dataclass
class Job:
    body: object
    id: UUID = field(default_factory=uuid4)
    state: str = "queued"
    status: dict = field(default_factory=dict)
    error: str = ""
    result: dict | None = None
    stop: Event = field(default_factory=Event)
    expires: float = float("inf")

    def snapshot(self):
        return {
            "id": self.id,
            "project": self.body.project,
            "revision": self.body.revision,
            "object_id": self.body.object_id,
            "full": self.body.full,
            "description": self.body.description,
            "state": self.state,
            "status": self.status,
            "error": self.error,
        }

    def progress(self, stage, current="", done=0, total=None, **extra):
        if self.stop.is_set():
            raise Paused()
        self.status = {
            "stage": stage,
            "current": current,
            "done": done,
            "total": total,
            **extra,
        }


class Queue:
    def __init__(self, process, revoke):
        self.revoke = revoke
        self.process = process
        self.entries = {}
        self.lock = Lock()
        self.running = False

    def forget(self, key):
        job = self.entries.pop(key, None)
        if job and job.result:
            self.revoke(job.result["token"])

    def prune(self):
        now = monotonic()
        for key in list(self.entries):
            if self.entries[key].expires <= now:
                self.forget(key)

    def submit(self, body):
        with self.lock:
            self.prune()
            for job in list(self.entries.values()):
                if (job.body.project, job.body.object_id, job.body.description) == (
                    body.project,
                    body.object_id,
                    body.description,
                ):
                    if job.state in ACTIVE:
                        return job.snapshot()
                    self.forget(job.id)
            if len(self.entries) >= 64:
                raise HTTPException(
                    429, "Очередь заполнена. Закройте завершённые задачи"
                )
            job = Job(body)
            self.entries[job.id] = job
            if not self.running:
                self.running = True
                Thread(target=self.worker, name="DocViewer AI", daemon=True).start()
            return job.snapshot()

    def worker(self):
        while True:
            with self.lock:
                job = next(
                    (x for x in self.entries.values() if x.state == "queued"), None
                )
                if job is None:
                    self.running = False
                    return
                job.state = "running"
            result = None
            error = ""
            try:
                result = self.process(job.body, job.progress)
                state = "ready"
            except Paused as exc:
                state = "paused"
                error = str(exc)
            except HTTPException as exc:
                state = "failed"
                error = str(exc.detail)
            except Exception:  # noqa: BLE001 - a failed job must not strand the queue
                state = "failed"
                error = "Не удалось завершить анализ. Повторите с сохранённых этапов."
            with self.lock:
                job.state = state
                job.error = error
                job.result = result
                job.expires = monotonic() + LIFETIME

    def listing(self, project: str):
        with self.lock:
            self.prune()
            return [
                job.snapshot()
                for job in self.entries.values()
                if job.body.project == project
            ]

    def get(self, job_id: UUID):
        with self.lock:
            self.prune()
            job = self.entries.get(job_id)
            if job is None:
                raise HTTPException(404, "Задача больше не доступна")
            return {**job.snapshot(), "result": job.result}

    def remove(self, job_id: UUID):
        with self.lock:
            job = self.entries.get(job_id)
            if job and job.state in ACTIVE:
                job.stop.set()
                if job.state == "queued":
                    job.state = "paused"
                    job.expires = monotonic() + LIFETIME
                else:
                    job.state = "pausing"
                return job.snapshot()
            self.forget(job_id)

    def applied(self, token):
        with self.lock:
            for job in list(self.entries.values()):
                if job.result and job.result["token"] == token:
                    self.forget(job.id)
