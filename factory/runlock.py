"""One `factory run` per task on this board.

A run is `queued` on the board until its first agent starts, so for its first seconds (longer when the test
commands are checked at the base first) nothing there says it is running. `factory start` took such a task for a
ready one and started it again, and the second run removed the first one's worktree as a finished run's leftovers.

Each run holds a `flock` for its whole life, which the system releases when the process ends, however it ends.
Claims (claims.py) do the same job between boards.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import time
from pathlib import Path

TRIES = 20          # `running` holds the lock for an instant, so a run tries again for a second before giving up
WAIT = 0.05


def _path(home: Path, task_id: str) -> Path:
    return home / "locks" / f"run-{task_id}"


@contextlib.contextmanager
def hold(home: Path, task_id: str):
    """Hold the task's run lock. Yields "" when this process has it, else who does: "pid 123"."""
    path = _path(home, task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as f:
        for attempt in range(TRIES):
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if attempt < TRIES - 1:
                    time.sleep(WAIT)
        else:
            f.seek(0)
            yield f"pid {f.read().strip() or 'unknown'}"
            return
        f.truncate(0)
        f.write(str(os.getpid()))
        f.flush()
        yield ""


def running(home: Path, task_id: str) -> bool:
    """Whether a run of the task is alive on this board, whatever its status says."""
    try:
        with open(_path(home, task_id)) as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:          # never run on this board
        return False
    return False
