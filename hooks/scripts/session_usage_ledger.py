#!/usr/bin/env python3
"""Upsert one Copilot session's credit usage into daily markdown ledgers.

Each run writes the session's row to:
  * ~/.copilot/usage/YYYY-MM-DD.md              (central, every session)
  * <main checkout>/.github/usage/YYYY-MM-DD.md   (repo main working tree; Project/chat sessions via session_attribution)

Usage:
    python3 ~/.copilot/hooks/scripts/session_usage_ledger.py                 # id from $COPILOT_AGENT_SESSION_ID
    python3 ~/.copilot/hooks/scripts/session_usage_ledger.py --session-id <id>
    echo '{"sessionId": "<id>"}' | python3 ~/.copilot/hooks/scripts/session_usage_ledger.py
    python3 ~/.copilot/hooks/scripts/session_usage_ledger.py --self-test

Credits are estimates from local telemetry (totalNanoAiu / 1e9). The GitHub
billing usage report is authoritative. Live accounting checkpoints reconcile
charges missing from individual records, including main/background work.
Reconciliation differences belong to the local day the checkpoint was observed;
records after the latest checkpoint are added normally.
"""

import argparse
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from session_attribution import is_chat_workspace, main_worktree_of, read_workspace, resolve_chat_session  # noqa: E402

COPILOT_HOME = os.environ.get("COPILOT_HOME") or os.path.expanduser("~/.copilot")
DEFAULT_DB = os.path.join(COPILOT_HOME, "session-store.db")
CENTRAL_DIR = os.path.join(COPILOT_HOME, "usage")
START, END = "<!-- usage-table:start -->", "<!-- usage-table:end -->"
HEADER = ("| Session ID | Session name | Repository | Workspace | Requests | Credits (est.) | Last updated |\n"
          "|---|---|---|---|---:|---:|---|")
SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
SCRIPT_LABEL = "~/.copilot/hooks/scripts/session_usage_ledger.py"


def warn(msg):
    sys.stderr.write("[usage-ledger] WARNING: %s\n" % msg)


def to_local_date(stamp):
    # Step 1: Telemetry timestamps are UTC in either ISO-8601 or SQLite format.
    text = stamp.replace("Z", "").replace("T", " ")[:19]
    utc = datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return utc.astimezone().strftime("%Y-%m-%d")


def add_event(by_day, created_at, nano):
    day = to_local_date(created_at)
    requests, credits = by_day.get(day, (0, 0.0))
    by_day[day] = (requests + 1, credits + (nano or 0) / 1e9)


def git_root_of(path):
    # Step 1: Resolve the repository root of a directory; None when it is not a git checkout.
    if not path or not os.path.isdir(path):
        return None
    try:
        out = subprocess.check_output(["git", "-C", path, "rev-parse", "--show-toplevel"],
                                      stderr=subprocess.DEVNULL, timeout=5)
        return out.decode("utf-8").strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def read_session_state(state_dir):
    """Return (meta, by_day) from a live session's events.jsonl + workspace.yaml."""
    # Step 1: Session name and origin (repository, cwd, git root) come from workspace.yaml.
    info = read_workspace(state_dir)
    meta = {"name": info.get("name") or "unknown", "repository": info.get("repository"),
            "cwd": info.get("cwd"), "git_root": info.get("git_root")}
    # Step 2: Reconcile cumulative checkpoints without adding their covered records twice.
    by_day, seen, checkpoints = {}, set(), set()
    total_nano = 0
    with open(os.path.join(state_dir, "events.jsonl"), encoding="utf-8") as handle:
        for line in handle:
            if '"session.usage_record"' not in line and '"session.usage_checkpoint"' not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                warn("skipped malformed events.jsonl line.")
                continue
            if event.get("type") == "session.usage_checkpoint":
                checkpoint_id = event.get("id")
                if checkpoint_id in checkpoints:
                    continue
                nano = event.get("data", {}).get("totalNanoAiu")
                if (isinstance(nano, bool) or not isinstance(nano, (int, float))
                        or not math.isfinite(nano) or nano < 0):
                    warn("skipped checkpoint with invalid totalNanoAiu.")
                    continue
                if checkpoint_id:
                    checkpoints.add(checkpoint_id)
                day = to_local_date(event["timestamp"])
                requests, credits = by_day.get(day, (0, 0.0))
                by_day[day] = (requests, credits + (nano - total_nano) / 1e9)
                total_nano = nano
                continue
            if event.get("type") != "session.usage_record":
                continue
            usage = event.get("data", {}).get("usage", {})
            usage_id = usage.get("accounting", {}).get("usageId") or event.get("id")
            if usage_id in seen:
                continue
            seen.add(usage_id)
            nano = usage.get("copilotUsage", {}).get("totalNanoAiu") or 0
            add_event(by_day, event["timestamp"], nano)
            total_nano += nano
    return meta, by_day


def read_usage(db_path, session_id):
    """Return (meta, by_day) for one session from the shared session store (flushed late)."""
    # Step 1: Open read-only so the live session store is never modified.
    conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    try:
        row = conn.execute("SELECT summary, repository, cwd FROM sessions WHERE id = ?",
                           (session_id,)).fetchone()
        events = conn.execute(
            "SELECT created_at, total_nano_aiu FROM assistant_usage_events WHERE session_id = ?",
            (session_id,),
        ).fetchall()
    finally:
        conn.close()
    # Step 2: Bucket each usage event by the local day it happened on.
    by_day = {}
    for created_at, nano in events:
        add_event(by_day, created_at, nano)
    row = row or (None, None, None)
    return {"name": row[0] or "unknown", "repository": row[1], "cwd": row[2], "git_root": None}, by_day


@contextmanager
def file_lock(path, timeout=10.0):
    # Step 1: Portable exclusive lock so concurrent sessions don't clobber a day file.
    lock = path + ".lock"
    deadline = time.time() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except OSError:
            if time.time() > deadline or (os.path.exists(lock) and time.time() - os.path.getmtime(lock) > 60):
                # ponytail: stale-lock breaker; a writer holding the lock past the timeout is assumed dead.
                try:
                    os.remove(lock)
                except OSError:
                    pass
                continue
            time.sleep(0.1)
    try:
        yield
    finally:
        os.close(fd)
        os.remove(lock)


def split_cells(line):
    # Step 1: Split on unescaped pipes only; names and paths may contain escaped "\|".
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def parse_row(line):
    cells = split_cells(line)
    return cells[0], int(cells[-3]), float(cells[-2])


def cell(text):
    return (text or "unknown").replace("|", "\\|").replace("\n", " ")


def upsert_day(path, day, session_id, meta, requests, credits):
    rows = load_rows(path, {session_id})
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    workspace = meta.get("cwd") or ""
    home = os.path.expanduser("~")
    if workspace.startswith(home):
        workspace = "~" + workspace[len(home):]
    rows.append("| %s | %s | %s | %s | %d | %.4f | %s |" % (
        session_id, cell(meta.get("name")), cell(meta.get("repository")), cell(workspace or None),
        requests, credits, stamp))
    write_rows(path, day, rows)


def remove_sessions(path, day, session_ids):
    """Drop sessions' rows and rebuild totals; delete the file when no rows remain. Returns rows removed."""
    if not os.path.exists(path):
        return 0
    before = load_rows(path, set())
    rows = load_rows(path, set(session_ids))
    if len(rows) == len(before):
        return 0
    if rows:
        write_rows(path, day, rows)
    else:
        os.remove(path)
    return len(before) - len(rows)


def load_rows(path, drop_ids):
    # Step 1: Load existing rows, dropping the given sessions' rows and the total row.
    rows = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        if START in text and END in text:
            lines = text.split(START, 1)[1].split(END, 1)[0].strip().splitlines()
            legacy = bool(lines) and "Repository" not in lines[0]
            for line in lines[2:]:
                if line.startswith("| **Total**") or parse_row(line)[0] in drop_ids:
                    continue
                if legacy:
                    # Step 2: Migrate pre-repository rows (5 columns) to the 7-column layout.
                    cells = split_cells(line)
                    line = "| %s |" % " | ".join(cells[:2] + ["unknown", "unknown"] + cells[2:])
                rows.append(line)
        else:
            warn("%s has no usage-table markers; rewriting it." % path)
    return rows


def write_rows(path, day, rows):
    # Step 3: Sort by last update, then rebuild totals from every row.
    rows.sort(key=lambda r: split_cells(r)[-1])
    parsed = [parse_row(r) for r in rows]
    total = "| **Total** | %d sessions | | | %d | %.4f | |" % (
        len(parsed), sum(p[1] for p in parsed), sum(p[2] for p in parsed))
    content = "\n".join([
        "# Copilot usage - %s" % day, "",
        "Credits are estimates from local Copilot session telemetry (`totalNanoAiu / 1e9`). "
        "The GitHub billing usage report is authoritative. Maintained by "
        "`%s`; do not edit the table by hand." % SCRIPT_LABEL, "",
        START, HEADER] + rows + [total, END, ""])
    # Step 4: Write atomically so a reader never sees a half-written file.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
    os.replace(tmp, path)


def resolve_repo_root(session_id, meta, copilot_home):
    """Main working tree for the per-repo ledger; None means central ledger only."""
    # Step 1: Project/chat sessions live under ~/.copilot/chats; ~/.copilot is never their repo.
    if is_chat_workspace(meta.get("cwd"), copilot_home):
        resolved = resolve_chat_session(copilot_home, session_id, meta.get("name"))
        meta["repository"] = resolved["repository"]
        if not resolved["repository"] or not resolved["main_checkout"]:
            warn("%s %s" % (session_id, resolved["note"]))
        return resolved["main_checkout"] if resolved["repository"] else None
    # Step 2: Worktrees share their repository's main checkout so one doc collects every session.
    root = meta.get("git_root")
    if not root or not os.path.isdir(root):
        root = git_root_of(meta.get("cwd"))
    return main_worktree_of(root) if root else None


def record(session_id, db_path, central_dir, hook_cwd=None):
    # Step 1: Validate inputs at the trust boundary (hook stdin / CLI args / env).
    if not SAFE_ID.match(session_id or ""):
        warn("invalid or missing session id; nothing recorded.")
        return 0
    # Step 2: Prefer the live per-session event log; the shared session-store.db is flushed late.
    state_dir = os.path.join(os.path.dirname(db_path), "session-state", session_id)
    if os.path.exists(os.path.join(state_dir, "events.jsonl")):
        meta, by_day = read_session_state(state_dir)
    elif os.path.exists(db_path):
        meta, by_day = read_usage(db_path, session_id)
    else:
        warn("no session-state or session store found for %s; nothing recorded." % session_id)
        return 0
    if not by_day:
        warn("no usage events yet for session %s; nothing recorded." % session_id)
        return 0
    # Step 3: The per-repo ledger goes in the main checkout of the repo the session belongs to.
    meta["cwd"] = meta.get("cwd") or hook_cwd
    repo_root = resolve_repo_root(session_id, meta, os.path.dirname(db_path))
    out_dirs = [central_dir]
    if repo_root:
        out_dirs.append(os.path.join(repo_root, ".github", "usage"))
    else:
        warn("session %s has no resolvable main checkout; central ledger only." % session_id)
    # Step 4: Upsert one row per day the session consumed credits, in every ledger.
    for out_dir in out_dirs:
        os.makedirs(out_dir, exist_ok=True)
        for day, (requests, credits) in sorted(by_day.items()):
            path = os.path.join(out_dir, "%s.md" % day)
            with file_lock(path):
                upsert_day(path, day, session_id, meta, requests, credits)
    for day, (requests, credits) in sorted(by_day.items()):
        print("[usage-ledger] %s: %s [%s] %d requests, %.4f credits (est.) -> %s" % (
            day, session_id, meta.get("repository") or meta.get("cwd") or "unknown",
            requests, credits, ", ".join(out_dirs)))
    return 0


def self_test():
    # Step 1: Two sessions in one day, then an update, must yield 2 rows and correct totals.
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "2026-01-01.md")
    meta = {"name": "First | piped", "repository": "o/r", "cwd": "/w|x"}
    upsert_day(path, "2026-01-01", "a1", meta, 2, 1.5)
    upsert_day(path, "2026-01-01", "b2", {"name": "Second"}, 1, 0.25)
    upsert_day(path, "2026-01-01", "a1", meta, 3, 2.0)
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    assert text.count("| a1 |") == 1 and "| b2 | Second | unknown | unknown |" in text, text
    assert "| o/r | /w\\|x | 3 |" in text, text
    assert "| **Total** | 2 sessions | | | 4 | 2.2500 | |" in text, text
    # Step 2: A legacy 5-column file must migrate without losing other sessions' rows.
    legacy = os.path.join(tmp, "2026-01-02.md")
    with open(legacy, "w", encoding="utf-8") as handle:
        handle.write("\n".join([START, "| Session ID | Session name | Requests | Credits (est.) | Last updated |",
                                "|---|---|---:|---:|---|", "| old | Old \\| one | 4 | 1.0000 | 2026-01-02 09:00 MST |",
                                "| **Total** | 1 sessions | 4 | 1.0000 | |", END, ""]))
    upsert_day(legacy, "2026-01-02", "new", meta, 1, 0.5)
    with open(legacy, encoding="utf-8") as handle:
        text = handle.read()
    assert "| old | Old \\| one | unknown | unknown | 4 | 1.0000 |" in text, text
    assert "| **Total** | 2 sessions | | | 5 | 1.5000 | |" in text, text
    assert remove_sessions(legacy, "2026-01-02", ["new"]) == 1
    with open(legacy, encoding="utf-8") as handle:
        text = handle.read()
    assert "| new |" not in text and "| **Total** | 1 sessions | | | 4 | 1.0000 | |" in text, text
    assert remove_sessions(legacy, "2026-01-02", ["old"]) == 1 and not os.path.exists(legacy)
    assert to_local_date("2026-01-01T12:00:00.000Z") and to_local_date("2026-01-01 12:00:00")
    # Checkpoints include charges absent from individual main/background records.
    # Ignoring them must fail this regression; adding them twice must also fail.
    with tempfile.TemporaryDirectory() as state:
        def stamp(day):
            return datetime(2026, 1, day, 12).astimezone(timezone.utc).isoformat()

        def usage(day, usage_id, credits, parent=None):
            return {"type": "session.usage_record", "id": usage_id,
                    "timestamp": stamp(day), "data": {"usage": {
                        "accounting": {"usageId": usage_id},
                        "parentToolCallId": parent,
                        "copilotUsage": {"totalNanoAiu": credits * 10**9}}}}

        def checkpoint(day, event_id, credits):
            return {"type": "session.usage_checkpoint", "id": event_id,
                    "timestamp": stamp(day), "data": {"totalNanoAiu": credits * 10**9}}

        events = [usage(1, "main", 2), usage(1, "child", 3, "task-1"),
                  checkpoint(1, "checkpoint-1", 8),
                  usage(2, "next", 1), checkpoint(2, "checkpoint-2", 10),
                  usage(2, "tail", 2), usage(1, "child", 3, "task-1"),
                  checkpoint(2, "checkpoint-2", 10)]
        event_path = os.path.join(state, "events.jsonl")
        with open(event_path, "w", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps(event) + "\n")
        _, by_day = read_session_state(state)
        assert by_day == {"2026-01-01": (2, 8.0), "2026-01-02": (2, 4.0)}, by_day

        with open(event_path, "w", encoding="utf-8") as handle:
            for event in [usage(1, "main", 2), usage(1, "child", 3, "task-1")]:
                handle.write(json.dumps(event) + "\n")
        _, by_day = read_session_state(state)
        assert by_day == {"2026-01-01": (2, 5.0)}, by_day
    attribution_self_test()
    print("self-test passed")
    return 0


def attribution_self_test():
    # Worktree rows must land in the main checkout; chats/ sessions must never resolve to ~/.copilot.
    with tempfile.TemporaryDirectory() as tmp:
        home = os.path.realpath(tmp)

        def git(*args):
            subprocess.check_call(["git"] + list(args), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def repo(name):
            main = os.path.join(home, name)
            git("init", "-q", main)
            git("-C", main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i")
            git("-C", main, "remote", "add", "origin", "git@github.com:o/%s.git" % name)
            tree = os.path.join(home, "wt", name)
            git("-C", main, "worktree", "add", "-q", tree)
            return main, tree

        def session(sid, cwd, repository=None, name=None, children=()):
            state = os.path.join(home, "session-state", sid)
            os.makedirs(state)
            with open(os.path.join(state, "workspace.yaml"), "w", encoding="utf-8") as handle:
                handle.write("id: %s\ncwd: %s\ngit_root: %s\n" % (sid, cwd, home if "chats" in cwd else cwd))
                handle.write("repository: %s\n" % repository if repository else "")
                handle.write("name: %s\n" % name if name else "")
            with open(os.path.join(state, "events.jsonl"), "w", encoding="utf-8") as handle:
                for index, child in enumerate(children):
                    call = "call-%d" % index
                    handle.write(json.dumps({"type": "tool.execution_start",
                                             "data": {"toolName": "create_session", "toolCallId": call}}) + "\n")
                    handle.write(json.dumps({"type": "tool.execution_complete", "data": {
                        "toolCallId": call, "result": {"content": "Created session \"x\" (id: %s). "
                                                                  "Assignment ID: assignment:%s:%s" % (child, sid, call)}}}) + "\n")

        main_a, tree_a = repo("alpha")
        main_b, tree_b = repo("beta")
        chats = os.path.join(home, "chats", "2026-01-01")
        os.makedirs(chats)
        ids = ["%08d-0000-4000-8000-000000000000" % n for n in range(8)]
        session(ids[0], tree_a, "o/alpha")
        session(ids[1], tree_b)  # no repository field: derived from the worktree's origin
        session(ids[2], chats + "/s2", name="Overridden Project", children=[ids[0], ids[1]])
        session(ids[3], chats + "/s3", children=[ids[0]])
        session(ids[4], chats + "/s4", children=[ids[0], ids[1]])
        session(ids[5], chats + "/s5")
        with open(os.path.join(home, "billing.json"), "w", encoding="utf-8") as handle:
            json.dump({"projects": [], "session_overrides": [
                {"session_name": "overridden project", "repository": "o/beta"}]}, handle)
        os.makedirs(os.path.join(home, "copilot-usage"))
        os.replace(os.path.join(home, "billing.json"), os.path.join(home, "copilot-usage", "acs-billing-projects.json"))

        assert main_worktree_of(tree_a) == main_a and main_worktree_of(main_a) == main_a
        assert resolve_repo_root(ids[0], {"git_root": tree_a}, home) == main_a
        assert is_chat_workspace(chats + "/s2", home) and not is_chat_workspace(home, home)
        cases = {ids[2]: ("o/beta", main_b), ids[3]: ("o/alpha", main_a), ids[4]: (None, None), ids[5]: (None, None)}
        for sid, (repository, root) in cases.items():
            meta = read_workspace(os.path.join(home, "session-state", sid))
            assert resolve_repo_root(sid, meta, home) == root, (sid, meta)
            assert meta["repository"] == repository, (sid, meta)
        mixed = resolve_chat_session(home, ids[4])
        assert "o/alpha" in mixed["note"] and "o/beta" in mixed["note"], mixed


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--session-id")
    parser.add_argument("--session-db", default=DEFAULT_DB)
    parser.add_argument("--out-dir", default=CENTRAL_DIR, help="central ledger directory")
    parser.add_argument("--remove-session", action="append", metavar="ID",
                        help="drop this session's rows from every day file in --ledger-dir (repeatable)")
    parser.add_argument("--ledger-dir", help="ledger directory for --remove-session")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    if args.remove_session:
        if not args.ledger_dir or not all(SAFE_ID.match(sid) for sid in args.remove_session):
            parser.error("--remove-session needs valid ids and --ledger-dir")
        for name in sorted(os.listdir(args.ledger_dir)):
            match = re.match(r"^(\d{4}-\d{2}-\d{2})\.md$", name)
            if match:
                path = os.path.join(args.ledger_dir, name)
                with file_lock(path):
                    removed = remove_sessions(path, match.group(1), args.remove_session)
                if removed:
                    print("[usage-ledger] %s: removed %d rows%s" % (
                        path, removed, "" if os.path.exists(path) else "; no rows left, file deleted"))
        return 0
    session_id, hook_cwd = args.session_id, None
    if not sys.stdin.isatty():
        # Step 1: Hook mode - the event arrives as JSON on stdin (cwd always; session id rarely).
        try:
            raw = sys.stdin.read().strip()
            event = json.loads(raw) if raw else {}
            session_id = session_id or event.get("sessionId") or event.get("session_id")
            hook_cwd = event.get("cwd")
        except ValueError:
            warn("hook stdin was not valid JSON.")
    # Step 2: Documented hook payloads carry no session id; the host exports it to child processes.
    session_id = session_id or os.environ.get("COPILOT_AGENT_SESSION_ID")
    try:
        return record(session_id, args.session_db, args.out_dir, hook_cwd)
    except Exception as exc:  # never fail the hosting session over a ledger write
        warn("failed to record usage: %s" % exc)
        return 0


if __name__ == "__main__":
    sys.exit(main())
