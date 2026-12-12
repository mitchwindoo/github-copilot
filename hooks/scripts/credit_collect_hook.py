#!/usr/bin/env python3
"""sessionEnd hook: refresh the JSONL credit ledger and summary in the background.

The hook process only spawns a detached runner and exits 0 immediately, so a
session never waits on (or fails because of) collection. The runner takes an
exclusive lock (concurrent session ends skip instead of double-running), runs
``bin/copilot-credit-collect.py --all-repositories`` with a hard timeout, then
regenerates the summary with ``bin/copilot-credit-rollup.py``. Collection is
idempotent by record_key; a degraded pricing fetch still appends telemetry with
null estimates. Output is appended to logs/credit-collect-hook.log (git-ignored).

Usage:
    python3 ~/.copilot/hooks/scripts/credit_collect_hook.py          # hook entry
    python3 ~/.copilot/hooks/scripts/credit_collect_hook.py --run    # runner, foreground
"""

import os
import subprocess
import sys
import time
from datetime import datetime, timezone

COPILOT_HOME = os.environ.get("COPILOT_HOME") or os.path.expanduser("~/.copilot")
LOG_DIR = os.path.join(COPILOT_HOME, "logs")
LOCK = os.path.join(LOG_DIR, "credit-collect-hook.lock")
LOG = os.path.join(LOG_DIR, "credit-collect-hook.log")
BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "bin")
COLLECT_TIMEOUT_SEC = 180
ROLLUP_TIMEOUT_SEC = 60
STALE_LOCK_SEC = COLLECT_TIMEOUT_SEC + ROLLUP_TIMEOUT_SEC + 60


def log(handle, text):
    handle.write("%s %s\n" % (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), text.rstrip()))
    handle.flush()


def acquire_lock():
    try:
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        if time.time() - os.path.getmtime(LOCK) < STALE_LOCK_SEC:
            return None
        # ponytail: a lock older than the runner's total timeout is assumed abandoned.
        os.remove(LOCK)
        return acquire_lock()
    os.write(fd, str(os.getpid()).encode("ascii"))
    return fd


def step(handle, script, args, timeout):
    try:
        result = subprocess.run([sys.executable, os.path.join(BIN, script)] + args, cwd=COPILOT_HOME,
                                capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        log(handle, "%s timed out after %ss" % (script, timeout))
        return False
    for line in (result.stdout + result.stderr).splitlines():
        log(handle, "%s: %s" % (script, line))
    # Exit 1 means degraded-but-written (e.g. pricing page unreachable); 2 is a hard failure.
    return result.returncode in (0, 1)


def run():
    os.makedirs(LOG_DIR, exist_ok=True)
    fd = acquire_lock()
    if fd is None:
        return 0
    try:
        with open(LOG, "a", encoding="utf-8") as handle:
            if step(handle, "copilot-credit-collect.py", ["--all-repositories"], COLLECT_TIMEOUT_SEC):
                step(handle, "copilot-credit-rollup.py", [], ROLLUP_TIMEOUT_SEC)
    finally:
        os.close(fd)
        os.remove(LOCK)
    return 0


def spawn():
    try:
        sys.stdin.read()  # drain the hook payload; nothing in it is needed
    except (OSError, ValueError):
        pass
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
              "close_fds": True, "cwd": COPILOT_HOME}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "--run"], **kwargs)
    except OSError as exc:
        sys.stderr.write("[credit-collect] WARNING: could not start collector: %s\n" % exc)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run() if "--run" in sys.argv[1:] else spawn())
    except Exception as exc:  # never fail the hosting session over ledger collection
        sys.stderr.write("[credit-collect] WARNING: %s\n" % exc)
        sys.exit(0)
