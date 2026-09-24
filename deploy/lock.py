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

The OS releases the lock when the process dies, so a crash never leaves a stale
lock; the pid in the file is only there to name the holder in the message. POSIX
uses flock. Windows has no fcntl, and this module used to run UNLOCKED there; it
uses msvcrt.locking, a byte-range lock the OS holds against other handles and
processes alike. Windows locks are mandatory (a locked byte cannot be read), so
the lock sits on one byte far past the pid, which stays readable.
"""
from __future__ import annotations

import errno
import os
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:                                   # Windows
    fcntl = None
try:
    import msvcrt
except ImportError:                                   # POSIX
    msvcrt = None

_WIN_LOCK_OFFSET = 1 << 20      # the byte msvcrt locks: past the pid, never written
# "held by someone else": flock -> EAGAIN/EWOULDBLOCK (EACCES on some systems);
# msvcrt.locking with LK_NBLCK -> EACCES or EDEADLOCK.
_BUSY = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}


def _lock(handle: int) -> None:
    if fcntl is not None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:
        os.lseek(handle, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)


def _unlock(handle: int) -> None:
    if fcntl is not None:
        fcntl.flock(handle, fcntl.LOCK_UN)
    else:
        os.lseek(handle, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)


class DeployLocked(RuntimeError):
    """Another deploy holds this app's lock."""


def lock_path(db_path: str, package_name: str) -> Path:
    return Path(f"{db_path}.{package_name}.lock")


@contextmanager
def app_lock(db_path: str, package_name: str, *, enabled: bool = True):
    """Hold this app's deploy lock for the block, or raise DeployLocked."""
    path = lock_path(db_path, package_name)
    if not enabled:
        yield path
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    try:
        try:
            _lock(handle)
        except OSError as e:
            if e.errno not in _BUSY:
                raise
            os.lseek(handle, 0, os.SEEK_SET)
            holder = os.read(handle, 64).decode("utf-8", "replace").strip() or "another process"
            raise DeployLocked(
                f"a deploy of {package_name!r} is already running (pid {holder}). "
                f"Wait for it to finish, or delete {path} if no such process exists."
            ) from None
        os.lseek(handle, 0, os.SEEK_SET)
        os.ftruncate(handle, 0)
        os.write(handle, str(os.getpid()).encode())
        os.fsync(handle)
        try:
            yield path
        finally:
            _unlock(handle)
    finally:
        os.close(handle)
