"""Setting a fresh Windows PC up, from a Linux host: the app search and the
first-boot script. The same answers as lib/Choco.ps1 and lib/FirstBoot.ps1; the
script's body is the one file both engines read (../firstboot.body.ps1).

The answer file is not made here: its generator (app/unattend) is a .NET
program built for Windows. `unattend` says so.
"""

import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import util
from .events import EngineError, log

MARKER = "# phoenix-firstboot v1"
NS = {"a": "http://www.w3.org/2005/Atom", "m": "http://schemas.microsoft.com/ado/2007/08/dataservices/metadata",
      "d": "http://schemas.microsoft.com/ado/2007/08/dataservices"}


def catalog_search(query):
    path = util.kit("config", "catalog", "apps.json")
    if not os.path.isfile(path):
        return []
    cat = util.read_json(path)
    apps = cat["apps"] if isinstance(cat, dict) and "apps" in cat else cat
    ql = query.lower()
    out = []
    for a in apps:
        if not ql or any(ql in str(a.get(k) or "").lower() for k in ("id", "name", "description", "category")):
            out.append({"id": a.get("id"), "title": a.get("name") or a.get("id"), "version": a.get("version"), "summary": a.get("description"),
                        "downloads": None, "category": a.get("category"), "source": "catalog"})
    return out


def cmd_choco_search(args):
    query = str(args.get("query") or "").strip()
    top = int(args.get("top") or 30)
    if query and not args.get("offline"):
        try:
            term = urllib.parse.quote("'" + query.replace("'", "''") + "'", safe="")
            url = ("https://community.chocolatey.org/api/v2/Search()?$filter=IsLatestVersion&searchTerm=" + term +
                   f"&targetFramework=%27%27&includePrerelease=false&$top={top}")
            req = urllib.request.Request(url, headers={"User-Agent": "Phoenix"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                root = ET.fromstring(resp.read())
            found = []
            for entry in root.iter("{%s}entry" % NS["a"]):
                props = entry.find("m:properties", NS)

                def get(name):
                    node = props.find("d:" + name, NS) if props is not None else None
                    return node.text if node is not None and node.text else None

                summary = get("Summary")
                if not summary:
                    d = get("Description")
                    summary = d[:240] + "..." if d and len(d) > 240 else d
                downloads = get("DownloadCount")
                title = entry.find("a:title", NS)
                found.append({"id": get("Id") or (title.text if title is not None else None), "title": get("Title"), "version": get("Version"),
                              "summary": summary, "downloads": int(downloads) if downloads and downloads.isdigit() else None,
                              "tags": get("Tags"), "projectUrl": get("ProjectUrl"), "source": "online"})
            return found
        except Exception as e:  # any failure to reach or read the feed falls back to the catalog
            log(f"Chocolatey community feed unreachable ({e}); searching the offline catalog.", "warn")
    return catalog_search(query)[:top]


def harden_source():
    path = util.kit("config", "sources", "sos-harden.json")
    if not os.path.isfile(path):
        raise EngineError(f"Hardening source not found: {path}")
    s = util.read_json(path)
    if not re.match(r"^[0-9a-f]{40}$", str(s.get("commit", ""))):
        raise EngineError("sos-harden.json: commit must be a full 40-character commit id.")
    if not re.match(r"^[0-9a-f]{64}$", str(s.get("zipSha256", ""))):
        raise EngineError("sos-harden.json: zipSha256 must be a SHA-256.")
    if not re.match(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$", str(s.get("repo", ""))):
        raise EngineError("sos-harden.json: repo must be owner/name.")
    if not re.match(r"^[A-Za-z0-9._-]+\.ps1$", str(s.get("script", ""))):
        raise EngineError("sos-harden.json: script must be a .ps1 file name.")
    for o in s.get("options") or []:
        if not re.match(r"^[A-Za-z][A-Za-z0-9]*$", str(o.get("name", ""))):
            raise EngineError(f"sos-harden.json: option name '{o.get('name')}' is not a parameter name.")
    return s


def cmd_harden_options(args):
    s = harden_source()
    return {"id": s.get("id"), "name": s.get("name"), "description": s.get("description"), "homepage": s.get("homepage"), "license": s.get("license"),
            "repo": s.get("repo"), "commit": s.get("commit"),
            "options": [{"name": o.get("name"), "group": o.get("group"), "label": o.get("label"), "why": o.get("why"),
                         "default": bool(o.get("default")), "risk": o.get("risk") or "safe"} for o in s.get("options") or []]}


def harden_choices(harden):
    """Every option the source lists, true or false, so the script's own defaults never apply."""
    if not isinstance(harden, dict) or not harden.get("enabled"):
        return None
    s = harden_source()
    picked = harden.get("options")
    out = {}
    for o in s.get("options") or []:
        name = str(o["name"])
        val = bool(o.get("default"))
        if isinstance(picked, dict):
            for k, v in picked.items():
                if k.lower() == name.lower():
                    val = bool(v)
        out[name] = val
    if not any(out.values()):
        return None
    return {"source": s, "choices": out}


def ps_literal(text):
    return "'" + text.replace("'", "''") + "'"


def first_boot_script(apps, harden, wait_minutes=10, report_url=""):
    if report_url and not re.match(r"^https?://[A-Za-z0-9.\-:\[\]]+(/[A-Za-z0-9._~/\-?=&%]*)?$", report_url):
        raise EngineError(f"reportUrl '{report_url}' is not a plain http or https address.")
    for a in apps:
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$", a):
            raise EngineError(f"'{a}' is not a Chocolatey package id.")
    app_list = "@(" + ", ".join(ps_literal(a) for a in apps) + ")" if apps else "@()"
    h = harden_choices(harden)
    harden_block = "$harden = $null"
    if h:
        pairs = "\r\n".join(f"    {k} = ${str(v).lower()}" for k, v in h["choices"].items())
        s = h["source"]
        harden_block = "\n".join([
            "$harden = @{",
            f"  Repo = {ps_literal(str(s['repo']))}",
            f"  Commit = {ps_literal(str(s['commit']))}",
            f"  ZipSha256 = {ps_literal(str(s['zipSha256']))}",
            f"  Script = {ps_literal(str(s['script']))}",
            "  Options = [ordered]@{",
            pairs,
            "  }",
            "}",
        ])
    head = "\n".join([
        MARKER,
        f"# Made by Phoenix on {time.strftime('%Y-%m-%d %H:%M', time.gmtime())} UTC.",
        f"# Installs Chocolatey, then each app below at its latest version{', then runs the pinned hardening script' if h else ''}.",
        "# Run it elevated. It can be run again: apps already installed are left alone.",
        r"# What it did: C:\ProgramData\Phoenix\firstboot.json  Log: C:\ProgramData\Phoenix\logs\firstboot-setup.log",
        f"$apps = {app_list}",
        f"$waitMinutes = {int(wait_minutes)}",
        f"$reportUrl = {ps_literal(report_url) if report_url else '$null'}",
        harden_block,
    ])
    with open(util.kit("scripts", "engine", "firstboot.body.ps1"), "r", encoding="utf-8-sig", newline="") as f:
        body = f.read().rstrip()
    return re.sub(r"(?<!\r)\n", "\r\n", head.rstrip() + "\r\n" + body)


def first_boot_plan(config):
    fb = config.get("firstBoot") if isinstance(config.get("firstBoot"), dict) else {}
    apps = []
    if fb.get("choco") is not False:
        for a in fb.get("apps") or config.get("apps") or []:
            if a and str(a) not in apps:
                apps.append(str(a))
    return apps, fb.get("harden"), int(fb.get("waitMinutes") or 10), str(fb.get("reportUrl") or "")


def cmd_setup_script(args):
    if "apps" in args:
        apps = []
        for a in args.get("apps") or []:
            if a and str(a) not in apps:
                apps.append(str(a))
        harden, wait, report = args.get("harden"), int(args.get("waitMinutes") or 10), str(args.get("reportUrl") or "")
    else:
        apps, harden, wait, report = first_boot_plan(util.read_json(util.config_path(args.get("configPath"))))
    script = first_boot_script(apps, harden, wait, report)
    data = script.encode("utf-8")
    out = None
    if args.get("outPath"):
        out = os.path.abspath(str(args["outPath"]))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "wb") as f:
            f.write(data)
    h = harden_choices(harden)
    return {"script": script, "sha256": util.sha256_bytes(data), "bytes": len(data), "outPath": out, "apps": apps,
            "harden": [k for k, v in h["choices"].items() if v] if h else []}
