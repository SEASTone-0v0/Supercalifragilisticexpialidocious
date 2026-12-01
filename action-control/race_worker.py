"""Two real processes contend on the same SQLite budget after a file barrier."""
from pathlib import Path
import sys
import time
from controller import Controller, Denied


def main():
    db, index, stamp = sys.argv[1:]
    if index not in ("0", "1"):
        raise ValueError("test worker index must be 0/1")
    control = Controller(db, clock=lambda: float(stamp))
    directory = Path(control.path).parent
    (directory / (index + ".ready")).write_text("ready", encoding="ascii")
    deadline = time.monotonic() + 10
    while not (directory / "start-race").exists():
        if time.monotonic() >= deadline:
            return 11
        time.sleep(0.01)
    try:
        control.bind_run("process-" + index, "r", {"synthetic": True},
                         "process-account-" + index, reserve_cents=2000)
    except Denied:
        return 10
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
