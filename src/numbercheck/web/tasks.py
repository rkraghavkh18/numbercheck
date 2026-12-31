"""Work that takes longer than a page may take: reading files and asking Claude."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from ..claude import Cancelled
from ..errors import NumberCheckError
from .guard import log


@dataclass
class Task:
    kind: Literal["open", "ask"]
    state: Literal["running", "done", "failed", "stopped"] = "running"
    step: str = ""
    done: int = 0
    total: int = 0
    message: str = ""
    second: bool = False  # with a second read
    cancel: threading.Event = field(default_factory=threading.Event)
    finished: threading.Event = field(default_factory=threading.Event)
    ended: float = 0.0

    def progress(self, step: str, done: int, total: int) -> None:
        self.step, self.done, self.total = step, done, total


class Tasks:
    """At most one task for each check."""

    def __init__(self) -> None:
        self._tasks: dict[str, Task] = {}
        self._lock = threading.Lock()

    def get(self, id: str) -> Task | None:
        with self._lock:
            return self._tasks.get(id)

    def start(
        self, id: str, kind: Literal["open", "ask"], work: Callable[[Task], None],
        second: bool = False,
    ) -> Task:  # fmt: skip
        with self._lock:
            now = self._tasks.get(id)
            # asking waits for the reading by itself, so it may take the place of a reading task
            if now is not None and now.state == "running" and (now.kind, kind) != ("open", "ask"):
                return now
            hour_ago = time.monotonic() - 3600
            self._tasks = {
                i: t for i, t in self._tasks.items() if t.state == "running" or t.ended > hour_ago
            }
            task = self._tasks[id] = Task(kind, second=second)
        threading.Thread(target=self._run, args=(task, work), daemon=True).start()
        return task

    def _run(self, task: Task, work: Callable[[Task], None]) -> None:
        state: Literal["done", "failed", "stopped"] = "failed"
        try:
            work(task)
            state = "done"
        except Cancelled:
            state = "stopped"
        except NumberCheckError as exc:
            task.message = str(exc)
        except Exception as exc:
            log(exc)
            task.message = "Something went wrong in NumberCheck."
        finally:
            with self._lock:
                if task.state == "running":  # a stopped task stays stopped
                    task.state = state
                task.ended = time.monotonic()
            task.finished.set()

    def stop(self, id: str) -> bool:
        """The person sees "stopped" at once. The work itself ends as soon as it notices."""
        with self._lock:
            task = self._tasks.get(id)
            if task is None or task.state != "running":
                return False
            task.cancel.set()
            task.state = "stopped"
            return True

    def forget(self, id: str) -> None:
        with self._lock:
            self._tasks.pop(id, None)
