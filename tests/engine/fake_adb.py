#!/usr/bin/env python3
"""A stand-in for adb, for the Linux engine's tests: phones that are folders.

FAKE_ADB_HOME holds `devices.json` and one folder per phone:

    devices.json            [{"serial", "state", "model", "props": {...}, "flags": {...}}]
    <serial>/sdcard/        the phone's shared storage
    <serial>/data/app/      where its APKs lie
    <serial>/installed.json [{"package", "versionName", "versionCode", "installer", "apks": ["/data/app/..."]}]
    <serial>/records/       contacts.txt sms.txt calls.txt, as `content query` prints them; a
                            missing one is a provider the phone refuses

The phone's shell commands the engine uses (find, stat, sha256sum, ls) are run
for real against those folders, with the paths swapped in and out, so the
engine's own command lines are what is exercised. Android's own programs
(getprop, pm, dumpsys, settings, content, df) answer from the files above.

What a real phone does that matters here is kept: /sdcard/Android/data and
/obb are closed, the shell is not root, `install` refuses an app that is
already there. Flags (per phone) make it misbehave on purpose:
    "noHash": true              no sha256sum on the phone
    "corruptOnce": ["/sdcard/x"] the first pull of x arrives damaged
    "corruptAlways": [...]       every pull of x arrives damaged
    "corruptPush": [...]         a push to x lands damaged
    "hideFromFind": [...]        find does not list x, as if it came after the listing
    "unreadable": ["/sdcard/d"]  find may not go into folder d: it says so and fails
"""

import json
import os
import re
import shutil
import subprocess
import sys

HOME = os.environ.get("FAKE_ADB_HOME", "")
CLOSED = ("/sdcard/Android/data", "/sdcard/Android/obb")


def devices():
    with open(os.path.join(HOME, "devices.json"), encoding="utf-8") as f:
        return json.load(f)


def out(text, code=0):
    sys.stdout.write(text)
    sys.stdout.flush()
    sys.exit(code)


class Phone:
    def __init__(self, d):
        self.d = d
        self.root = os.path.join(HOME, d["serial"])
        self.flags = d.get("flags", {})

    def real(self, path):
        for prefix in ("/sdcard", "/data/app"):
            if path == prefix or path.startswith(prefix + "/"):
                return self.root + path
        return None

    def installed(self):
        p = os.path.join(self.root, "installed.json")
        if not os.path.isfile(p):
            return []
        with open(p, encoding="utf-8") as f:
            return json.load(f)

    def save_installed(self, apps):
        with open(os.path.join(self.root, "installed.json"), "w", encoding="utf-8") as f:
            json.dump(apps, f)

    def once(self, key, path):
        """True the first time `path` is asked for under flag `key`."""
        if path not in self.flags.get(key, []):
            return False
        mark = os.path.join(self.root, ".fake-" + key + "-" + re.sub(r"\W", "_", path))
        if os.path.exists(mark):
            return False
        open(mark, "w").close()
        return True

    # --- the phone's shell ---

    def shell(self, cmd):
        if cmd == "getprop":
            out("".join(f"[{k}]: [{v}]\n" for k, v in self.d.get("props", {}).items()))
        if cmd == "id -u":
            out("2000\n")
        if cmd.startswith("command -v sha256sum"):
            out("", 1 if self.flags.get("noHash") else 0)
        if cmd == "df -k /data":
            free = self.flags.get("freeKb", 50_000_000)
            out(f"Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/block/dm-9 118000000 60000000 {free} 55% /data\n")
        if cmd.startswith("pm list packages"):
            apps = self.installed()
            third = [a["package"] for a in apps]
            if "-3" in cmd.split():
                out("".join(f"package:{p}\n" for p in third))
            if "-f" in cmd.split():
                out("".join(f"package:{a['apks'][0]}={a['package']}\n" for a in apps) + "package:/system/app/Settings/Settings.apk=com.android.settings\n")
            out("".join(f"package:{p}\n" for p in third + ["com.android.settings"]))
        m = re.match(r"^pm path (\S+)$", cmd)
        if m:
            app = next((a for a in self.installed() if a["package"] == m.group(1)), None)
            out("".join(f"package:{p}\n" for p in app["apks"]) if app else "", 0 if app else 1)
        m = re.match(r"^dumpsys package (\S+)$", cmd)
        if m:
            app = next((a for a in self.installed() if a["package"] == m.group(1)), None)
            if not app:
                out("Unable to find package\n")
            out(f"Packages:\n  Package [{app['package']}] (abc):\n    versionCode={app.get('versionCode', 1)} minSdk=24 targetSdk=34\n"
                f"    versionName={app.get('versionName', '1.0')}\n    installerPackageName={app.get('installer') or 'null'}\n")
        if cmd == "dumpsys diskstats":
            apps = self.installed()
            names = ",".join(f'"{a["package"]}"' for a in apps)
            sizes = ",".join(str(a.get("cache", 0)) for a in apps)
            out(f"Latency: 1ms\nPackage Names: [{names}]\nCache Sizes: [{sizes}]\n")
        if cmd.startswith("pm trim-caches"):
            apps = self.installed()
            for a in apps:
                a["cache"] = 0
            self.save_installed(apps)
            out("")
        m = re.match(r"^settings list (system|secure|global)$", cmd)
        if m:
            out(f"fake_{m.group(1)}_setting=1\nscreen_brightness=12\n")
        m = re.match(r"^content query --uri (\S+)( --projection _id)?$", cmd)
        if m:
            name = {"content://com.android.contacts/data": "contacts", "content://sms": "sms", "content://call_log/calls": "calls"}.get(m.group(1))
            p = os.path.join(self.root, "records", f"{name}.txt")
            if not name or not os.path.isfile(p):
                out("Error while accessing provider:" + m.group(1) + "\njava.lang.SecurityException: Permission Denial\n", 1)
            with open(p, encoding="utf-8") as f:
                text = f.read()
            if m.group(2):
                text = "".join(f"Row: {i} _id={i}\n" for i, _ in enumerate(re.findall(r"^Row: ", text, re.M)))
            out(text or "No result found.\n")
        # Everything else is a plain shell command over the phone's files.
        if any(re.search(r"(^|[\s'\"])" + re.escape(c) + r"(/|['\"\s]|$)", cmd) for c in CLOSED) and re.match(r"^\s*(ls|find|cat|sha256sum|stat)\b", cmd):
            sys.stderr.write("Permission denied\n")
            out("", 1)
        if self.flags.get("noHash") and "sha256sum" in cmd:
            out("", 127)
        real = re.sub(r"(?<![\w.-])/(sdcard|data/app)(?=[/'\"\s]|$)", lambda m: self.root + "/" + m.group(1), cmd)
        p = subprocess.run(["/bin/sh", "-c", real], capture_output=True)
        text = p.stdout.decode("utf-8", "replace").replace(self.root + "/", "/")
        code = p.returncode
        sys.stderr.write(p.stderr.decode("utf-8", "replace").replace(self.root + "/", "/"))
        closed = [c + "/" for c in CLOSED]
        lines = [line for line in text.splitlines(True) if not any(c in line.replace("//", "/") for c in closed)]
        if cmd.lstrip().startswith("find"):
            hidden = self.flags.get("hideFromFind", [])
            lines = [line for line in lines if not any(line.rstrip("\n").replace("//", "/").endswith(" " + h) for h in hidden)]
            for u in self.flags.get("unreadable", []):
                if any(u + "/" in line.replace("//", "/") for line in lines):
                    lines = [line for line in lines if u + "/" not in line.replace("//", "/")]
                    sys.stderr.write(f"find: '{u}': Permission denied\n")
                    code = 1
        out("".join(lines), code)

    # --- adb's own file calls ---

    def pull(self, src, dst):
        real = self.real(src)
        if not real or not os.path.isfile(real) or any(src.startswith(c + "/") for c in CLOSED):
            sys.stderr.write(f"adb: error: failed to stat remote object '{src}': No such file or directory\n")
            out("", 1)
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        shutil.copy2(real, dst)
        if src in self.flags.get("corruptAlways", []) or self.once("corruptOnce", src):
            with open(dst, "r+b") as f:
                first = f.read(1)
                f.seek(0)
                f.write(bytes([(first[0] ^ 0xFF) if first else 0x41]))
        out(f"{src}: 1 file pulled.\n")

    def push(self, src, dst):
        real = self.real(dst)
        if not real or not dst.startswith("/sdcard/") or any(dst.startswith(c + "/") for c in CLOSED):
            sys.stderr.write(f"adb: error: failed to copy '{src}' to '{dst}': remote couldn't create file: Permission denied\n")
            out("", 1)
        os.makedirs(os.path.dirname(real), exist_ok=True)
        shutil.copy2(src, real)
        if dst in self.flags.get("corruptPush", []):
            with open(real, "ab") as f:
                f.write(b"!")
        out(f"{src}: 1 file pushed.\n")

    def install(self, apks):
        # The engine keeps an app's installers in files/apps/<package>/.
        package = os.path.basename(os.path.dirname(apks[0]))
        apps = self.installed()
        if any(a["package"] == package for a in apps):
            out("adb: failed to install: Failure [INSTALL_FAILED_ALREADY_EXISTS]\n", 1)
        device_paths = []
        for apk in apks:
            target = f"/data/app/{package}/{os.path.basename(apk)}"
            os.makedirs(os.path.dirname(self.root + target), exist_ok=True)
            shutil.copyfile(apk, self.root + target)
            device_paths.append(target)
        apps.append({"package": package, "versionName": "restored", "versionCode": 1, "installer": "", "apks": device_paths})
        self.save_installed(apps)
        out("Success\n")


def main(argv):
    if not HOME:
        sys.stderr.write("fake adb: FAKE_ADB_HOME is not set\n")
        sys.exit(2)
    if argv[:1] == ["devices"]:
        lines = "".join(f"{d['serial']}\t{d.get('state', 'device')} usb:1-1 product:x model:{d.get('model', 'Fake').replace(' ', '_')} device:x\n" for d in devices())
        out("List of devices attached\n" + lines + "\n")
    if len(argv) >= 3 and argv[0] == "-s":
        d = next((d for d in devices() if d["serial"] == argv[1]), None)
        if not d or d.get("state", "device") != "device":
            sys.stderr.write(f"adb: device '{argv[1]}' not found\n")
            sys.exit(1)
        phone, verb, rest = Phone(d), argv[2], argv[3:]
        if verb == "shell":
            phone.shell(" ".join(rest))
        if verb == "pull":
            rest = [r for r in rest if r != "-a"]
            phone.pull(rest[0], rest[1])
        if verb == "push":
            phone.push(rest[0], rest[1])
        if verb == "install":
            phone.install(rest[:1])
        if verb == "install-multiple":
            phone.install(rest)
    sys.stderr.write("fake adb: not a call the engine makes: " + " ".join(argv) + "\n")
    sys.exit(2)


if __name__ == "__main__":
    main(sys.argv[1:])
