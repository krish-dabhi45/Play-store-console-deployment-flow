"""One deploy at a time per app.

The idempotency guard in apply.deploy() reads the run's status once, at the
start. Two processes launched together both read "not completed", both open an
edit and both commit — two publishes of the same intent, and whichever edit
Google serialises second may overwrite the first. The guard cannot close that
window on its own because a run lasts minutes while the read is instantaneous.

So the whole run is held under an exclusive advisory lock on a file next to the
run database, taken non-blocking: a second process is told who holds it and
exits, rather than queueing behind a deploy that may prompt for approval.

The lock is per package, not per run id: two DIFFERENT specs for the same app
racing is the same hazard, since Google's edits are per application.

flock is released by the OS when the process dies, so a crash never leaves a
stale lock; the pid in the file is only there to name the holder in the message.
"""
from __future__ import annotations

import errno
import os
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:                                   # pragma: no cover - Windows
    fcntl = None


class DeployLocked(RuntimeError):
    """Another deploy holds this app's lock."""


def lock_path(db_path: str, package_name: str) -> Path:
    return Path(f"{db_path}.{package_name}.lock")


@contextmanager
def app_lock(db_path: str, package_name: str, *, enabled: bool = True):
    """Hold this app's deploy lock for the block, or raise DeployLocked."""
    path = lock_path(db_path, package_name)
    if not enabled or fcntl is None:
        yield path
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            holder = os.read(handle, 64).decode("utf-8", "replace").strip() or "another process"
            raise DeployLocked(
                f"a deploy of {package_name!r} is already running (pid {holder}). "
                f"Wait for it to finish, or delete {path} if no such process exists."
            ) from None
        os.ftruncate(handle, 0)
        os.write(handle, str(os.getpid()).encode())
        os.fsync(handle)
        try:
            yield path
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        os.close(handle)
