"""Real child-process fault injection; only uses caller-provided local test DBs."""
import sys
from controller import Controller, PersistentSink


def main():
    db, sink_path, mode, stamp = sys.argv[1:]
    control = Controller(db, clock=lambda: float(stamp))
    sink = PersistentSink(sink_path)
    if mode == "after_event":
        control.dispatch_event("operation:op-1:settled", sink, crashpoint=mode)
    else:
        epoch = control.activate("host-1", "run-1", "synthetic-human-activation")
        control.prepare("op-1", "host-1", "run-1", "grant-1", "counter",
                        "synthetic://local/counter", {"delta": 1}, 100, epoch)
        control.execute("op-1", epoch, sink, crashpoint=mode)
    raise AssertionError("fault injection failed to terminate process")


if __name__ == "__main__":
    main()
