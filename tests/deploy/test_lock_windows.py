"""The deploy lock's Windows branch, run on any OS against a stand-in msvcrt that
keeps Windows' rules: a byte range locked through one handle refuses every other
handle, and reading a locked byte through another handle fails. Before this branch
existed the lock did nothing on Windows (no fcntl there), so two deploys of one app
could both commit. On a real Windows machine tests/deploy/test_apply_dryrun.py
exercises the same code against the real msvcrt, across processes."""
import errno
import os

import pytest

from deploy import lock


class FakeMsvcrt:
    LK_NBLCK, LK_UNLCK = 2, 0

    def __init__(self):
        self.held = {}                          # (inode, offset) -> fd holding it

    def locking(self, fd, mode, nbytes):
        key = (os.fstat(fd).st_ino, os.lseek(fd, 0, os.SEEK_CUR))
        if mode == self.LK_NBLCK:
            if self.held.get(key, fd) != fd:
                raise OSError(errno.EACCES, "Permission denied")
            self.held[key] = fd
        elif mode == self.LK_UNLCK:
            assert self.held.pop(key) == fd, "unlocking a byte this handle does not hold"

    def blocks_read(self, fd, start, n):
        ino = os.fstat(fd).st_ino
        return any(i == ino and start <= off < start + n and holder != fd
                   for (i, off), holder in self.held.items())


@pytest.fixture
def windows(monkeypatch):
    fake = FakeMsvcrt()
    monkeypatch.setattr(lock, "fcntl", None)
    monkeypatch.setattr(lock, "msvcrt", fake)
    real_read = os.read

    def read(fd, n):                            # Windows locks are mandatory
        if fake.blocks_read(fd, os.lseek(fd, 0, os.SEEK_CUR), n):
            raise OSError(errno.EACCES, "locked")
        return real_read(fd, n)
    monkeypatch.setattr(lock.os, "read", read)
    return fake


def test_a_second_deploy_of_the_same_app_is_refused_and_told_the_holder(windows, tmp_path):
    db = str(tmp_path / "runs.db")
    with lock.app_lock(db, "com.acme.habits") as path:
        assert path.read_text() == str(os.getpid())        # the pid, at the start of the file
        with pytest.raises(lock.DeployLocked, match=f"pid {os.getpid()}"):
            with lock.app_lock(db, "com.acme.habits"):
                pass
    assert windows.held == {}                              # released on the way out


def test_the_lock_is_free_again_after_release_and_per_app(windows, tmp_path):
    db = str(tmp_path / "runs.db")
    with lock.app_lock(db, "com.acme.habits"):
        with lock.app_lock(db, "com.other.app"):           # another app: not blocked
            pass
    with lock.app_lock(db, "com.acme.habits"):             # the same app, after release
        pass


def test_the_locked_byte_is_past_the_pid_and_the_file_stays_small(windows, tmp_path):
    db = str(tmp_path / "runs.db")
    with lock.app_lock(db, "com.acme.habits") as path:
        (offset,) = [off for (_, off) in windows.held]
        assert offset == lock._WIN_LOCK_OFFSET > len(str(os.getpid()))
        assert path.stat().st_size == len(str(os.getpid()))
