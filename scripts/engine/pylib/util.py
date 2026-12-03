"""Shared helpers: where the kit is, reading JSON, hashing."""

import hashlib
import json
import os

from .events import EngineError

ENGINE_VERSION = "2.0.0"
# The kit root holds scripts/engine/, config/ and app/ (see lib/Util.ps1).
KIT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
CHUNK = 1024 * 1024


def kit(*parts):
    return os.path.join(KIT_ROOT, *parts)


def read_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:  # Windows PowerShell writes a byte-order mark
        return json.load(f)


def write_json(path, value):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, indent=1, ensure_ascii=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def sha256_file(path):
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while True:
            block = f.read(CHUNK)
            if not block:
                break
            h.update(block)
            size += len(block)
    return h.hexdigest(), size


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def config_path(explicit=None):
    """The config every copy of Phoenix shares. On Linux: $XDG_CONFIG_HOME/Phoenix."""
    home = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    for c in (explicit, os.environ.get("PHOENIX_CONFIG"), os.path.join(home, "Phoenix", "phoenix.config.json"),
              kit("phoenix.config.json"), kit("config", "phoenix.example.json")):
        if c and os.path.isfile(c):
            return c
    raise EngineError("No Phoenix config found.")


def want_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [v for v in value if v]
    return [value]
