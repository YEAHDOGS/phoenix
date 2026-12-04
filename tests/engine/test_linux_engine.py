#!/usr/bin/env python3
"""Tests for the Linux engine (scripts/engine/phoenix.py).

    python3 tests/engine/test_linux_engine.py        (on Linux; Python 3 only)

Every test runs the engine as Castle does: a command, a JSON arguments file,
NDJSON back. Phones are folders behind tests/engine/fake_adb.py. Nothing
outside a temporary folder is read or written, and no real phone is touched:
the engine is given the stand-in adb by path.
"""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(os.path.dirname(HERE))
ENGINE = os.path.join(KIT, "scripts", "engine", "phoenix.py")
FAKE = os.path.join(HERE, "fake_adb.py")
sys.path.insert(0, os.path.join(KIT, "scripts", "engine"))

PROPS = {"ro.product.model": "Fake G", "ro.product.manufacturer": "phoenix", "ro.product.device": "fakeg",
         "ro.build.version.release": "16", "ro.build.version.sdk": "36"}


def read(path):
    with open(path, "rb") as f:
        return f.read()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Bench(unittest.TestCase):
    """A scratch folder with two fake phones: `one` has things on it, `two` is new."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="phoenix-engine-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "phones")
        self.adb = os.path.join(self.tmp, "adb")
        shutil.copyfile(FAKE, self.adb)
        os.chmod(self.adb, os.stat(self.adb).st_mode | stat.S_IXUSR)
        self.devices = [
            {"serial": "ONE123", "state": "device", "model": "Fake G", "props": PROPS, "flags": {}},
            {"serial": "TWO456", "state": "device", "model": "Fake G", "props": PROPS, "flags": {}},
        ]
        self.files = {
            "DCIM/Camera/IMG_0001.jpg": b"\xff\xd8photo one" * 300,
            "DCIM/Camera/IMG 0002 (beach).jpg": b"\xff\xd8photo two",
            "DCIM/Camera/it's mom.jpg": b"\xff\xd8quote in the name",
            "DCIM/.thumbnails/1.jpg": b"thumb",
            "DCIM/Camera/.trashed-170-IMG_0003.jpg": b"deleted already",
            "Download/statement.pdf": b"%PDF-1.7 a bank statement",
            "Download/game.apk": b"PK an installer",
            "Documents/notes/todo.txt": b"buy milk\n",
            "Android/media/com.chat/voice/a.opus": b"OggS voice note",
            "Android/data/com.chat/cache/x.bin": b"closed to usb",
            "top-level.txt": b"a file right on /sdcard\n",
        }
        for rel, data in self.files.items():
            self.put("ONE123", "sdcard/" + rel, data)
        self.put("ONE123", "data/app/com.game/base.apk", b"PK base apk of the game")
        self.put("ONE123", "data/app/com.game/split_config.arm64_v8a.apk", b"PK split apk of the game")
        self.put("ONE123", "data/app/org.notes/base.apk", b"PK notes app")
        self.put("ONE123", "installed.json", json.dumps([
            {"package": "com.game", "versionName": "2.4.1", "versionCode": 241, "installer": "com.android.vending", "cache": 5000000,
             "apks": ["/data/app/com.game/base.apk", "/data/app/com.game/split_config.arm64_v8a.apk"]},
            {"package": "org.notes", "versionName": "1.0", "versionCode": 1, "installer": "", "cache": 0, "apks": ["/data/app/org.notes/base.apk"]},
        ]).encode())
        self.put("ONE123", "records/contacts.txt", b"Row: 0 display_name=Mom, data1=555-0100\nRow: 1 display_name=Dad, data1=555-0101\n")
        self.put("ONE123", "records/sms.txt", b"Row: 0 address=555-0100, body=call me, not found, date=1\n")
        # No call list on purpose: the phone refuses that provider.
        os.makedirs(os.path.join(self.home, "TWO456", "sdcard"))
        self.put("TWO456", "installed.json", json.dumps([{"package": "org.notes", "versionName": "0.9", "versionCode": 1, "installer": "", "apks": ["/data/app/org.notes/base.apk"]}]).encode())
        self.save_devices()

    def put(self, serial, rel, data):
        path = os.path.join(self.home, serial, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def phone(self, serial, rel):
        return os.path.join(self.home, serial, *rel.split("/"))

    def save_devices(self):
        os.makedirs(self.home, exist_ok=True)
        with open(os.path.join(self.home, "devices.json"), "w") as f:
            json.dump(self.devices, f)

    def flag(self, serial, **flags):
        for d in self.devices:
            if d["serial"] == serial:
                d["flags"].update(flags)
        self.save_devices()

    def engine(self, command, args=None, env=None):
        """Runs one command; returns (ok, data, every event)."""
        args = dict(args or {})
        args.setdefault("adbPath", self.adb)
        args_path = os.path.join(self.tmp, "args.json")
        with open(args_path, "w") as f:
            json.dump(args, f)
        e = dict(os.environ, FAKE_ADB_HOME=self.home)
        e.update(env or {})
        p = subprocess.run([sys.executable, ENGINE, command, "--args-path", args_path], capture_output=True, env=e)
        events = [json.loads(line) for line in p.stdout.decode().splitlines() if line.strip()]
        results = [ev for ev in events if ev["t"] == "result"]
        self.assertEqual(len(results), 1, f"exactly one result event: {p.stdout!r} {p.stderr!r}")
        self.assertEqual(p.returncode, 0 if results[0]["ok"] else 1)
        return results[0]["ok"], results[0]["data"], events

    def ok(self, command, args=None, env=None):
        good, data, _ = self.engine(command, args, env)
        self.assertTrue(good, data)
        return data

    def refused(self, command, args=None, env=None):
        good, data, _ = self.engine(command, args, env)
        self.assertFalse(good, data)
        return data["error"]

    def backup(self, name="set1", serial="ONE123", **more):
        dest = os.path.join(self.tmp, "sets", name)
        return dest, self.ok("backup-run", dict({"serial": serial, "dest": dest}, **more))

    def manifest(self, dest):
        with open(os.path.join(dest, "manifest.json"), encoding="utf-8") as f:
            return json.load(f)

    def tree(self, root):
        found = {}
        for folder, _dirs, names in os.walk(root):
            for n in names:
                p = os.path.join(folder, n)
                with open(p, "rb") as f:
                    found[os.path.relpath(p, root).replace(os.sep, "/")] = f.read()
        return found


class Engine(Bench):
    def test_version_and_what_stays_on_windows(self):
        v = self.ok("version")
        self.assertEqual(v["engine"], "python")
        self.assertIn("backup-run", v["commands"])
        self.assertIn("apply", v["windowsOnly"])
        self.assertIn("Windows only", self.refused("apply"))
        self.assertIn("Unknown command", self.refused("format-everything"))


class Cleaner(Bench):
    def test_scan_deletes_nothing_and_run_deletes_only_what_was_picked(self):
        before = self.tree(self.phone("ONE123", "sdcard"))
        scan = self.ok("clean-scan", {"platform": "android", "serial": "ONE123"})
        self.assertEqual(self.tree(self.phone("ONE123", "sdcard")), before, "a scan deletes nothing")
        items = {i["id"]: i for i in scan["items"]}
        self.assertEqual(items["android.thumbnails"]["files"], 1)
        self.assertEqual(items["android.trashed"]["files"], 1)
        self.assertEqual(items["android.apk-downloads"]["files"], 1)
        self.assertEqual(items["android.app-caches"]["bytes"], 5000000)
        self.assertIn("ids", self.refused("clean-run", {"platform": "android", "serial": "ONE123"}))
        done = self.ok("clean-run", {"platform": "android", "serial": "ONE123", "ids": ["android.thumbnails"]})
        self.assertEqual(done["files"], 1)
        after = self.tree(self.phone("ONE123", "sdcard"))
        self.assertNotIn("DCIM/.thumbnails/1.jpg", after)
        gone = set(before) - set(after)
        self.assertEqual(gone, {"DCIM/.thumbnails/1.jpg"}, "nothing else went")

    def test_a_rule_naming_a_folder_of_your_own_files_is_left_alone(self):
        rules = os.path.join(self.tmp, "rules")
        os.makedirs(rules)
        with open(os.path.join(rules, "bad.json"), "w") as f:
            json.dump({"id": "bad", "platform": "android", "rules": [
                {"id": "bad.photos", "name": "All photos", "targets": [{"path": "/sdcard/DCIM"}]},
                {"id": "bad.escape", "name": "Elsewhere", "targets": [{"path": "/data/app"}]},
                {"id": "bad.shell", "name": "Shell", "targets": [{"path": "/sdcard/x; rm -rf /sdcard"}]},
            ]}, f)
        before = self.tree(self.phone("ONE123", ""))
        env = {"PHOENIX_CLEAN_RULES": rules}
        scan = self.ok("clean-scan", {"platform": "android", "serial": "ONE123"}, env)
        self.assertTrue(all(i["files"] == 0 and i["notes"] for i in scan["items"]))
        self.ok("clean-run", {"platform": "android", "serial": "ONE123", "ids": ["bad.photos", "bad.escape", "bad.shell"]}, env)
        self.assertEqual(self.tree(self.phone("ONE123", "")), before)

    def test_windows_cleaning_is_refused_on_linux_but_its_rules_can_be_read(self):
        self.assertIn("Linux host", self.refused("clean-scan", {"platform": "windows"}))
        self.assertTrue(self.ok("clean-rules", {"platform": "windows"})["rules"])

    def test_which_phone(self):
        self.assertIn("More than one", self.refused("clean-scan", {"platform": "android"}))
        self.devices[1]["state"] = "unauthorized"
        self.save_devices()
        self.assertIn("is unauthorized", self.refused("clean-scan", {"platform": "android", "serial": "TWO456"}))
        self.assertIn("No Android device 'NOPE'", self.refused("clean-scan", {"platform": "android", "serial": "NOPE"}))


class Backup(Bench):
    def test_what_the_phone_allows(self):
        c = self.ok("backup-capabilities", {"serial": "ONE123"})
        self.assertFalse(c["root"])
        self.assertEqual(c["storage"]["closed"], ["/sdcard/Android/data", "/sdcard/Android/obb"])
        self.assertTrue(c["records"]["contacts"]["read"])
        self.assertEqual(c["records"]["contacts"]["rows"], 2)
        self.assertFalse(c["records"]["calls"]["read"])
        self.assertFalse(c["apps"]["privateData"])
        self.assertFalse(c["restore"]["records"])
        self.assertTrue(c["deviceHash"])

    def test_plan_copies_nothing(self):
        plan = self.ok("backup-plan", {"serial": "ONE123"})
        self.assertEqual(plan["parts"]["storage"]["files"], 8)
        self.assertEqual(plan["parts"]["apps"]["packages"], ["com.game", "org.notes"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "sets")))

    def test_a_whole_backup_holds_what_the_phone_holds(self):
        dest, done = self.backup()
        self.assertTrue(done["complete"], done)
        self.assertTrue(done["deviceHash"])
        m = self.manifest(dest)
        self.assertEqual(m["schema"], "phoenix-device-backup/v1")
        self.assertEqual(m["device"]["serial"], "ONE123")
        self.assertEqual(done["manifestSha256"], sha(read(os.path.join(dest, "manifest.json"))))
        kept = self.tree(os.path.join(dest, "files"))
        for rel, data in self.files.items():
            closed = rel.startswith("Android/data/") or ".thumbnails/" in rel or "/.trashed-" in rel
            if closed:
                self.assertNotIn("storage/" + rel, kept, rel)
            else:
                self.assertEqual(kept["storage/" + rel], data, rel)
        self.assertEqual(kept["apps/com.game/split_config.arm64_v8a.apk"], b"PK split apk of the game")
        self.assertEqual(kept["apps/org.notes/base.apk"], b"PK notes app")
        self.assertIn(b"Mom", kept["records/contacts.txt"])
        self.assertIn(b"ro.product.model", kept["device/getprop.txt"])
        # Every file is in the manifest with the hash of what is on disk, and nothing else is there.
        self.assertEqual({f["path"] for f in m["files"]}, {"files/" + k for k in kept})
        for f in m["files"]:
            self.assertEqual(f["sha256"], sha(kept[f["path"][6:]]), f["path"])
        storage = [f for f in m["files"] if f["part"] == "storage"]
        self.assertTrue(all(f["verified"] == "device" for f in storage))
        self.assertEqual(m["parts"]["records"]["contacts"], {"ok": True, "rows": 2})
        self.assertFalse(m["parts"]["records"]["calls"]["ok"], "a provider the phone refuses is said, not hidden")
        self.assertEqual(m["parts"]["records"]["sms"]["rows"], 1, "a message that says 'not found' is still a message")
        why = {s["source"]: s["why"] for s in m["skipped"]}
        self.assertIn("/sdcard/Android/data", why)
        self.assertIn("/sdcard/DCIM/.thumbnails/1.jpg", why)
        self.assertEqual([a["package"] for a in m["apps"]], ["com.game", "org.notes"])
        self.assertEqual(m["apps"][0]["versionName"], "2.4.1")
        # The phone was only read.
        self.assertEqual(self.tree(self.phone("ONE123", "sdcard")), {k: v for k, v in self.files.items()})

    def test_only_the_folders_asked_for(self):
        dest, done = self.backup(parts=["storage"], folders=["Documents"])
        self.assertEqual(list(self.tree(os.path.join(dest, "files"))), ["storage/Documents/notes/todo.txt"])
        self.assertIn("closed to USB", self.refused("backup-run", {"serial": "ONE123", "dest": os.path.join(self.tmp, "x"), "folders": ["Android/data"]}))
        self.assertIn("not a folder", self.refused("backup-run", {"serial": "ONE123", "dest": os.path.join(self.tmp, "y"), "folders": ["../data"]}))

    def test_a_folder_that_is_not_there_is_refused(self):
        self.assertIn("no folder /sdcard/Documnets", self.refused("backup-run", {"serial": "ONE123", "dest": os.path.join(self.tmp, "z"), "folders": ["Documnets"]}))
        self.assertIn("no folder", self.refused("backup-plan", {"serial": "ONE123", "folders": ["Documnets"]}))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "z", "manifest.json")))

    def test_a_folder_the_phone_will_not_list_leaves_the_set_incomplete(self):
        self.flag("ONE123", unreadable=["/sdcard/Documents/notes"])
        plan = self.ok("backup-plan", {"serial": "ONE123"})
        self.assertEqual([u["source"] for u in plan["unread"]], ["/sdcard/Documents"])
        dest, done = self.backup()
        self.assertFalse(done["complete"], "a folder that could not be listed is not a complete set")
        self.assertEqual([f["source"] for f in done["failed"]], ["/sdcard/Documents"])
        self.assertIn("Permission denied", done["failed"][0]["why"])
        self.assertFalse(self.manifest(dest)["complete"])
        self.assertIn("files/storage/DCIM/Camera/IMG_0001.jpg", self.tree(dest), "the rest is still taken")
        # Asked for by name, the same.
        dest, done = self.backup("named", parts=["storage"], folders=["Documents"])
        self.assertFalse(done["complete"])

    def test_only_android_package_names_are_taken(self):
        apps = json.loads(read(self.phone("ONE123", "installed.json")))
        for odd in ("..", "nodots", "com..x", "1com.x"):
            apps.append({"package": odd, "versionName": "1", "versionCode": 1, "installer": "", "apks": ["/data/app/org.notes/base.apk"]})
        self.put("ONE123", "installed.json", json.dumps(apps).encode())
        plan = self.ok("backup-plan", {"serial": "ONE123", "parts": ["apps"]})
        self.assertEqual(plan["parts"]["apps"]["packages"], ["com.game", "org.notes"])

    def test_a_file_damaged_on_the_way_is_fetched_again(self):
        self.flag("ONE123", corruptOnce=["/sdcard/Download/statement.pdf"])
        dest, done = self.backup()
        self.assertTrue(done["complete"])
        self.assertEqual(self.tree(dest)["files/storage/Download/statement.pdf"], self.files["Download/statement.pdf"])

    def test_a_file_that_never_arrives_whole_is_left_out_and_named(self):
        self.flag("ONE123", corruptAlways=["/sdcard/Download/statement.pdf"])
        dest, done = self.backup()
        self.assertFalse(done["complete"])
        self.assertEqual([f["source"] for f in done["failed"]], ["/sdcard/Download/statement.pdf"])
        self.assertNotIn("files/storage/Download/statement.pdf", self.tree(dest), "a damaged copy is not kept")
        m = self.manifest(dest)
        self.assertFalse(m["complete"])
        self.assertNotIn("/sdcard/Download/statement.pdf", [f["source"] for f in m["files"]])
        v = self.ok("backup-verify", {"set": dest})
        self.assertFalse(v["ok"], "a set with a file left out is not a good set")
        self.assertFalse(v["complete"])
        self.assertEqual((v["intact"], v["missingCount"], v["changedCount"], v["extraCount"]), (v["files"], 0, 0, 0), "what was kept is intact")

    def test_without_sha256sum_on_the_phone_the_set_says_so(self):
        self.flag("ONE123", noHash=True)
        dest, done = self.backup()
        self.assertTrue(done["complete"])
        self.assertFalse(done["deviceHash"])
        self.assertTrue(all(f["verified"] == "local" for f in self.manifest(dest)["files"]))

    def test_a_set_is_never_written_over(self):
        dest, _ = self.backup()
        self.assertIn("never written over", self.refused("backup-run", {"serial": "ONE123", "dest": dest}))

    def test_the_next_backup_keeps_what_did_not_change(self):
        first, _ = self.backup("first")
        self.put("ONE123", "sdcard/Documents/notes/todo.txt", b"buy milk\nand eggs\n")
        self.put("ONE123", "sdcard/DCIM/Camera/IMG_0009.jpg", b"\xff\xd8a new photo")
        second, done = self.backup("second", previous=first)
        self.assertTrue(done["complete"])
        m = self.manifest(second)
        reused = {f["source"] for f in m["files"] if f.get("reused")}
        self.assertIn("/sdcard/DCIM/Camera/IMG_0001.jpg", reused)
        self.assertNotIn("/sdcard/Documents/notes/todo.txt", reused)
        self.assertNotIn("/sdcard/DCIM/Camera/IMG_0009.jpg", reused)
        self.assertEqual(self.tree(second)["files/storage/Documents/notes/todo.txt"], b"buy milk\nand eggs\n")
        a = os.stat(os.path.join(first, "files", "storage", "DCIM", "Camera", "IMG_0001.jpg"))
        b = os.stat(os.path.join(second, "files", "storage", "DCIM", "Camera", "IMG_0001.jpg"))
        self.assertEqual(a.st_ino, b.st_ino, "the same file on disk, not a second copy")
        self.assertTrue(self.ok("backup-verify", {"set": second})["ok"])
        self.assertTrue(self.ok("backup-verify", {"set": first})["ok"])

    def test_a_kept_copy_that_went_bad_is_fetched_fresh(self):
        first, _ = self.backup("first")
        with open(os.path.join(first, "files", "storage", "Download", "statement.pdf"), "wb") as f:
            f.write(b"rotted")
        second, done = self.backup("second", previous=first)
        self.assertTrue(done["complete"])
        self.assertEqual(self.tree(second)["files/storage/Download/statement.pdf"], self.files["Download/statement.pdf"])

    def test_streaming_announces_every_file_then_the_manifest(self):
        dest = os.path.join(self.tmp, "stage")
        good, done, events = self.engine("backup-run", {"serial": "ONE123", "dest": dest, "stream": True})
        self.assertTrue(good, done)
        announced = [e for e in events if e["t"] == "file"]
        m = self.manifest(dest)
        self.assertEqual([e["path"] for e in announced[:-1]], [f["path"] for f in m["files"]])
        self.assertEqual(announced[-1]["path"], "manifest.json")
        self.assertEqual(announced[-1]["sha256"], done["manifestSha256"])
        for e in announced[:-1]:
            with open(os.path.join(dest, *e["path"].split("/")), "rb") as f:
                self.assertEqual(sha(f.read()), e["sha256"])


class Verify(Bench):
    def test_a_changed_a_missing_and_an_added_file_are_each_found(self):
        dest, done = self.backup()
        v = self.ok("backup-verify", {"set": dest, "manifestSha256": done["manifestSha256"]})
        self.assertTrue(v["ok"])
        self.assertEqual(v["intact"], v["files"])
        with open(os.path.join(dest, "files", "storage", "top-level.txt"), "ab") as f:
            f.write(b"x")
        os.remove(os.path.join(dest, "files", "storage", "Download", "game.apk"))
        with open(os.path.join(dest, "files", "storage", "planted.exe"), "wb") as f:
            f.write(b"MZ")
        v = self.ok("backup-verify", {"set": dest})
        self.assertFalse(v["ok"])
        self.assertEqual(v["changed"], ["files/storage/top-level.txt"])
        self.assertEqual(v["missing"], ["files/storage/Download/game.apk"])
        self.assertEqual(v["extra"], ["files/storage/planted.exe"])

    def test_an_added_file_alone_makes_a_set_not_good(self):
        dest, _ = self.backup()
        with open(os.path.join(dest, "files", "storage", "planted.exe"), "wb") as f:
            f.write(b"MZ")
        v = self.ok("backup-verify", {"set": dest})
        self.assertFalse(v["ok"])
        self.assertEqual((v["intact"], v["extra"]), (v["files"], ["files/storage/planted.exe"]))

    def test_a_manifest_changed_after_the_backup_is_found(self):
        dest, done = self.backup()
        m = self.manifest(dest)
        m["files"] = m["files"][:-1]
        with open(os.path.join(dest, "manifest.json"), "w") as f:
            json.dump(m, f)
        v = self.ok("backup-verify", {"set": dest, "manifestSha256": done["manifestSha256"]})
        self.assertFalse(v["ok"])
        self.assertFalse(v["manifestMatches"])

    def test_a_manifest_may_not_name_files_outside_the_set(self):
        dest, _ = self.backup()
        secret = os.path.join(self.tmp, "secret.txt")
        with open(secret, "wb") as f:
            f.write(b"not yours")
        storage = next(i for i, f in enumerate(self.manifest(dest)["files"]) if f["part"] == "storage")
        for bad in ("../secret.txt", "files/../../secret.txt", "/etc/passwd", "files\\..\\x",
                    "files/abcdefgh../DCIM/Camera/IMG_1.jpg", "files/apps/com.game/base.apk", "files/storage/a/./b.jpg"):
            m = self.manifest(dest)
            m["files"][storage]["path"] = bad
            with open(os.path.join(dest, "manifest.json"), "w") as f:
                json.dump(m, f)
            self.assertIn("may not", self.refused("backup-verify", {"set": dest}), bad)
            self.assertIn("may not", self.refused("restore-plan", {"set": dest, "target": {"kind": "folder", "path": os.path.join(self.tmp, "out")}}), bad)


    def test_a_manifest_may_not_name_odd_apps_or_installers(self):
        dest, _ = self.backup()
        for change in ({"package": ".."}, {"package": "nodots"}, {"apks": ["files/storage/Download/game.apk"]},
                       {"apks": ["files/apps/com.game/missing.apk"]}):
            m = self.manifest(dest)
            m["apps"][0].update(change)
            with open(os.path.join(dest, "manifest.json"), "w") as f:
                json.dump(m, f)
            self.assertIn("may not", self.refused("backup-verify", {"set": dest}), change)


class RestoreToFolder(Bench):
    def setUp(self):
        super().setUp()
        self.set, _ = self.backup()
        self.out = os.path.join(self.tmp, "restored")
        self.target = {"kind": "folder", "path": self.out}

    def test_plan_writes_nothing_and_a_restore_needs_the_word(self):
        plan = self.ok("restore-plan", {"set": self.set, "target": self.target})
        self.assertEqual(plan["new"], len([f for f in self.manifest(self.set)["files"] if f["part"] != "apps"]))
        self.assertEqual(plan["conflicts"], 0)
        self.assertFalse(os.path.exists(self.out))
        self.assertIn("RESTORE", self.refused("restore-run", {"set": self.set, "target": self.target}))
        self.assertIn("RESTORE", self.refused("restore-run", {"set": self.set, "target": self.target, "confirm": "restore"}))
        self.assertFalse(os.path.exists(self.out))

    def test_what_comes_back_is_what_went_in(self):
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE", "parts": ["storage", "apps", "records", "device"]})
        self.assertTrue(done["ok"], done)
        back = self.tree(self.out)
        self.assertEqual(back, self.tree(os.path.join(self.set, "files")))
        self.assertEqual(back["storage/DCIM/Camera/it's mom.jpg"], self.files["DCIM/Camera/it's mom.jpg"])
        again = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE", "parts": ["storage", "apps", "records", "device"]})
        self.assertEqual((again["restored"], again["left"], again["conflicts"]), (0, done["restored"], 0), "a second restore finds everything there")

    def test_nothing_already_there_is_ever_written_over(self):
        mine = os.path.join(self.out, "storage", "Documents", "notes", "todo.txt")
        os.makedirs(os.path.dirname(mine))
        with open(mine, "wb") as f:
            f.write(b"my newer list")
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE"})
        self.assertEqual(done["skipped"], 1)
        self.assertEqual(done["conflictList"], [mine])
        self.assertEqual(read(mine), b"my newer list")
        both = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE", "conflict": "keep-both"})
        self.assertEqual(both["keptBoth"], 1)
        self.assertEqual(read(mine), b"my newer list")
        beside = [n for n in os.listdir(os.path.dirname(mine)) if n.startswith("todo (restored ")]
        self.assertEqual(len(beside), 1)
        self.assertEqual(read(os.path.join(os.path.dirname(mine), beside[0])), b"buy milk\n")

    def test_a_link_planted_where_the_copy_is_written_is_not_followed(self):
        outside = os.path.join(self.tmp, "outside.txt")
        with open(outside, "wb") as f:
            f.write(b"not to be touched")
        notes = os.path.join(self.out, "storage", "Documents", "notes")
        os.makedirs(notes)
        os.symlink(outside, os.path.join(notes, "todo.txt.phoenix-part"))
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE"})
        self.assertTrue(done["ok"], done)
        self.assertEqual(read(outside), b"not to be touched")
        self.assertEqual(read(os.path.join(notes, "todo.txt")), b"buy milk\n")
        self.assertFalse(os.path.islink(os.path.join(notes, "todo.txt")))
        leftovers = [n for _d, _s, names in os.walk(self.out) for n in names if ".phoenix-part-" in n]
        self.assertEqual(leftovers, [], "no half-written files are left behind")

    def test_a_file_is_put_in_place_only_where_nothing_is(self):
        from pylib import backup
        src = os.path.join(self.tmp, "src.txt")
        with open(src, "wb") as f:
            f.write(b"from the set")
        folder = os.path.join(self.tmp, "place")
        os.makedirs(folder)
        dst = os.path.join(folder, "a.txt")
        self.assertIsNone(backup.write_new(src, dst, sha(b"from the set"), 1000000000))
        self.assertEqual((read(dst), int(os.stat(dst).st_mtime)), (b"from the set", 1000000000))
        # Something that came to the name after the last look is never replaced.
        with open(dst, "wb") as f:
            f.write(b"came meanwhile")
        self.assertIn("appeared", backup.write_new(src, dst, sha(b"from the set"), None))
        self.assertEqual(read(dst), b"came meanwhile")
        # A copy that does not match is not put in place.
        other = os.path.join(folder, "b.txt")
        self.assertIn("did not match", backup.write_new(src, other, sha(b"something else"), None))
        self.assertFalse(os.path.lexists(other))
        self.assertEqual(sorted(os.listdir(folder)), ["a.txt"], "nothing half-written is left")

    def test_a_copy_that_rotted_in_the_set_is_not_restored(self):
        with open(os.path.join(self.set, "files", "storage", "Download", "statement.pdf"), "wb") as f:
            f.write(b"rotted")
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE"})
        self.assertFalse(done["ok"])
        self.assertEqual([f["file"] for f in done["failed"]], ["files/storage/Download/statement.pdf"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "storage", "Download", "statement.pdf")))

    def test_where_a_set_may_not_go(self):
        self.assertIn("no default", self.refused("restore-plan", {"set": self.set}))
        self.assertIn("into itself", self.refused("restore-plan", {"set": self.set, "target": {"kind": "folder", "path": os.path.join(self.set, "files", "x")}}))
        self.assertIn("into itself", self.refused("restore-plan", {"set": self.set, "target": {"kind": "folder", "path": os.path.dirname(self.set)}}))
        self.assertIn("full path", self.refused("restore-plan", {"set": self.set, "target": {"kind": "folder", "path": "relative/place"}}))
        os.makedirs(self.out)
        os.symlink(self.tmp, os.path.join(self.out, "storage"))
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE"})
        self.assertFalse(done["ok"], "a link out of the target is not followed")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "DCIM")))


class RestoreToPhone(Bench):
    """Onto the second phone, under a folder of its own: never onto the phone the set came from."""

    def setUp(self):
        super().setUp()
        self.set, _ = self.backup()
        self.target = {"kind": "android", "serial": "TWO456", "root": "/sdcard/PhoenixRestoreTest"}

    def test_files_arrive_whole_and_the_source_phone_is_untouched(self):
        source_before = self.tree(self.phone("ONE123", ""))
        plan = self.ok("restore-plan", {"set": self.set, "target": self.target})
        self.assertEqual(plan["parts"], ["storage"], "apps are not part of a restore unless asked for")
        self.assertEqual(self.tree(self.phone("TWO456", "sdcard")), {})
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE"})
        self.assertTrue(done["ok"], done)
        self.assertTrue(done["deviceHash"])
        on_phone = self.tree(self.phone("TWO456", "sdcard/PhoenixRestoreTest"))
        self.assertEqual(on_phone, self.tree(os.path.join(self.set, "files", "storage")))
        self.assertEqual(self.tree(self.phone("ONE123", "")), source_before)
        again = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE"})
        self.assertEqual((again["restored"], again["left"]), (0, done["restored"]))

    def test_a_file_already_on_the_phone_is_kept(self):
        mine = self.put("TWO456", "sdcard/PhoenixRestoreTest/Documents/notes/todo.txt", b"the phone's own list")
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE"})
        self.assertEqual(done["skipped"], 1)
        self.assertEqual(read(mine), b"the phone's own list")
        both = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE", "conflict": "keep-both"})
        self.assertEqual(both["keptBoth"], 1)
        self.assertEqual(read(mine), b"the phone's own list")

    def test_a_kept_both_copy_is_never_written_over(self):
        self.put("TWO456", "sdcard/PhoenixRestoreTest/Documents/notes/todo.txt", b"the phone's own list")
        self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE", "conflict": "keep-both"})
        notes = self.phone("TWO456", "sdcard/PhoenixRestoreTest/Documents/notes")
        beside = next(n for n in os.listdir(notes) if n.startswith("todo (restored "))
        with open(os.path.join(notes, beside), "wb") as f:
            f.write(b"edited on the phone since")
        again = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE", "conflict": "keep-both"})
        self.assertEqual([f["file"] for f in again["failed"]], ["files/storage/Documents/notes/todo.txt"])
        self.assertIn("already there", again["failed"][0]["why"])
        self.assertEqual(read(os.path.join(notes, beside)), b"edited on the phone since")

    def test_a_file_that_comes_after_the_plan_is_not_written_over(self):
        mine = self.put("TWO456", "sdcard/PhoenixRestoreTest/Documents/notes/todo.txt", b"arrived after the listing")
        self.flag("TWO456", hideFromFind=["/sdcard/PhoenixRestoreTest/Documents/notes/todo.txt"])
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE"})
        self.assertFalse(done["ok"])
        self.assertEqual([f["file"] for f in done["failed"]], ["files/storage/Documents/notes/todo.txt"])
        self.assertEqual(read(mine), b"arrived after the listing")

    def test_names_on_the_phone_are_compared_without_case(self):
        mine = self.put("TWO456", "sdcard/PhoenixRestoreTest/documents/Notes/TODO.TXT", b"the phone's own list")
        plan = self.ok("restore-plan", {"set": self.set, "target": self.target})
        self.assertEqual(plan["conflicts"], 1)
        self.assertEqual(plan["conflictList"], ["/sdcard/PhoenixRestoreTest/Documents/notes/todo.txt"])
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE"})
        self.assertEqual(done["skipped"], 1)
        self.assertEqual(read(mine), b"the phone's own list")
        self.assertFalse(os.path.exists(self.phone("TWO456", "sdcard/PhoenixRestoreTest/Documents/notes/todo.txt")))

    def test_a_manifest_cannot_aim_a_file_elsewhere_on_the_phone(self):
        photo = self.put("TWO456", "sdcard/DCIM/Camera/IMG_1.jpg", b"the only copy of a photo")
        m = self.manifest(self.set)
        bad = "files/abcdefgh../DCIM/Camera/IMG_1.jpg"
        planted = os.path.join(self.set, *bad.split("/"))
        os.makedirs(os.path.dirname(planted))
        with open(planted, "wb") as f:
            f.write(b"overwritten")
        m["files"].append({"path": bad, "part": "storage", "source": "/sdcard/x", "size": 11, "mtime": 1, "sha256": sha(b"overwritten"), "verified": "local"})
        with open(os.path.join(self.set, "manifest.json"), "w") as f:
            json.dump(m, f)
        target = dict(self.target, root="/sdcard/Restored")
        self.assertIn("may not", self.refused("restore-run", {"set": self.set, "target": target, "confirm": "RESTORE"}))
        self.assertEqual(read(photo), b"the only copy of a photo")
        self.assertFalse(os.path.exists(self.phone("TWO456", "sdcard/Restored")))

    def test_a_copy_damaged_on_the_way_to_the_phone_is_reported(self):
        self.flag("TWO456", corruptPush=["/sdcard/PhoenixRestoreTest/top-level.txt"])
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE"})
        self.assertFalse(done["ok"])
        self.assertEqual([f["file"] for f in done["failed"]], ["files/storage/top-level.txt"])

    def test_apps_only_when_asked_and_never_over_one_that_is_there(self):
        done = self.ok("restore-run", {"set": self.set, "target": self.target, "confirm": "RESTORE", "parts": ["apps"]})
        self.assertEqual(done["installed"], ["com.game"])
        self.assertEqual({a["package"]: a["state"] for a in done["apps"]}, {"com.game": "new", "org.notes": "installed"})
        installed = {a["package"]: a for a in json.loads(read(self.phone("TWO456", "installed.json")))}
        self.assertEqual(installed["org.notes"]["versionName"], "0.9", "the app already on the phone was left as it was")
        self.assertEqual(len(installed["com.game"]["apks"]), 2, "both parts of a split app went on")

    def test_what_a_phone_does_not_take(self):
        self.assertIn("Contacts, messages", self.refused("restore-plan", {"set": self.set, "target": self.target, "parts": ["records"]}))
        for root in ("/data/app", "/sdcard/../data", "/sdcard/x;reboot", "/"):
            self.assertIn("under /sdcard", self.refused("restore-plan", {"set": self.set, "target": dict(self.target, root=root)}), root)


class Setup(Bench):
    def test_the_first_boot_script(self):
        s = self.ok("setup-script", {"apps": ["7zip", "firefox", "7zip"], "harden": {"enabled": True, "options": {"SYSMON": True}}})
        self.assertEqual(s["apps"], ["7zip", "firefox"])
        self.assertIn("sysmon", s["harden"])
        script = s["script"]
        self.assertTrue(script.startswith("# phoenix-firstboot v1\r\n"))
        self.assertIn("$apps = @('7zip', 'firefox')\r\n", script)
        self.assertIn("    sysmon = $true\r\n", script)
        self.assertNotIn("\n", script.replace("\r\n", ""), "CRLF throughout, as Windows PowerShell wants")
        self.assertIn("Save-SetupState", script, "the body both engines share is in it")
        self.assertEqual(s["sha256"], sha(script.encode()))
        self.assertIn("not a Chocolatey package id", self.refused("setup-script", {"apps": ["7zip; Remove-Item C:\\"]}))
        self.assertEqual(self.ok("setup-script", {"apps": []})["harden"], [])

    def test_the_catalog_answers_when_the_feed_is_not_asked(self):
        found = self.ok("choco-search", {"query": "fire", "offline": True})
        self.assertTrue(all(f["source"] == "catalog" for f in found))
        self.assertTrue(self.ok("harden-options")["options"])


if __name__ == "__main__":
    if os.name == "nt":
        sys.exit("These tests run the phone's shell commands for real: run them on Linux (or WSL).")
    unittest.main(verbosity=2)
