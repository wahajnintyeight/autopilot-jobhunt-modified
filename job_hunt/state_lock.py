"""Coordinate scan state updates between scheduler and CLI processes."""
from contextlib import contextmanager
from functools import lru_cache, wraps
from pathlib import Path

from filelock import FileLock, Timeout


@lru_cache(maxsize=32)
def _lock_for_path(path: str) -> FileLock:
    return FileLock(path)


@contextmanager
def state_lock(state_dir: Path = Path("state")):
    directory = Path(state_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    lock = _lock_for_path(str(directory / ".scan.lock"))
    try:
        lock.acquire(timeout=0)
    except Timeout as exc:
        raise RuntimeError("Another scan or discovery save is running; try again after it finishes.") from exc
    try:
        yield
    finally:
        lock.release()


def exclusive_scan(func):
    @wraps(func)
    def wrapped(*args, **kwargs):
        with state_lock():
            return func(*args, **kwargs)
    return wrapped
