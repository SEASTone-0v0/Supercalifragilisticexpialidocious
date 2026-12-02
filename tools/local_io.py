import contextlib
import errno
import os
from pathlib import Path
import tempfile
from time import monotonic, sleep


@contextlib.contextmanager
def locked(home, timeout=10.0):
    """An OS-owned byte lock is released even on process termination."""
    home.mkdir(parents=True, exist_ok=True)
    lock_path = home / ".chief.lock"
    with lock_path.open("a+b") as f:
        deadline = monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise
                remaining = deadline - monotonic()
                if remaining > 0:
                    sleep(min(0.05, remaining))
                if monotonic() >= deadline:
                    raise TimeoutError(f"Failed to acquire lock within {timeout:.1f}s: {lock_path.name}") from error
        yield


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
