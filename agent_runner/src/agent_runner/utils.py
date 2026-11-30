"""Utilities shared by agent runner processes."""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def acquire_file_semaphore(name: str, capacity: int) -> Iterator[None]:
    """Reserve one slot in a named semaphore shared by local processes."""
    if capacity < 1:
        raise ValueError('Semaphore capacity must be positive')
    if name in {'', '.', '..'} or '/' in name:
        raise ValueError('Semaphore name must be a single path component')
    lock_dir = Path(f'/tmp/{name}-{os.getuid()}')
    lock_dir.mkdir(mode=0o700, exist_ok=True)
    slot = _acquire_file_slot(lock_dir, capacity)
    with slot:
        yield


def _acquire_file_slot(lock_dir: Path, capacity: int):
    """Lock the first available slot, waiting until one can be reserved."""
    # Keep the lock files in place so all callers lock the same inodes.
    while True:
        for index in range(capacity):
            path = lock_dir / str(index)
            slot = path.open('a')
            try:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                slot.close()
                continue
            except BaseException:
                slot.close()
                raise
            return slot
        time.sleep(0.1)
