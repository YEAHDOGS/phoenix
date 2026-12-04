"""Talking to an Android phone over adb, without root.

Everything the engine asks a phone goes through `shell` here, and every path
that goes into a phone's shell is quoted by `q`. Files move with adb's own
`pull` and `push`, which take their paths as arguments, not through a shell.
"""

import os
import re
import shutil
import subprocess

from . import util
from .events import EngineError


def find(args):
    for c in (args.get("adbPath"), os.environ.get("PHOENIX_ADB"), os.environ.get("CASTLE_ADB"),
              util.kit("config", "loadout", "platform-tools", "adb")):
        if c and os.path.isfile(c):
            return os.path.abspath(c)
    on_path = shutil.which("adb")
    if on_path:
        return on_path
    raise EngineError('adb was not found. Install android-tools (Arch: pacman -S android-tools), or pass adbPath.')


def run(adb, arguments, timeout=120):
    """Runs adb; returns (code, stdout, stderr) as text."""
    try:
        p = subprocess.run([adb] + list(arguments), stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise EngineError(f"adb did not answer within {timeout} seconds.")
    except OSError as e:
        raise EngineError(f"adb did not start: {e}")
    return p.returncode, p.stdout.decode("utf-8", "replace").replace("\r", ""), p.stderr.decode("utf-8", "replace")


def shell(adb, serial, command, timeout=120):
    return run(adb, ["-s", serial, "shell", command], timeout)


def q(text):
    """One argument for the phone's shell."""
    return "'" + text.replace("'", "'\\''") + "'"


def devices(adb):
    code, out, _ = run(adb, ["devices", "-l"], 30)
    found = []
    for line in out.split("\n"):
        m = re.match(r"^(\S+)\s+(device|unauthorized|offline)\b(.*)$", line)
        if not m:
            continue
        model = re.search(r"model:(\S+)", m.group(3))
        found.append({"serial": m.group(1), "state": m.group(2), "model": model.group(1).replace("_", " ") if model else ""})
    return found


def resolve_serial(adb, serial):
    found = devices(adb)
    if serial:
        d = next((d for d in found if d["serial"] == serial), None)
        if not d:
            raise EngineError(f"No Android device '{serial}' is connected.")
    else:
        ready = [d for d in found if d["state"] == "device"]
        if not ready:
            if any(d["state"] == "unauthorized" for d in found):
                raise EngineError('The phone is connected but has not allowed this computer. Unlock it and accept "Allow USB debugging".')
            raise EngineError("No Android device is connected. Plug it in with USB debugging on.")
        if len(ready) > 1:
            raise EngineError(f"More than one Android device is connected ({', '.join(d['serial'] for d in ready)}). Say which with serial.")
        d = ready[0]
    if d["state"] != "device":
        raise EngineError(f"Android device '{d['serial']}' is {d['state']}. Unlock it and accept \"Allow USB debugging\".")
    return d["serial"]


def props(adb, serial):
    """getprop as a dict."""
    _, out, _ = shell(adb, serial, "getprop", 30)
    return {m.group(1): m.group(2) for m in re.finditer(r"^\[([^\]]+)\]: \[(.*)\]$", out, re.M)}


def describe(adb, serial):
    p = props(adb, serial)
    return {
        "serial": serial,
        "model": p.get("ro.product.model", ""),
        "manufacturer": p.get("ro.product.manufacturer", ""),
        "codename": p.get("ro.product.device", ""),
        "release": p.get("ro.build.version.release", ""),
        "sdk": int(p["ro.build.version.sdk"]) if p.get("ro.build.version.sdk", "").isdigit() else None,
    }


def free_bytes(adb, serial):
    _, out, _ = shell(adb, serial, "df -k /data", 30)
    for line in out.split("\n"):
        cols = line.split()
        if len(cols) >= 4 and cols[3].isdigit() and cols[1].isdigit():
            return int(cols[3]) * 1024
    return None
