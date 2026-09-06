"""Hold an advisory process lock for the full lifetime of a data-directory owner."""

import fcntl
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def process_lock(folder: Path, filename: str = "worker.lock"):
    with (folder / filename).open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another process already uses this data directory") from None
        yield
