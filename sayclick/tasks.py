"""The task queue. It only keeps track; app.py runs the tasks."""

import itertools
from dataclasses import dataclass, field

PENDING, RUNNING, DONE, FAILED, STOPPED, SKIPPED, WAITING = (
    "pending", "running", "done", "failed", "stopped", "skipped", "waiting")
BLOCKING = {FAILED, STOPPED, WAITING}  # nothing after one of these starts until the user decides
_ids = itertools.count(1)


@dataclass
class Task:
    text: str
    workflow: str = ""
    params: dict = field(default_factory=dict)
    action: dict | None = None  # a personal command that does one thing
    status: str = PENDING
    note: str = ""              # why it failed, or what it is waiting for
    send: str = ""              # what to tell Claude instead of `text`, for one try
    region: list[int] | None = None  # part of the screen the user pointed at
    start: int = 0              # workflow step to begin at
    unsure: bool = False        # that step may already have happened
    ident: int = field(default_factory=lambda: next(_ids))


class TaskQueue:
    def __init__(self):
        self.tasks: list[Task] = []

    def add(self, *tasks: Task, first: bool = False) -> None:
        """`first` puts them ahead of anything stuck or waiting."""
        at = next((i for i, t in enumerate(self.tasks) if t.status not in (DONE, SKIPPED)), None)
        if at is None:
            self.tasks.clear()  # a new request starts a new list
        self.tasks[at if first and at is not None else len(self.tasks):0] = tasks

    def _first(self, *status: str) -> Task | None:
        return next((t for t in self.tasks if t.status in status), None)

    @property
    def current(self) -> Task | None:
        return self._first(RUNNING)

    @property
    def blocked(self) -> Task | None:
        return self._first(*BLOCKING)

    @property
    def pending(self) -> list[Task]:
        return [t for t in self.tasks if t.status == PENDING]

    @property
    def ready(self) -> Task | None:
        """The task to start now. None while one is running, or when the next in line needs the user."""
        task = next((t for t in self.tasks if t.status not in (DONE, SKIPPED)), None)
        return task if task and task.status == PENDING else None

    def begin(self) -> Task | None:
        if task := self.ready:
            task.status, task.note = RUNNING, ""
        return task

    def finish(self, status: str, note: str = "") -> None:
        if task := self.current:
            task.status, task.note = status, note

    def retry(self) -> Task | None:
        if task := self.blocked:
            task.status = PENDING
        return task

    def skip(self) -> Task | None:
        if task := self.blocked:
            task.status = SKIPPED
        return task

    def _pending(self, ident: int) -> Task | None:
        return next((t for t in self.pending if t.ident == ident), None)

    def edit(self, ident: int, text: str) -> bool:
        """Change a task that hasn't started. The words then decide what it does."""
        task = self._pending(ident)
        if not task or not text.strip():
            return False
        task.text, task.workflow, task.params, task.action, task.send, task.start = text.strip(), "", {}, None, "", 0
        return True

    def remove(self, ident: int) -> bool:
        if task := self._pending(ident):
            self.tasks.remove(task)
        return bool(task)

    def move(self, ident: int, by: int) -> bool:
        """Swap a waiting task with the waiting task before or after it."""
        task, waiting = self._pending(ident), self.pending
        if not task or not 0 <= waiting.index(task) + by < len(waiting):
            return False
        a, b = self.tasks.index(task), self.tasks.index(waiting[waiting.index(task) + by])
        self.tasks[a], self.tasks[b] = self.tasks[b], self.tasks[a]
        return True

    def clear(self) -> None:
        """Drop everything except the task that is running."""
        self.tasks = [t for t in self.tasks if t.status == RUNNING]

    @property
    def progress(self) -> tuple[int, int]:
        """(number of the current task, how many there are)"""
        over = sum(t.status in (DONE, SKIPPED) for t in self.tasks)
        return min(over + 1, len(self.tasks)), len(self.tasks)
