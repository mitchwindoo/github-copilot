"""Shared repository attribution for Copilot usage ledgers.

Used by hooks/scripts/session_usage_ledger.py and bin/copilot-credit-collect.py.

* Copilot app Project coordinators and standalone chats run under
  ``<COPILOT_HOME>/chats/``; that directory sits inside the ~/.copilot repo but
  is never the session's repository. Their repository comes from, in order:
  an explicit ``session_overrides`` entry in copilot-usage/acs-billing-projects.json,
  the single repository shared by every child session they created, or unknown.
* Worktree sessions resolve to the repository's main working tree so every
  session of one repository writes the same per-repo usage doc.

Only workspace.yaml metadata and the result text of session-creating tool calls
are read; prompts and responses are never parsed.
"""

import json
import os
import re
import subprocess

CHILD_SESSION_TOOLS = {"create_session", "open_pr_session", "open_issue_session", "fork_session"}
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
OWNER_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def read_workspace(state_dir):
    """Return top-level scalar keys of workspace.yaml (no YAML dependency needed)."""
    info = {}
    workspace = os.path.join(state_dir, "workspace.yaml")
    if os.path.exists(workspace):
        with open(workspace, encoding="utf-8") as handle:
            for line in handle:
                match = re.match(r"^([A-Za-z_]+):\s*(.*)$", line.rstrip("\n"))
                if match:
                    info[match.group(1)] = match.group(2).strip().strip("'\"")
    return info


def is_chat_workspace(cwd, copilot_home):
    if not cwd:
        return False
    chats = os.path.join(os.path.realpath(copilot_home), "chats")
    path = os.path.realpath(cwd)
    return path == chats or path.startswith(chats + os.sep)


def _git(path, *args):
    if not path or not os.path.isdir(path):
        return None
    try:
        out = subprocess.check_output(["git", "-C", path] + list(args), stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.decode("utf-8").strip() or None


def main_worktree_of(path):
    """Main working tree of the checkout containing ``path``; None for bare or non-git paths."""
    common = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common or os.path.basename(os.path.normpath(common)) != ".git":
        return None
    root = os.path.dirname(os.path.normpath(common))
    return root if os.path.isdir(root) else None


def repo_from_remote(remote):
    """``owner/repo`` from an HTTPS, SSH, or scp-style remote; None when unparseable."""
    if not remote:
        return None
    text = remote.strip()
    match = re.match(r"^[^@/]+@[^:/]+:(.+)$", text)  # scp-style git@host:owner/repo
    path = match.group(1) if match else re.sub(r"^[a-z+]+://[^/]+/", "", text)
    path = re.sub(r"\.git$", "", path.strip("/"))
    return path if OWNER_REPO.match(path) else None


def load_session_overrides(path):
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    entries = data.get("session_overrides", []) if isinstance(data, dict) else []
    return [entry for entry in entries if isinstance(entry, dict) and OWNER_REPO.match(entry.get("repository") or "")]


def match_override(overrides, session_id, name):
    by_name = (name or "").strip().lower()
    for entry in overrides:
        if entry.get("session_id") == session_id:
            return entry
    for entry in overrides:
        if by_name and by_name not in ("unknown",) and (entry.get("session_name") or "").strip().lower() == by_name:
            return entry
    return None


def child_session_ids(events_path, own_id):
    """Session ids returned by session-creating tool calls in one session's event log."""
    if not os.path.isfile(events_path):
        return []
    calls, children = set(), []
    with open(events_path, encoding="utf-8") as handle:
        for line in handle:
            if '"tool.execution_' not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            data = event.get("data") or {}
            if event.get("type") == "tool.execution_start" and data.get("toolName") in CHILD_SESSION_TOOLS:
                calls.add(data.get("toolCallId"))
            elif event.get("type") == "tool.execution_complete" and data.get("toolCallId") in calls:
                result = data.get("result")
                text = result.get("content") if isinstance(result, dict) else result
                for child in UUID.findall(text if isinstance(text, str) else json.dumps(text)):
                    if child != own_id and child not in children:
                        children.append(child)
    return children


def child_repository(state_root, child_id, copilot_home):
    """(owner/repo, checkout path) for a child session; (None, None) when unknown."""
    state_dir = os.path.join(state_root, child_id)
    info = read_workspace(state_dir)
    if not info or is_chat_workspace(info.get("cwd"), copilot_home):
        return None, None
    checkout = info.get("git_root") or info.get("cwd")
    repository = info.get("repository") or repo_from_remote(_git(checkout, "remote", "get-url", "origin"))
    return repository, checkout


def resolve_chat_session(copilot_home, session_id, name=None, overrides_path=None):
    """Resolve a chats/ session to {repository, main_checkout, note}; repository None means unknown."""
    state_root = os.path.join(copilot_home, "session-state")
    if overrides_path is None:
        overrides_path = os.path.join(copilot_home, "copilot-usage", "acs-billing-projects.json")
    name = name or read_workspace(os.path.join(state_root, session_id)).get("name")
    children = {}
    for child in child_session_ids(os.path.join(state_root, session_id, "events.jsonl"), session_id):
        repository, checkout = child_repository(state_root, child, copilot_home)
        if repository:
            children.setdefault(repository.lower(), (repository, []))[1].append(checkout)

    def checkout_for(repository, explicit=None):
        for path in [explicit] + list(children.get(repository.lower(), (None, []))[1]):
            root = main_worktree_of(path) if path else None
            if root:
                return root
        return None

    override = match_override(load_session_overrides(overrides_path), session_id, name)
    if override:
        repository = override["repository"]
        return {"repository": repository, "main_checkout": checkout_for(repository, override.get("main_checkout")),
                "note": "Repository from acs-billing-projects.json session_overrides."}
    if len(children) == 1:
        repository = next(iter(children.values()))[0]
        return {"repository": repository, "main_checkout": checkout_for(repository),
                "note": "Repository derived from the single repository of this session's child sessions."}
    if children:
        candidates = ", ".join(sorted(value[0] for value in children.values()))
        return {"repository": None, "main_checkout": None,
                "note": "Project/chat session children span several repositories (%s); "
                        "add a session_overrides entry to attribute it." % candidates}
    return {"repository": None, "main_checkout": None,
            "note": "Project/chat session with no override and no repository-backed child sessions."}
