#!/usr/bin/env python3
"""Phoenix engine for a Linux host: the twin of phoenix.ps1.

    phoenix.py <command> [--args-path <json>] [--log-path <file>]

The same contract as the PowerShell engine: NDJSON events on stdout, exactly
one "result" event ends every command, exit 0 ok and 1 failure. Python 3
standard library only; a phone is reached through adb (android-tools).

What a Linux host does:
  the cleaner for Android phones on USB       clean-rules clean-devices clean-scan clean-run
  device backups and restores                 backup-devices backup-capabilities backup-plan
                                              backup-run backup-verify restore-plan restore-run
  the set-up of a fresh Windows PC            choco-search harden-options setup-script

What stays on Windows, because it changes or reads the Windows PC it runs on:
packs, plan/apply/undo, snapshots, scan, the runbook, the USB build, and the
answer file (its generator is a .NET program). Each says so when asked for
here. See docs/LINUX-HOST.md.
"""

import json
import os
import platform
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pylib import backup, clean, events, setup, util  # noqa: E402
from pylib.events import EngineError  # noqa: E402

WINDOWS_ONLY = {
    "profile": "It reads the Windows PC the engine runs on.",
    "packs": "Packs change the Windows PC the engine runs on.",
    "plan": "Packs change the Windows PC the engine runs on.",
    "apply": "Packs change the Windows PC the engine runs on.",
    "undo": "Packs change the Windows PC the engine runs on.",
    "snapshots": "Snapshots are of the Windows PC the engine runs on.",
    "scan": "It reads the Windows PC the engine runs on. For a Linux system there is scripts/tools/Scan-LinuxSystem.sh.",
    "state": "The runbook's state is kept on the Windows PC being set up.",
    "mark": "The runbook's state is kept on the Windows PC being set up.",
    "runbook": "The runbook runs on the Windows PC being set up.",
    "drives": "It lists the Windows PC's drives. On Linux: scripts/tools/Get-DiskInventory.sh.",
    "unattend": "The answer-file generator (app/unattend) is a .NET program built for Windows.",
    "unattend-schema": "The answer-file generator (app/unattend) is a .NET program built for Windows.",
    "unattend-defaults": "The answer-file generator (app/unattend) is a .NET program built for Windows.",
    "loadout": "The loadout is fetched and staged on the Windows build PC.",
    "fetch": "The loadout is fetched and staged on the Windows build PC.",
    "usb-build": "On Linux the USB is built with scripts/tools/Build-PhoenixUsb.sh.",
    "usb-verify": "On Linux the USB is built with scripts/tools/Build-PhoenixUsb.sh.",
    "launch": "It starts programs on the Windows PC the engine runs on.",
}


def cmd_version(args):
    return {
        "engineVersion": util.ENGINE_VERSION,
        "engine": "python",
        "pythonVersion": platform.python_version(),
        "isAdmin": hasattr(os, "geteuid") and os.geteuid() == 0,
        "os": " ".join(p for p in (platform.system(), platform.release()) if p),
        "kitRoot": util.KIT_ROOT,
        "commands": list(COMMANDS),
        "windowsOnly": sorted(WINDOWS_ONLY),
    }


COMMANDS = {
    "version": cmd_version,
    "clean-rules": clean.cmd_rules,
    "clean-devices": clean.cmd_devices,
    "clean-scan": clean.cmd_scan,
    "clean-run": clean.cmd_run,
    "choco-search": setup.cmd_choco_search,
    "harden-options": setup.cmd_harden_options,
    "setup-script": setup.cmd_setup_script,
    "backup-devices": backup.cmd_devices,
    "backup-capabilities": backup.cmd_capabilities,
    "backup-plan": backup.cmd_plan,
    "backup-run": backup.cmd_run,
    "backup-verify": backup.cmd_verify,
    "restore-plan": backup.cmd_restore_plan,
    "restore-run": backup.cmd_restore_run,
}


def parse(argv):
    command, args_path, log_path = "version", None, None
    rest = list(argv)
    if rest and not rest[0].startswith("-"):
        command = rest.pop(0)
    while rest:
        flag = rest.pop(0).lower()
        if flag in ("--args-path", "-argspath") and rest:
            args_path = rest.pop(0)
        elif flag in ("--log-path", "-logpath") and rest:
            log_path = rest.pop(0)
        else:
            raise EngineError(f"Unknown argument '{flag}'.")
    return command, args_path, log_path


def main(argv):
    try:
        command, args_path, log_path = parse(argv)
        events.set_log_path(log_path)
        if command in WINDOWS_ONLY:
            raise EngineError(f"'{command}' runs on Windows only. {WINDOWS_ONLY[command]}")
        if command not in COMMANDS:
            raise EngineError(f"Unknown command '{command}'. Known: {', '.join(COMMANDS)}")
        args = {}
        if args_path:
            if not os.path.isfile(args_path):
                raise EngineError(f"ArgsPath not found: {args_path}")
            args = util.read_json(args_path)
            if not isinstance(args, dict):
                raise EngineError("The arguments file must hold one JSON object.")
        events.result(True, COMMANDS[command](args))
        return 0
    except EngineError as e:
        events.log(str(e), "error")
        events.result(False, {"error": str(e), "needsAdmin": False})
        return 1
    except Exception as e:  # anything unexpected still ends with one result event
        events.log(f"{type(e).__name__}: {e}", "error")
        events.result(False, {"error": f"{type(e).__name__}: {e}", "needsAdmin": False})
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
