"""Acting lock (spec 1.14)."""

import os
import stat
import subprocess
import sys

import pytest

from palantiri.safety.lock import ACTING, ActingLock, ActingLockError, default_path


def test_default_path():
    assert str(default_path()).endswith(os.path.join(".palantiri", "acting.lock"))


def test_exclusive_and_released(tmp_path):
    path = tmp_path / "pal" / "acting.lock"
    a = ActingLock(path)
    a.acquire()
    assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    b = ActingLock(path)
    with pytest.raises(ActingLockError) as info:
        b.acquire()
    assert info.value.code == "agent_acting"
    assert str(info.value) == ACTING
    a.release()
    b.acquire()
    b.release()


def test_other_process_is_refused(tmp_path):
    path = tmp_path / "acting.lock"
    with ActingLock(path):
        code = (
            "import sys\n"
            "from palantiri.safety.lock import ActingLock, ActingLockError\n"
            "try:\n"
            f"    ActingLock({str(path)!r}).acquire()\n"
            "except ActingLockError as e:\n"
            "    sys.exit(2 if e.code == 'agent_acting' else 3)\n"
        )
        assert subprocess.run([sys.executable, "-c", code]).returncode == 2


def test_lock_dies_with_process(tmp_path):
    path = tmp_path / "acting.lock"
    code = f"from palantiri.safety.lock import ActingLock; ActingLock({str(path)!r}).acquire()"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
    with ActingLock(path) as lock:
        assert lock.held


def test_cannot_create(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    os.chmod(ro, 0o500)
    try:
        with pytest.raises(ActingLockError) as info:
            ActingLock(ro / "sub" / "acting.lock").acquire()
        assert info.value.code == "acting_lock"
        assert info.value.message.startswith("Palantiri cannot create its acting lock (")
        assert info.value.message.endswith(
            "so it will not act. Check that your home folder is writable, then try again.")
    finally:
        os.chmod(ro, 0o700)
