"""NDJSON events, the same ones scripts/engine/lib/Events.ps1 writes.

Every command reports through these and nothing else writes to stdout. One
"result" event ends every command. A Linux host adds one event type, "file":
a backup that streams (see backup.py) says so after each file is complete, so
whoever started it can take the file away before the next one lands.
"""

import json
import sys
import time

_log_path = None


def set_log_path(path):
    global _log_path
    _log_path = path or None


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def emit(kind, **fields):
    event = {"t": kind, "ts": now()}
    event.update(fields)
    line = json.dumps(event, separators=(",", ":"), ensure_ascii=False)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    if _log_path:
        try:
            with open(_log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def log(msg, level="info"):
    emit("log", level=level, msg=msg)


def progress(step, pct, msg=""):
    emit("progress", step=step, pct=int(pct), msg=msg)


def result(ok, data):
    emit("result", ok=bool(ok), data=data)


class EngineError(Exception):
    """A failure the person can read: its text is the whole message."""
