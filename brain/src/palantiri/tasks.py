"""The task list: what the user asked for, what is running, what is done."""

from __future__ import annotations

import itertools
import threading
import time
from dataclasses import dataclass, field

ACTIVE, QUEUED, DONE, STOPPED = "active", "queued", "done", "stopped"

# One id counter per brain process: a reconnect never reissues an id, so a
# stale id is "unknown task", never somebody else's task.
_ids = itertools.count(1)
_ids_lock = threading.Lock()


def _next_id() -> int:
    with _ids_lock:
        return next(_ids)


@dataclass
class Task:
    id: int
    title: str
    status: str = QUEUED
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    user: bool = False


@dataclass
class Note:
    task_id: int | None
    text: str
    at: float = field(default_factory=time.time)


class TaskStore:
    def __init__(self) -> None:
        self._tasks: dict[int, Task] = {}
        self._notes: list[Note] = []
        self.log: list[tuple[str, int, float]] = []
        self._touch = itertools.count()

    def _stamp(self, task: Task) -> None:
        task.updated = time.time() + next(self._touch) * 1e-9

    def get(self, task_id: int) -> Task | None:
        return self._tasks.get(task_id)

    def all(self) -> list[Task]:
        return [self._tasks[k] for k in sorted(self._tasks)]

    def active(self) -> Task | None:
        actives = [t for t in self._tasks.values() if t.status == ACTIVE]
        return max(actives, key=lambda t: t.updated) if actives else None

    def _demote_active(self) -> None:
        for t in self._tasks.values():
            if t.status == ACTIVE:
                t.status = QUEUED
                self._stamp(t)

    def add(self, title: str, activate: bool = True, user: bool = False) -> Task:
        task = Task(id=_next_id(), title=title, user=user)
        if activate or self.active() is None:
            self._demote_active()
            task.status = ACTIVE
        self._stamp(task)
        self._tasks[task.id] = task
        self.log.append(("task_add", task.id, time.time()))
        return task

    def activate(self, task_id: int) -> Task | None:
        task = self._tasks.get(task_id)
        if task is None:
            return None
        self._demote_active()
        task.status = ACTIVE
        self._stamp(task)
        self.log.append(("task_activate", task_id, time.time()))
        return task

    def done(self, task_id: int) -> Task | None:
        task = self._tasks.get(task_id)
        if task is None:
            return None
        task.status = DONE
        self._stamp(task)
        self.log.append(("task_done", task_id, time.time()))
        return task

    def note(self, text: str, task_id: int | None = None) -> Note:
        if task_id is None:
            active = self.active()
            task_id = active.id if active else None
        note = Note(task_id, text)
        self._notes.append(note)
        return note

    def notes(self, task_id: int, limit: int = 10) -> list[str]:
        mine = [n.text for n in self._notes if n.task_id == task_id]
        return mine[-limit:]

    def note_count(self) -> int:
        return len(self._notes)

    def notes_since(self, index: int) -> list[Note]:
        return self._notes[index:]

    def summary(self) -> str:
        lines = [f"#{t.id} [{t.status}] {t.title}" for t in self.all() if t.status != DONE]
        return "\n".join(lines) if lines else "none"
