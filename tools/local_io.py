import contextlib
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import errno
import os
from pathlib import Path
import tempfile
from time import monotonic, sleep


@contextlib.contextmanager
def locked(home, timeout=10.0, *, create=True):
    """An OS-owned byte lock is released even on process termination."""
    if create:
        home.mkdir(parents=True, exist_ok=True)
    lock_path = home / ".chief.lock"
    with lock_path.open("a+b" if create else "r+b") as f:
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


def local_time(instant, zone):
    try:
        return instant.astimezone(ZoneInfo(zone))
    except ZoneInfoNotFoundError:
        if os.name != "nt":
            raise
    # Standard Windows Python has no bundled tzdb. Windows ICU supplies IANA rules.
    import ctypes as c
    icu = c.CDLL("icu.dll")
    icu.ucal_open.restype = c.c_void_p
    status = c.c_int(0)
    calendar = icu.ucal_open(c.c_wchar_p(zone), -1, None, 1, c.byref(status))
    if not calendar or status.value > 0:
        raise ValueError("invalid timezone")
    handle = c.c_void_p(calendar)
    try:
        icu.ucal_setMillis(handle, c.c_double(instant.timestamp()*1000), c.byref(status))
        offset = sum(icu.ucal_get(handle, field, c.byref(status)) for field in (15, 16))
        if status.value > 0:
            raise ValueError("calendar conversion failed")
        return instant.astimezone(timezone(timedelta(milliseconds=offset)))
    finally:
        icu.ucal_close(handle)
