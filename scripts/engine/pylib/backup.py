"""Device backups and restores on a Linux host. See docs/DEVICE-BACKUP.md.

A backup is a *set*: a folder holding `manifest.json` (schema
phoenix-device-backup/v1) and a `files/` tree. Every file in the tree is in
the manifest with its size and SHA-256, so a set can be checked at any time,
anywhere, with nothing but the set.

Android phones are read over adb with no root, which decides what a set can
hold (`capabilities` asks the phone itself):
  storage  the shared storage (/sdcard): photos, videos, music, downloads,
           documents. Not Android/data and Android/obb, which Android 11 and
           later close to USB.
  apps     the installers (APKs) of the apps the person installed, so they
           can be put back without a store. Not what the apps keep privately:
           no root, no reading that.
  records  contacts, messages and the call list, as the phone's own providers
           print them. Kept to read; Android takes them back only from the
           default phone or messages app, so they are not restored.
  device   what the phone is and how it is set (getprop, settings). To read.

Integrity. Each file is hashed on the phone (sha256sum) and again once it has
landed; the two must agree or the file is fetched again, and if they still
differ it is left out and named as failed. A set whose every file agreed is
`complete`.

Restores only ever add. Onto a phone or into a folder, a file that is already
there and identical is left; one that differs is left too (or the restored copy
is put beside it under another name). Nothing is overwritten or deleted, and
nothing is written without the word RESTORE.

A Windows PC makes sets of the same shape itself (scripts/backup/
Backup-WindowsDevice.ps1); `backup-verify` and a restore into a folder read
them the same way.
"""

import hashlib
import os
import re
import secrets
import shutil
import time

from . import adb as A
from . import util
from .events import EngineError, emit, log, now, progress

SCHEMA = "phoenix-device-backup/v1"
PARTS = ("storage", "apps", "records", "device")
# Never part of a set: previews the gallery redraws, and what is already in the trash.
SKIP_DIRS = (".thumbnails",)
SKIP_PREFIXES = (".trashed-", ".pending-")
# Closed to USB since Android 11; a set says so instead of failing on them.
CLOSED = ("Android/data", "Android/obb")
RECORDS = (("contacts", "content://com.android.contacts/data"), ("sms", "content://sms"), ("calls", "content://call_log/calls"))
FOLDER = re.compile(r"^[^/\x00-\x1f]+(/[^/\x00-\x1f]+)*$")
# An Android package name: two or more dotted parts, each a letter then letters, digits or _.
PACKAGE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")
PART_NAME = re.compile(r"^[a-z][a-z0-9-]*$")

def provider_ok(code, out):
    """A content provider answered: rows, or plainly none. Anything else is a refusal."""
    return code == 0 and (out.startswith("Row:") or out.startswith("No result found"))


# --- what the phone allows ------------------------------------------------------

def capabilities(adb, serial):
    """Asks the phone what this computer may read and write on it."""
    def ok(cmd, timeout=30):
        code, out, err = A.shell(adb, serial, cmd, timeout)
        return code == 0, out, err

    uid_ok, uid, _ = ok("id -u")
    root = uid_ok and uid.strip() == "0"
    storage, _, _ = ok("ls /sdcard/ >/dev/null")
    closed, _, _ = ok("ls /sdcard/Android/data/ >/dev/null 2>&1")
    hashes, _, _ = ok("command -v sha256sum >/dev/null")
    pm, packages, _ = ok("pm list packages -3")
    records = {}
    for name, uri in RECORDS:
        code, out, err = A.shell(adb, serial, f"content query --uri {uri} --projection _id", 60)
        good = provider_ok(code, out)
        records[name] = {"read": good, "rows": len(re.findall(r"^Row: ", out, re.M)) if good else None,
                         "why": None if good else (out + err).strip().split("\n")[0][:200] or "the phone did not answer"}
    return {
        "device": A.describe(adb, serial),
        "root": root,
        "storage": {"read": storage, "write": storage, "closed": [] if closed else ["/sdcard/" + c for c in CLOSED]},
        "apps": {"installers": pm, "count": len(re.findall(r"^package:", packages, re.M)) if pm else 0, "privateData": root,
                 "why": None if root else "What apps keep privately (sign-ins, saves, chats) is closed without root. Android's own `adb backup` no longer returns it for current apps, so Phoenix does not use it."},
        "records": records,
        "recordsRestore": False,
        "deviceHash": hashes,
        "restore": {"storage": storage, "apps": pm, "records": False},
    }


def cmd_capabilities(args):
    adb = A.find(args)
    serial = A.resolve_serial(adb, str(args.get("serial") or ""))
    return capabilities(adb, serial)


def cmd_devices(args):
    adb = A.find(args)
    found = A.devices(adb)
    for d in found:
        if d["state"] == "device":
            d.update(A.describe(adb, d["serial"]))
    return {"adb": adb, "devices": found}


# --- reading a phone ------------------------------------------------------------

def wanted_parts(args):
    parts = [str(p) for p in util.want_list(args.get("parts"))] or ["storage", "apps", "records", "device"]
    bad = [p for p in parts if p not in PARTS]
    if bad:
        raise EngineError(f"A backup is made of {', '.join(PARTS)}; not '{bad[0]}'.")
    return parts


def storage_roots(adb, serial, folders):
    """The folders on shared storage to read, and what is left out and why."""
    skipped = []
    folders = [str(f).strip("/") for f in util.want_list(folders)] or ["*"]
    if folders != ["*"]:
        for f in folders:
            if not FOLDER.match(f) or ".." in f.split("/"):
                raise EngineError(f"'{f}' is not a folder on the phone's shared storage.")
            if any(f == c or f.startswith(c + "/") for c in CLOSED):
                raise EngineError(f"/sdcard/{f} is closed to USB on this version of Android.")
            # A folder that is not there is a mistake in the asking, not an empty backup.
            if A.shell(adb, serial, f"test -d {A.q('/sdcard/' + f)}", 30)[0] != 0:
                raise EngineError(f"There is no folder /sdcard/{f} on the phone.")
        return ["/sdcard/" + f for f in folders], False, skipped
    code, out, err = A.shell(adb, serial, "find /sdcard/ -mindepth 1 -maxdepth 1 -type d 2>/dev/null", 60)
    if code != 0 and not out.strip():
        raise EngineError("The phone's shared storage could not be read. Unlock the phone and try again.")
    roots = []
    for line in sorted(l for l in out.split("\n") if l.startswith("/sdcard/")):
        name = line[len("/sdcard/"):].strip("/")
        if name == "Android":
            if A.shell(adb, serial, "test -d /sdcard/Android/media", 30)[0] == 0:
                roots.append("/sdcard/Android/media")
            skipped.extend({"source": "/sdcard/" + c, "why": "closed to USB since Android 11"} for c in CLOSED)
        elif name:
            roots.append("/sdcard/" + name)
    return roots, True, skipped


def list_files(adb, serial, root, depth=""):
    """Every file under `root` on the phone: ([(path, size, mtime)], why). `why` is None
    when the whole folder was read; otherwise it says what stopped part of it, and the
    files that could be read are still there."""
    code, out, err = A.shell(adb, serial, f"find {A.q(root)}/ {depth}-type f -exec stat -c '%s %Y %n' {{}} +", 900)
    files = []
    for line in out.split("\n"):
        m = re.match(r"^(\d+) (\d+) (/.+)$", line)
        if m:
            files.append((m.group(3).replace("//", "/"), int(m.group(1)), int(m.group(2))))
    why = None
    if code != 0:
        why = err.strip().split("\n")[0][:200] or f"the phone could not list it all (find ended with {code})"
    return files, why


def left_out(rel):
    parts = rel.split("/")
    if any(p in SKIP_DIRS for p in parts[:-1]):
        return "a preview the gallery makes again"
    if parts[-1].startswith(SKIP_PREFIXES):
        return "already in the phone's trash"
    if any(p in ("", ".", "..") or "\x00" in p for p in parts):
        return "its name cannot be kept safely"
    return None


def device_hashes(adb, serial, directory, size):
    """sha256sum of the files directly in one folder on the phone."""
    timeout = max(300, int(size / (4 * 1024 * 1024)) + 120)
    _, out, _ = A.shell(adb, serial, f"find {A.q(directory)}/ -maxdepth 1 -type f -exec sha256sum {{}} + 2>/dev/null", timeout)
    return {m.group(2).replace("//", "/"): m.group(1) for m in re.finditer(r"^([0-9a-f]{64})\s+(/.+)$", out, re.M)}


def device_hash(adb, serial, path):
    _, out, _ = A.shell(adb, serial, f"sha256sum {A.q(path)} 2>/dev/null", 1800)
    m = re.match(r"^([0-9a-f]{64})\s", out)
    return m.group(1) if m else None


def storage_listing(adb, serial, folders):
    """What shared storage holds: (entries, roots, skipped, unread). `unread` names each
    folder the phone would not list in full; a set that has any is not complete."""
    roots, whole, skipped = storage_roots(adb, serial, folders)
    entries, unread = [], []
    listed = [(r, list_files(adb, serial, r)) for r in roots]
    if whole:
        listed.append(("/sdcard", list_files(adb, serial, "/sdcard", "-maxdepth 1 ")))
    for root, (files, why) in listed:
        if why:
            unread.append({"source": root, "why": why})
            log(f"Could not read all of {root}: {why}", "warn")
        for path, size, mtime in files:
            rel = path[len("/sdcard/"):]
            why = left_out(rel)
            if why:
                skipped.append({"source": path, "why": why})
                continue
            entries.append({"part": "storage", "source": path, "path": "files/storage/" + rel, "size": size, "mtime": mtime})
    return entries, roots, skipped, unread


def apps_listing(adb, serial):
    code, out, err = A.shell(adb, serial, "pm list packages -3", 60)
    if code != 0:
        raise EngineError(f"The phone would not list its apps: {(out + err).strip()[:200]}")
    apps, entries = [], []
    for pkg in sorted(set(re.findall(r"^package:(\S+)$", out, re.M))):
        if not PACKAGE.match(pkg):
            continue
        _, paths, _ = A.shell(adb, serial, f"pm path {pkg}", 30)
        apks = [p for p in re.findall(r"^package:(/\S.*)$", paths, re.M) if p.endswith(".apk")]
        _, info, _ = A.shell(adb, serial, f"dumpsys package {pkg}", 60)
        name = re.search(r"versionName=(\S+)", info)
        code_ = re.search(r"versionCode=(\d+)", info)
        installer = re.search(r"installerPackageName=(\S+)", info)
        app = {"package": pkg, "versionName": name.group(1) if name else "", "versionCode": int(code_.group(1)) if code_ else None,
               "installer": installer.group(1) if installer and installer.group(1) != "null" else "", "apks": []}
        for apk in apks:
            path = f"files/apps/{pkg}/{os.path.basename(apk)}"
            app["apks"].append(path)
            entries.append({"part": "apps", "source": apk, "path": path, "size": None, "mtime": None})
        apps.append(app)
    return apps, entries


def cmd_plan(args):
    """What a backup would hold. Reads names and sizes; copies nothing."""
    adb = A.find(args)
    serial = A.resolve_serial(adb, str(args.get("serial") or ""))
    parts = wanted_parts(args)
    plan = {"platform": "android", "device": A.describe(adb, serial), "parts": {}, "skipped": []}
    if "storage" in parts:
        entries, roots, skipped, unread = storage_listing(adb, serial, args.get("folders"))
        by_folder = {}
        for e in entries:
            top = e["path"].split("/")[2] if e["path"].count("/") > 2 else "(top)"
            f = by_folder.setdefault(top, {"folder": top, "files": 0, "bytes": 0})
            f["files"] += 1
            f["bytes"] += e["size"]
        plan["parts"]["storage"] = {"files": len(entries), "bytes": sum(e["size"] for e in entries), "folders": sorted(by_folder.values(), key=lambda f: -f["bytes"])}
        plan["skipped"] = skipped[:200]
        plan["skippedCount"] = len(skipped)
        plan["unread"] = unread
    if "apps" in parts:
        apps, entries = apps_listing(adb, serial)
        plan["parts"]["apps"] = {"apps": len(apps), "files": len(entries), "packages": [a["package"] for a in apps]}
    if "records" in parts:
        plan["parts"]["records"] = {name: None for name, _ in RECORDS}
    if "device" in parts:
        plan["parts"]["device"] = {}
    plan["freeOnPhone"] = A.free_bytes(adb, serial)
    return plan


# --- making a set ---------------------------------------------------------------

class Writer:
    """Where a set's files land, and who is told. With `stream`, each finished file is
    announced with a "file" event and may be gone the moment after: whoever runs the
    engine is taking it into its own store (Castle seals it into the person's space)."""

    def __init__(self, dest, stream):
        self.dest = dest
        self.stream = stream

    def local(self, rel):
        path = os.path.join(self.dest, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return path

    def done(self, rel, sha, size, reuse=None):
        if self.stream:
            fields = {"path": rel, "sha256": sha, "size": size}
            if reuse:
                fields["reuse"] = reuse
            emit("file", **fields)


def new_set_id():
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(2)


def previous_files(args):
    """The last set of this phone, when there is one: source path -> its file entry."""
    path = str(args.get("previous") or "")
    if not path:
        return {}, None, ""
    manifest_path = path if path.endswith(".json") else os.path.join(path, "manifest.json")
    try:
        m = util.read_json(manifest_path)
    except (OSError, ValueError):
        return {}, None, ""
    if m.get("schema") != SCHEMA:
        return {}, None, ""
    root = str(args.get("previousRoot") or os.path.dirname(manifest_path))
    return {f["source"]: f for f in m.get("files", []) if f.get("sha256")}, root, str(m.get("id", ""))


def cmd_run(args):
    adb = A.find(args)
    serial = A.resolve_serial(adb, str(args.get("serial") or ""))
    parts = wanted_parts(args)
    dest = str(args.get("dest") or "")
    if not dest or not os.path.isabs(dest):
        raise EngineError("backup-run: say where the set goes, with dest (a full path).")
    stream = bool(args.get("stream"))
    set_id = str(args.get("id") or new_set_id())
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", set_id):
        raise EngineError("backup-run: a set id is letters, digits, dots and dashes.")
    if os.path.exists(os.path.join(dest, "manifest.json")):
        raise EngineError(f"There is already a set in {dest}. A set is never written over.")
    os.makedirs(dest, exist_ok=True)
    out = Writer(dest, stream)
    device = A.describe(adb, serial)
    has_hash = A.shell(adb, serial, "command -v sha256sum >/dev/null", 30)[0] == 0 and args.get("deviceHash") is not False
    prev, prev_root, prev_id = previous_files(args)

    entries, skipped, failed, apps, roots = [], [], [], [], []
    if "storage" in parts:
        progress("backup", 0, "Listing the phone's storage")
        entries, roots, skipped, unread = storage_listing(adb, serial, args.get("folders"))
        # A folder the phone would not list in full leaves the set incomplete.
        failed.extend(unread)
    if "apps" in parts:
        progress("backup", 0, "Listing the phone's apps")
        apps, app_entries = apps_listing(adb, serial)
        entries += app_entries

    need = sum(e["size"] or 0 for e in entries)
    free = shutil.disk_usage(dest).free
    if need > free:
        raise EngineError(f"Not enough room: the backup needs {need // 1048576} MB and {free // 1048576} MB is free where it goes.")

    # Hash on the phone first, one folder at a time, so a file is compared with what the
    # phone itself says it holds.
    hashes = {}
    if has_hash:
        folders = {}
        for e in entries:
            if e["part"] == "storage":
                f = folders.setdefault(os.path.dirname(e["source"]), 0)
                folders[os.path.dirname(e["source"])] = f + e["size"]
        for n, (folder, size) in enumerate(sorted(folders.items()), 1):
            progress("backup-hash", 100 * n / max(1, len(folders)), folder)
            hashes.update(device_hashes(adb, serial, folder, size))
        for e in entries:
            if e["part"] == "apps":
                h = device_hash(adb, serial, e["source"])
                if h:
                    hashes[e["source"]] = h

    files, done_bytes, reused, last = [], 0, 0, 0.0
    total = max(1, need)

    def fetch(e, local):
        code, said, err = A.run(adb, ["-s", serial, "pull", "-a", e["source"], local], max(600, int((e["size"] or 0) / (1024 * 1024)) + 600))
        if code != 0:
            return None, None, (said + err).strip().split("\n")[-1][:200] or "adb pull failed"
        sha, size = util.sha256_file(local)
        return sha, size, None

    for n, e in enumerate(entries, 1):
        if time.monotonic() - last > 0.5:
            last = time.monotonic()
            progress("backup", 100 * done_bytes / total, e["source"])
        want = hashes.get(e["source"])
        local = out.local(e["path"])
        old = prev.get(e["source"])
        # Unchanged since the last set (the phone's own hash says so): keep that copy.
        if want and old and old.get("sha256") == want:
            reuse = None
            if stream:
                reuse = old["path"]
            else:
                source = os.path.join(prev_root, *old["path"].split("/"))
                try:
                    try:
                        os.link(source, local)
                    except OSError:
                        shutil.copy2(source, local)
                    if util.sha256_file(local)[0] != want:
                        os.remove(local)
                        raise OSError("the kept copy no longer matches")
                    reuse = old["path"]
                except OSError:
                    reuse = None
            if reuse:
                files.append({"path": e["path"], "part": e["part"], "source": e["source"], "size": old["size"], "mtime": e["mtime"], "sha256": want, "verified": "device", "reused": prev_id})
                out.done(e["path"], want, old["size"], reuse)
                done_bytes += e["size"] or 0
                reused += 1
                continue
        sha, size, why = fetch(e, local)
        if not why and want and sha != want:
            # Changed while it was read, or damaged on the way: ask the phone again, once.
            want = device_hash(adb, serial, e["source"])
            sha, size, why = fetch(e, local)
            if not why and want and sha != want:
                why = "it kept changing while it was read"
        if not why and not want and e["size"] is not None and size != e["size"]:
            why = f"{size} bytes arrived of {e['size']}"
        if why:
            try:
                os.remove(local)
            except OSError:
                pass
            failed.append({"source": e["source"], "why": why})
            log(f"Could not take {e['source']}: {why}", "warn")
            continue
        files.append({"path": e["path"], "part": e["part"], "source": e["source"], "size": size, "mtime": e["mtime"], "sha256": sha, "verified": "device" if want else "local"})
        out.done(e["path"], sha, size)
        done_bytes += e["size"] or size

    def keep_text(rel, part, source, text):
        local = out.local(rel)
        with open(local, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        sha, size = util.sha256_file(local)
        files.append({"path": rel, "part": part, "source": source, "size": size, "mtime": int(time.time()), "sha256": sha, "verified": "local"})
        out.done(rel, sha, size)

    records = {}
    if "records" in parts:
        for name, uri in RECORDS:
            progress("backup", 99, f"Reading {name}")
            code, said, err = A.shell(adb, serial, f"content query --uri {uri}", 600)
            if provider_ok(code, said):
                rows = len(re.findall(r"^Row: ", said, re.M))
                keep_text(f"files/records/{name}.txt", "records", uri, said)
                records[name] = {"ok": True, "rows": rows}
            else:
                records[name] = {"ok": False, "why": (said + err).strip().split("\n")[0][:200] or "the phone did not answer"}
    if "device" in parts:
        _, said, _ = A.shell(adb, serial, "getprop", 60)
        keep_text("files/device/getprop.txt", "device", "getprop", said)
        for space in ("system", "secure", "global"):
            code, said, _ = A.shell(adb, serial, f"settings list {space}", 60)
            if code == 0:
                keep_text(f"files/device/settings-{space}.txt", "device", f"settings list {space}", said)
        _, said, _ = A.shell(adb, serial, "pm list packages -f", 60)
        keep_text("files/device/packages.txt", "device", "pm list packages -f", said)

    def part_total(part):
        mine = [f for f in files if f["part"] == part]
        return {"files": len(mine), "bytes": sum(f["size"] for f in mine)}

    summary = {p: part_total(p) for p in parts}
    if "storage" in parts:
        summary["storage"]["folders"] = roots
    if "apps" in parts:
        summary["apps"]["apps"] = len(apps)
    if "records" in parts:
        summary["records"].update(records)
    manifest = {
        "schema": SCHEMA, "id": set_id, "created": now(), "tool": f"phoenix.py {util.ENGINE_VERSION}", "platform": "android",
        "device": device, "parts": summary,
        "verify": {"hash": "sha256", "deviceHash": bool(has_hash)},
        "complete": not failed, "previous": prev_id or None, "reused": reused,
        "files": files, "apps": apps, "skipped": skipped, "failed": failed,
    }
    manifest_path = os.path.join(dest, "manifest.json")
    util.write_json(manifest_path, manifest)
    sha, size = util.sha256_file(manifest_path)
    out.done("manifest.json", sha, size)
    progress("backup", 100, "Done")
    return {
        "id": set_id, "dest": dest, "platform": "android", "device": device, "complete": not failed,
        "files": len(files), "bytes": sum(f["size"] for f in files), "reused": reused, "parts": summary,
        "failed": failed[:200], "failedCount": len(failed), "skippedCount": len(skipped),
        "deviceHash": bool(has_hash), "manifestSha256": sha,
    }


# --- checking a set -------------------------------------------------------------

def load_set(set_dir):
    if not set_dir or not os.path.isabs(set_dir):
        raise EngineError("Say which set, with its full path.")
    path = os.path.join(set_dir, "manifest.json")
    if not os.path.isfile(path):
        raise EngineError(f"There is no backup set in {set_dir}.")
    try:
        m = util.read_json(path)
    except ValueError:
        raise EngineError("The set's manifest is damaged: it is not readable JSON.")
    if m.get("schema") != SCHEMA:
        raise EngineError(f"That is not a Phoenix device backup (schema {m.get('schema')!r}).")
    paths = set()
    for f in m.get("files", []):
        rel = str(f.get("path", ""))
        part = str(f.get("part", ""))
        # Each file lies in its own part's folder: files/<part>/..., and nowhere else.
        if (not PART_NAME.match(part) or not rel.startswith(f"files/{part}/") or not safe_parts(rel.split("/"))
                or "\\" in rel or not re.match(r"^[0-9a-f]{64}$", str(f.get("sha256", "")))):
            raise EngineError(f"The set's manifest names a file it may not: {rel!r}.")
        paths.add(rel)
    for app in m.get("apps", []):
        package = str(app.get("package", ""))
        if not PACKAGE.match(package):
            raise EngineError(f"The set's manifest names an app it may not: {package!r}.")
        for apk in app.get("apks", []):
            if not str(apk).startswith(f"files/apps/{package}/") or apk not in paths:
                raise EngineError(f"The set's manifest names an installer it may not: {apk!r}.")
    return m


def safe_parts(parts):
    """Path parts that stay where they are put: none empty, none . or .., no NUL."""
    return bool(parts) and not any(p in ("", ".", "..") or "\x00" in p for p in parts)


def in_set(set_dir, rel):
    return os.path.join(set_dir, *rel.split("/"))


def cmd_verify(args):
    set_dir = str(args.get("set") or "")
    m = load_set(set_dir)
    missing, changed, checked, size_total = [], [], 0, 0
    files = m.get("files", [])
    total = max(1, sum(f.get("size") or 0 for f in files))
    last = 0.0
    for f in files:
        path = in_set(set_dir, f["path"])
        if time.monotonic() - last > 0.5:
            last = time.monotonic()
            progress("backup-verify", 100 * size_total / total, f["path"])
        if not os.path.isfile(path) or os.path.islink(path):
            missing.append(f["path"])
            continue
        sha, size = util.sha256_file(path)
        size_total += size
        if sha != f["sha256"] or size != f.get("size"):
            changed.append(f["path"])
        else:
            checked += 1
    known = {f["path"] for f in files}
    extra = []
    for folder, _dirs, names in os.walk(os.path.join(set_dir, "files")):
        for name in names:
            rel = os.path.relpath(os.path.join(folder, name), set_dir).replace(os.sep, "/")
            if rel not in known:
                extra.append(rel)
    sha, _ = util.sha256_file(os.path.join(set_dir, "manifest.json"))
    want = str(args.get("manifestSha256") or "")
    manifest_ok = not want or want == sha
    return {
        "id": m.get("id"), "platform": m.get("platform"), "device": m.get("device"), "complete": bool(m.get("complete")),
        # A set is good only when it is whole: every file there and intact, nothing added,
        # and nothing left out when it was made.
        "ok": not missing and not changed and not extra and manifest_ok and bool(m.get("complete")),
        "files": len(files), "intact": checked,
        "missing": missing[:200], "missingCount": len(missing), "changed": changed[:200], "changedCount": len(changed),
        "extra": extra[:200], "extraCount": len(extra), "manifestSha256": sha, "manifestMatches": manifest_ok,
    }


# --- putting a set back ---------------------------------------------------------

def stays_inside(root, folder):
    """Whether `folder` (which may not exist yet) is really under `root`: the part of it
    that exists is followed through any links first, so a link out is seen before
    anything is made behind it."""
    real_root = os.path.realpath(root)
    have = folder
    while not os.path.lexists(have):
        parent = os.path.dirname(have)
        if parent == have:
            return False
        have = parent
    real = os.path.realpath(have)
    return real == real_root or real.startswith(real_root + os.sep) or (not os.path.lexists(root) and real_root.startswith(real + os.sep))


def write_new(src, dst, sha256, mtime):
    """Copies `src` to `dst`, which must not exist, and never writes through a link: the
    copy goes into a new file made for it (O_EXCL, O_NOFOLLOW), is checked, and is then
    put in place with a hard link, which fails rather than replace anything that came to
    `dst` meanwhile. Returns None when the file is there, or why it is not."""
    part = f"{dst}.phoenix-part-{secrets.token_hex(4)}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(part, flags, 0o644)
    except OSError as e:
        return f"a file to write into could not be made: {e.strerror}"
    try:
        h = hashlib.sha256()
        with open(src, "rb") as source:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
                view = memoryview(chunk)
                while view:
                    view = view[os.write(fd, view):]
        os.fsync(fd)
        if h.hexdigest() != sha256:
            return "the written copy did not match"
        if mtime:
            os.utime(fd, (mtime, mtime))
        try:
            os.link(part, dst, follow_symlinks=False)
        except FileExistsError:
            return "something appeared there since the plan"
        except OSError as e:
            return f"it could not be put in place: {e.strerror}"
        mine = os.fstat(fd)
        placed = os.lstat(dst)
        if (placed.st_dev, placed.st_ino) != (mine.st_dev, mine.st_ino):
            # The file made for the copy was swapped while it was written: what was linked
            # is not ours, and it was linked to a name that was free, so it is taken away.
            os.unlink(dst)
            return "the file it was written into was changed by something else"
        return None
    except OSError as e:
        return f"it could not be written: {e.strerror}"
    finally:
        os.close(fd)
        try:
            os.unlink(part)
        except OSError:
            pass


def beside(name, set_id):
    stem, ext = os.path.splitext(name)
    # The id comes from the manifest; in a name it may not carry a slash or anything odd.
    set_id = re.sub(r"[^A-Za-z0-9._-]", "-", str(set_id or "")).strip(".") or "set"
    return f"{stem} (restored {set_id}){ext}"


def restore_target(args, m):
    t = args.get("target")
    if not isinstance(t, dict):
        raise EngineError("Say where to restore to, with target. There is no default: a restore never guesses.")
    kind = str(t.get("kind") or "")
    if kind == "folder":
        path = str(t.get("path") or "")
        if not path or not os.path.isabs(path):
            raise EngineError("A folder to restore into needs its full path.")
        return {"kind": "folder", "path": os.path.abspath(path)}
    if kind == "android":
        if m.get("platform") != "android":
            raise EngineError("Only a phone's backup goes back onto a phone.")
        root = str(t.get("root") or "/sdcard").rstrip("/")
        if not re.match(r"^/sdcard(/[A-Za-z0-9 ._-]+)*$", root) or ".." in root.split("/"):
            raise EngineError("A phone is restored under /sdcard, into a folder named with letters, digits, spaces, dots and dashes.")
        return {"kind": "android", "root": root, "serial": str(t.get("serial") or "")}
    raise EngineError("A set is restored into a folder or onto an Android phone.")


def restore_parts(args, m, target):
    have = list((m.get("parts") or {}).keys())
    parts = [str(p) for p in util.want_list(args.get("parts"))]
    if not parts:
        # Apps are installed for the whole phone, so they are never part of a restore unless asked.
        parts = [p for p in have if p != "apps"] if target["kind"] == "folder" else [p for p in have if p in ("storage",)]
    bad = [p for p in parts if p not in have]
    if bad:
        raise EngineError(f"This set has no '{bad[0]}' part.")
    if target["kind"] == "android" and any(p not in ("storage", "apps") for p in parts):
        raise EngineError("Onto a phone, files and apps can be restored. Contacts, messages and the call list cannot: Android takes them only from its own apps.")
    return parts


def conflict_rule(args):
    rule = str(args.get("conflict") or "skip")
    if rule not in ("skip", "keep-both"):
        raise EngineError("When a file is already there and differs: skip it, or keep-both.")
    return rule


def plan_folder(set_dir, m, target, parts):
    root = target["path"]
    real_set, real_root = os.path.realpath(set_dir), os.path.realpath(root)
    if os.path.commonpath([real_set, real_root]) in (real_set, real_root):
        raise EngineError("A set is not restored into itself, nor into a folder that holds it.")
    rows = []
    for f in m.get("files", []):
        if f["part"] not in parts:
            continue
        rel = f["path"][len("files/"):]
        dst = os.path.join(root, *rel.split("/"))
        state = "new"
        if os.path.lexists(dst):
            state = "same" if os.path.isfile(dst) and not os.path.islink(dst) and util.sha256_file(dst)[0] == f["sha256"] else "conflict"
        rows.append({"file": f, "to": dst, "state": state})
    return rows


def plan_android(adb, serial, m, target, parts):
    root = target["root"]
    # Android's shared storage does not tell IMG.jpg from img.jpg, so neither does the plan:
    # names are compared in lower case, and the phone's own spelling is the one hashed.
    there = {}
    _, out, _ = A.shell(adb, serial, f"find {A.q(root)}/ -type f -exec stat -c '%s %n' {{}} + 2>/dev/null", 900)
    for line in out.split("\n"):
        hit = re.match(r"^(\d+) (/.+)$", line)
        if hit:
            path = hit.group(2).replace("//", "/")
            there[path.lower()] = (int(hit.group(1)), path)
    rows = []
    for f in m.get("files", []):
        if f["part"] != "storage" or "storage" not in parts:
            continue
        # load_set has checked the path is files/storage/...; what follows is checked again
        # here, because it becomes a place on the phone.
        rel = f["path"].split("/")[2:]
        if not f["path"].startswith("files/storage/") or not safe_parts(rel):
            raise EngineError(f"The set's manifest names a file it may not: {f['path']!r}.")
        dst = root + "/" + "/".join(rel)
        state = "new"
        if dst.lower() in there:
            size, actual = there[dst.lower()]
            state = "same" if size == f["size"] and device_hash(adb, serial, actual) == f["sha256"] else "conflict"
        rows.append({"file": f, "to": dst, "state": state})
    apps = []
    if "apps" in parts:
        _, out, _ = A.shell(adb, serial, "pm list packages", 60)
        installed = set(re.findall(r"^package:(\S+)$", out, re.M))
        for app in m.get("apps", []):
            apps.append({"package": app["package"], "versionName": app.get("versionName", ""), "apks": app.get("apks", []),
                         "state": "installed" if app["package"] in installed else "new"})
    return rows, apps


def summarize(m, target, parts, rows, apps, rule):
    count = lambda s: len([r for r in rows if r["state"] == s])
    return {
        "set": m.get("id"), "platform": m.get("platform"), "target": target, "parts": parts, "conflict": rule,
        "new": count("new"), "same": count("same"), "conflicts": count("conflict"),
        "bytes": sum(r["file"]["size"] for r in rows if r["state"] == "new"),
        "conflictList": [r["to"] for r in rows if r["state"] == "conflict"][:200],
        "apps": [{"package": a["package"], "state": a["state"]} for a in apps],
        "notRestored": [p for p in (m.get("parts") or {}) if p not in parts],
    }


def restore(args, apply):
    set_dir = str(args.get("set") or "")
    m = load_set(set_dir)
    target = restore_target(args, m)
    parts = restore_parts(args, m, target)
    rule = conflict_rule(args)
    adb = serial = None
    apps = []
    if target["kind"] == "android":
        adb = A.find(args)
        serial = target["serial"] = A.resolve_serial(adb, target["serial"])
        rows, apps = plan_android(adb, serial, m, target, parts)
    else:
        rows = plan_folder(set_dir, m, target, parts)
    plan = summarize(m, target, parts, rows, apps, rule)
    if not apply:
        return plan
    if str(args.get("confirm") or "") != "RESTORE":
        raise EngineError("Nothing was restored: a restore needs the word RESTORE (confirm).")

    restored, kept_both, skipped, failed, done_bytes, last = 0, 0, 0, [], 0, 0.0
    total = max(1, sum(r["file"]["size"] for r in rows if r["state"] != "same"))
    has_hash = target["kind"] == "android" and A.shell(adb, serial, "command -v sha256sum >/dev/null", 30)[0] == 0
    for r in rows:
        f, dst = r["file"], r["to"]
        if r["state"] == "same":
            continue
        if r["state"] == "conflict":
            if rule == "skip":
                skipped += 1
                continue
            folder, name = (dst.rsplit("/", 1) if target["kind"] == "android" else os.path.split(dst))
            dst = (folder + "/" + beside(name, m.get("id"))) if target["kind"] == "android" else os.path.join(folder, beside(name, m.get("id")))
        if time.monotonic() - last > 0.5:
            last = time.monotonic()
            progress("restore", 100 * done_bytes / total, dst)
        src = in_set(set_dir, f["path"])
        # The copy in the set is checked right before it is used, every time.
        if not os.path.isfile(src) or util.sha256_file(src)[0] != f["sha256"]:
            failed.append({"file": f["path"], "why": "the copy in the set is missing or no longer matches its hash"})
            continue
        why = None
        if target["kind"] == "folder":
            if not stays_inside(target["path"], os.path.dirname(dst)):
                why = "its folder leads outside the place being restored to"
            elif os.path.lexists(dst):
                why = "something appeared there since the plan"
            else:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                why = write_new(src, dst, f["sha256"], f.get("mtime"))
        else:
            # adb push writes over whatever is there, so the phone is asked again right
            # before each file: the plan may be minutes old, and a kept-both name may be taken.
            there, _, _ = A.shell(adb, serial, f"test -e {A.q(dst)}", 30)
            if there == 0:
                why = "something is already there on the phone"
            elif there != 1:
                why = "the phone did not say whether something is already there"
        if why is None and target["kind"] == "android":
            code, said, err = A.run(adb, ["-s", serial, "push", src, dst], max(600, int(f["size"] / (1024 * 1024)) + 600))
            if code != 0:
                why = (said + err).strip().split("\n")[-1][:200] or "adb push failed"
            elif has_hash and device_hash(adb, serial, dst) != f["sha256"]:
                why = "the phone's copy did not match after it was written"
        if why:
            failed.append({"file": f["path"], "to": dst, "why": why})
            continue
        done_bytes += f["size"]
        restored += 1
        kept_both += r["state"] == "conflict"

    installed, app_failed = [], []
    for app in apps:
        if app["state"] != "new":
            continue
        local = [in_set(set_dir, p) for p in app["apks"]]
        known = {f["path"]: f["sha256"] for f in m.get("files", [])}
        if not local or any(not os.path.isfile(p) or util.sha256_file(p)[0] != known.get(rel) for p, rel in zip(local, app["apks"])):
            app_failed.append({"package": app["package"], "why": "its installer in the set is missing or no longer matches"})
            continue
        progress("restore", 99, f"Installing {app['package']}")
        # No -r and no -d: an app already on the phone is never replaced or downgraded.
        code, said, err = A.run(adb, ["-s", serial] + (["install", local[0]] if len(local) == 1 else ["install-multiple"] + local), 900)
        if code == 0 and "Success" in said + err:
            installed.append(app["package"])
        else:
            app_failed.append({"package": app["package"], "why": (said + err).strip().split("\n")[-1][:200]})
    progress("restore", 100, "Done")
    plan.update({
        "applied": True, "restored": restored, "keptBoth": kept_both, "skipped": skipped, "left": plan["same"],
        "failed": failed[:200], "failedCount": len(failed), "installed": installed, "appsFailed": app_failed,
        "ok": not failed and not app_failed, "deviceHash": bool(has_hash) if target["kind"] == "android" else None,
    })
    return plan


def cmd_restore_plan(args):
    return restore(args, False)


def cmd_restore_run(args):
    return restore(args, True)
