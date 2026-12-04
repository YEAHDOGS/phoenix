"""The free-space cleaner on a Linux host: Android phones over adb.

The same rule files (config/clean/*.json) and the same answers as
lib/Clean.ps1. The Windows rules clean the PC the engine runs on, so on a
Linux host only the Android ones apply. See docs/CLEANER.md.
"""

import os
import re

from . import adb as A
from . import util
from .events import EngineError, log, progress

WHOLE = ("/sdcard", "/sdcard/DCIM", "/sdcard/Pictures", "/sdcard/Movies", "/sdcard/Music", "/sdcard/Download",
         "/sdcard/Documents", "/sdcard/Android", "/sdcard/Android/data", "/sdcard/Android/media", "/sdcard/Android/obb")


def rules_root():
    return os.environ.get("PHOENIX_CLEAN_RULES") or util.kit("config", "clean")


def rules(platform):
    root = rules_root()
    out, seen = [], {}
    if not os.path.isdir(root):
        return out
    for name in sorted(n for n in os.listdir(root) if n.endswith(".json")):
        rule_set = util.read_json(os.path.join(root, name))
        if str(rule_set.get("platform", "")) != platform:
            continue
        for r in rule_set.get("rules") or []:
            if not r or not r.get("id"):
                continue
            rid = str(r["id"])
            if not re.match(r"^[a-z0-9][a-z0-9._-]{0,63}$", rid):
                raise EngineError(f"Clean rule id '{rid}' in {name} must be lowercase letters, digits, dots and dashes.")
            if rid in seen:
                raise EngineError(f"Clean rule id '{rid}' is in both {seen[rid]} and {name}.")
            seen[rid] = name
            r["_set"] = str(rule_set.get("id", ""))
            out.append(r)
    return out


def shown(rule):
    return {
        "id": str(rule["id"]), "group": str(rule.get("group", "")), "name": str(rule.get("name", "")), "why": str(rule.get("why", "")),
        "risk": str(rule.get("risk") or "safe"), "default": bool(rule.get("default")), "admin": bool(rule.get("admin")), "set": str(rule.get("_set", "")),
    }


def path_problem(path, match):
    """Why a rule's folder on the phone is left alone, or None. Shared storage only,
    plain characters and * only, so it can go to the phone's shell unquoted."""
    if not re.match(r"^/sdcard(/[A-Za-z0-9._*-]+)+$", path):
        return "only folders under /sdcard, named with letters, digits, dots, dashes and *"
    if ".." in path:
        return "'..' is not allowed"
    patterns = util.want_list(match)
    if not patterns:
        depth = len([p for p in path.split("/") if p])
        if path in WHOLE or depth < 3:
            return "a folder that holds your own files needs a file-name pattern"
        if re.match(r"^/sdcard/(DCIM|Pictures|Movies|Music|Download|Documents)/[^.]", path):
            return "a folder that holds your own files needs a file-name pattern"
    for m in patterns:
        if not re.match(r"^[A-Za-z0-9._*-]+$", str(m)):
            return f"the pattern '{m}' may only use letters, digits, dots, dashes and *"
        if str(m) == "*" and path in WHOLE:
            return "the pattern * would take everything in a folder that is yours"
    return None


def find_command(target, tail):
    path = str(target["path"]).rstrip("/")
    names = util.want_list(target.get("match"))
    depth = "-maxdepth 1 " if target.get("recurse") is False else ""
    name_expr = ""
    if names:
        name_expr = "\\( " + " -o ".join(f"-name '{n}'" for n in names) + " \\) "
    age = f"-mmin +{int(float(target['olderThanHours']) * 60)} " if target.get("olderThanHours") else ""
    # Android's own markers inside media folders are never leftovers.
    return f"find {path}/ {depth}-type f ! -name .nomedia ! -name .database_uuid {name_expr}{age}{tail} 2>/dev/null"


def app_caches(adb, serial):
    """App cache sizes from the system's own bookkeeping (dumpsys diskstats)."""
    _, out, _ = A.shell(adb, serial, "dumpsys diskstats", 60)
    names, sizes = [], []
    for line in out.split("\n"):
        m = re.match(r"^Package Names:\s*\[(.*)\]", line)
        if m:
            names = [n.strip().strip('"') for n in m.group(1).split(",")]
        m = re.match(r"^Cache Sizes:\s*\[(.*)\]", line)
        if m:
            sizes = [s.strip() for s in m.group(1).split(",")]
    return [{"path": n, "bytes": int(s)} for n, s in zip(names, sizes) if s.isdigit() and int(s) > 0]


def files_of(adb, serial, rule, problems):
    files = []
    for t in rule.get("targets") or []:
        if not t or not t.get("path"):
            continue
        why = path_problem(str(t["path"]), t.get("match"))
        if why:
            problems.append(f"{t['path']} is left alone: {why}.")
            continue
        _, out, _ = A.shell(adb, serial, find_command(t, "-exec stat -c '%s %n' {} +"), 180)
        for line in out.split("\n"):
            m = re.match(r"^(\d+) (/.+)$", line)
            if m:
                files.append({"path": m.group(2), "bytes": int(m.group(1))})
    return files


def scan_item(adb, serial, rule, top):
    problems = []
    special = rule.get("special") == "android-app-caches"
    files = app_caches(adb, serial) if special else files_of(adb, serial, rule, problems)
    item = shown(rule)
    item.update({
        "bytes": sum(f["bytes"] for f in files), "files": len(files),
        "biggest": sorted(files, key=lambda f: -f["bytes"])[:top],
        "folders": [str(t["path"]) for t in rule.get("targets") or [] if t],
        "running": [], "blocked": None,
        # Android only fills in per-app sizes now and then (idle, on the charger).
        "sizeUnknown": bool(special and not files),
        "notes": problems,
    })
    return item


def remove_rule(adb, serial, rule):
    problems = []
    if rule.get("special") == "android-app-caches":
        before = A.free_bytes(adb, serial)
        # Asks Android to free "this much", more than any phone has, so it drops every app's cache.
        code, out, err = A.shell(adb, serial, "pm trim-caches 999999999999", 300)
        said = (out + err).strip()
        error = said if code != 0 or re.search(r"(?i)exception|error|denied", said) else None
        after = A.free_bytes(adb, serial)
        freed = max(0, after - before) if before is not None and after is not None else 0
        return {"id": str(rule["id"]), "freedBytes": freed, "files": 0, "failed": 0, "error": error}
    before = files_of(adb, serial, rule, problems)
    for t in rule.get("targets") or []:
        if not t or not t.get("path") or path_problem(str(t["path"]), t.get("match")):
            continue
        A.shell(adb, serial, find_command(t, "-delete"), 300)
    after = files_of(adb, serial, rule, problems)
    b, a = sum(f["bytes"] for f in before), sum(f["bytes"] for f in after)
    return {"id": str(rule["id"]), "freedBytes": max(0, b - a), "files": max(0, len(before) - len(after)), "failed": len(after), "error": None}


def platform_of(args):
    p = str(args.get("platform") or "android").lower()
    if p == "windows":
        raise EngineError("Cleaning a Windows PC runs on that PC: this engine is on a Linux host, which cleans Android phones over USB.")
    if p != "android":
        raise EngineError(f"clean: platform must be windows or android, not '{p}'.")
    return p


def cmd_rules(args):
    # The Windows rules can still be listed here: reading them needs no Windows.
    p = str(args.get("platform") or "android").lower()
    if p not in ("windows", "android"):
        raise EngineError(f"clean: platform must be windows or android, not '{p}'.")
    return {"platform": p, "rules": [shown(r) for r in rules(p)]}


def cmd_devices(args):
    adb = A.find(args)
    return {"adb": adb, "devices": A.devices(adb)}


def cmd_scan(args):
    platform = platform_of(args)
    top = int(args.get("top") or 25)
    want = util.want_list(args.get("ids"))
    chosen = [r for r in rules(platform) if not want or r["id"] in want]
    adb = A.find(args)
    serial = A.resolve_serial(adb, str(args.get("serial") or ""))
    free = A.free_bytes(adb, serial)
    items = []
    for n, r in enumerate(chosen, 1):
        progress("clean-scan", 100 * n / max(1, len(chosen)), str(r.get("name", "")))
        items.append(scan_item(adb, serial, r, top))
    return {"platform": platform, "serial": serial, "isAdmin": False, "freeBytes": free,
            "totalBytes": sum(i["bytes"] for i in items), "items": items}


def cmd_run(args):
    platform = platform_of(args)
    want = util.want_list(args.get("ids"))
    if not want:
        raise EngineError("clean-run: say which rules, with ids. Nothing is cleaned by default.")
    every = rules(platform)
    unknown = [i for i in want if not any(r["id"] == i for r in every)]
    if unknown:
        raise EngineError(f"clean-run: no such rule: {', '.join(unknown)}.")
    chosen = [r for r in every if r["id"] in want]
    adb = A.find(args)
    serial = A.resolve_serial(adb, str(args.get("serial") or ""))
    before = A.free_bytes(adb, serial)
    done, freed, files, failed = [], 0, 0, 0
    for n, r in enumerate(chosen, 1):
        progress("clean-run", 100 * (n - 1) / max(1, len(chosen)), str(r.get("name", "")))
        res = remove_rule(adb, serial, r)
        freed += res["freedBytes"]
        files += res["files"]
        failed += res["failed"]
        log(f"Cleaned {r.get('name')}: {round(res['freedBytes'] / 1048576, 1)} MB in {res['files']} files, {res['failed']} left.")
        done.append(res)
    return {"platform": platform, "serial": serial, "isAdmin": False, "freedBytes": freed, "files": files, "failed": failed,
            "freeBefore": before, "freeAfter": A.free_bytes(adb, serial), "rules": done}
