#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure Core Spotlight retries in an iDroid Mac guest. See docs/development.md."""

import argparse
from collections import defaultdict
import ctypes
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


APPS = {"Word": "Word", "Excel": "Excel", "PowerPoint": "Powerpoint"}
MARKER = b"iDroid: Office recent file indexing paused by macos_spotlight.py\n"
ERROR = "Connection invalid for com.apple.spotlight.IndexAgent"
PREDICATE = ('subsystem == "com.apple.corespotlight" AND '
             f'(eventMessage CONTAINS "{ERROR}" OR eventMessage BEGINSWITH "Submitting donation:")')


def summarize(lines):
    # Only keep counts and sizes. No full paths, document names or raw log messages.
    counts = defaultdict(lambda: [0, 0, 0])
    for line in lines:
        event = json.loads(line)
        if event.get("subsystem") != "com.apple.corespotlight":
            continue  # includes log show's final record count
        name = Path(event.get("processImagePath") or "?").name
        key = (event["processID"], name)
        message = event.get("eventMessage", "")
        if ERROR in message:
            counts[key][0] += 1
        elif message.startswith("Submitting donation:"):
            counts[key][1] += 1
            match = re.search(r"\((\d+) bytes", message)
            if match:
                counts[key][2] += int(match[1])
    return counts


def snapshot():
    lib = ctypes.CDLL(None)
    lib.mach_absolute_time.restype = ctypes.c_uint64
    rows = subprocess.check_output(["/bin/ps", "-A", "-o", "pid=,comm="], text=True)
    tasks = {}
    for row in rows.splitlines():
        fields = row.strip().split(None, 1)
        if len(fields) != 2:
            continue
        pid, path = fields
        # PROC_PIDTASKINFO, as implemented in kernel/bsd_proc.cpp. Both CPU
        # counters use the same time base as mach_absolute_time in this guest.
        info = (ctypes.c_uint64 * 12)()
        if lib.proc_pidinfo(int(pid), 4, ctypes.c_uint64(0), info, 96) == 96:
            tasks[int(pid), Path(path).name] = (info[2] + info[3], lib.mach_absolute_time())
    return tasks


def measure(seconds):
    before = snapshot()
    time.sleep(seconds)
    after = snapshot()
    cmd = ["/usr/bin/log", "show", "--last", f"{seconds}s", "--style", "ndjson",
           "--predicate", PREDICATE]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True) as log:
        counts = summarize(log.stdout)
        if log.wait():
            raise RuntimeError("log show failed")
    # Keep idle Office processes visible for before/after measurements.
    office = {f"Microsoft {app}" for app in APPS}
    for key in after:
        if key[1] in office:
            counts.setdefault(key, [0, 0, 0])
    print(f"{seconds}s sample (CPU 100% = one core, bytes = submitted, including retries)")
    print("   PID    CPU%   errors  submits        bytes  process")
    for key, (errors, submits, size) in sorted(counts.items(), key=lambda item: -item[1][2]):
        cpu = "-"
        if key in before and key in after:
            old, start = before[key]
            new, end = after[key]
            if new >= old and end > start:
                cpu = f"{100 * (new - old) / (end - start):.2f}"
        print(f"{key[0]:6} {cpu:>7} {errors:8} {submits:8} {size:12}  {key[1]}")


def swap(a, b):
    # Darwin renamex_np(RENAME_SWAP), implemented by kernel/bsd_fs.cpp.
    # Exchange the cache directory with the marker in one filesystem operation.
    lib = ctypes.CDLL(None, use_errno=True)
    rename_swap = 0x2
    if lib.renamex_np(os.fsencode(a), os.fsencode(b), rename_swap):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def change_cache(cache, restore):
    backup = cache.with_name("spotlightindexer.idroid-backup")
    for path in (cache, backup):
        if path.resolve() != path.absolute():
            raise RuntimeError(f"refusing symlink in {path}")
    source = backup if restore else cache
    tracker = source / "AggregatedMRUSpotlightIndexedData.json"
    if not source.is_dir() or tracker.is_symlink() or not tracker.is_file():
        raise RuntimeError(f"expected an Office Spotlight cache at {source}")
    if restore:
        if not cache.is_file() or cache.stat().st_size != len(MARKER) or cache.read_bytes() != MARKER:
            raise RuntimeError("refusing to replace an unrecognized file")
        swap(cache, backup)
        backup.unlink()
    else:
        with backup.open("xb") as marker:
            marker.write(MARKER)
        try:
            swap(cache, backup)
        except OSError:
            backup.unlink()
            raise


def change(app, restore):
    name = f"Microsoft {app}"
    processes = subprocess.check_output(["/bin/ps", "-A", "-o", "comm="], text=True)
    if any(Path(row.strip()).name == name for row in processes.splitlines()):
        raise RuntimeError(f"quit {name} first")
    if not restore:
        status = subprocess.run(["/usr/bin/mdutil", "-s", "/"], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if status.returncode or status.stdout.strip() != "Spotlight server is disabled.":
            raise RuntimeError("could not confirm that the Spotlight server is disabled")
    container = Path.home() / "Library/Containers" / f"com.microsoft.{APPS[app]}"
    cache = container / "Data/Library/Application Support/Microsoft/Office/16.0/spotlightindexer"
    change_cache(cache, restore)
    print(name, "recent file indexing restored" if restore else "recent file indexing paused")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--seconds", type=int, default=20, help="measure all clients (default 20)")
    mode.add_argument("--pause", choices=APPS, help="pause Office recent file indexing")
    mode.add_argument("--restore", choices=APPS, help="undo --pause")
    args = parser.parse_args()
    if sys.platform != "darwin" or not Path("/usr/libexec/idroid-mac-input").is_file():
        parser.error("run inside an iDroid macOS guest")
    if args.pause or args.restore:
        change(args.pause or args.restore, bool(args.restore))
    elif args.seconds > 0:
        measure(args.seconds)
    else:
        parser.error("--seconds must be positive")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError) as error:
        sys.exit(str(error))
