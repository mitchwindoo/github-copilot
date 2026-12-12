---
description: 'Every Copilot session records its own estimated AI credit usage, with its originating repository and workspace, into daily markdown ledgers.'
applyTo: '**'
---

# Session Usage Ledger

Every Copilot session keeps one row per local day in two ledgers:

- `~/.copilot/usage/YYYY-MM-DD.md` is the central ledger for all sessions.
- `<main checkout>/.github/usage/YYYY-MM-DD.md` is the per-repo ledger, written to the repository's **main working tree** (resolved through `git rev-parse --git-common-dir`). Sessions in Copilot app worktrees therefore share one file with the main checkout. It is skipped (central only) for bare repositories, removed worktrees, and sessions with no resolvable repository.
- Per-repo ledgers are a **local, per-user billing record** used for cost attribution: each person logs their own Copilot usage. Never commit them to project repositories and do not add tracked `.gitignore` entries for them; a per-clone `.git/info/exclude` entry (`.github/usage/`) guards against accidental commits.

## Project and chat sessions

Copilot app Project coordinators and standalone chats run under `~/.copilot/chats/<date>/<slug>`. That directory sits inside the `~/.copilot` repository, but `~/.copilot` is never treated as their repository. Their repository is resolved by `hooks/scripts/session_attribution.py`, in order:

1. A `session_overrides` entry in `~/.copilot/copilot-usage/acs-billing-projects.json`, matched by `session_id`, then case-insensitive `session_name` (`repository` is `owner/repo`; optional `main_checkout` sets the local main working tree).
2. The single repository shared by every child session the coordinator created (`create_session`, `open_pr_session`, `open_issue_session`, `fork_session` tool results; only returned session ids are read).
3. Otherwise `unknown`: central ledger only. Mixed-repository children are listed in a warning; add an override to attribute them.

Each row shows the session ID, session name, repository (`owner/repo`), workspace (the starting directory), request count, and estimated credits used that day.

## Rules

- Recording is automatic. The user-level hooks in `~/.copilot/hooks/user-hooks.json` run `~/.copilot/hooks/scripts/session_usage_ledger.py`:
  - On `agentStop`, after each turn's final model call, so the row includes the whole turn.
  - On `sessionEnd`.
- The script finds the session ID in `$COPILOT_AGENT_SESSION_ID`.
- The repository and workspace come from the session's `workspace.yaml` (`repository`, `cwd`, `git_root`). These record where the session started, not the directory a later command ran in.
- Do not run the script yourself at the end of a turn. A mid-turn run misses model calls still in progress, so it lags, and the extra tool call costs credits.
- Run it manually only when the user asks or hooks are unavailable: `python3 ~/.copilot/hooks/scripts/session_usage_ledger.py`. On Windows use `python`.
- To drop misattributed rows, run `python3 ~/.copilot/hooks/scripts/session_usage_ledger.py --remove-session <id> --ledger-dir <dir>` (repeatable); it rebuilds totals and deletes a day file left with no rows.
- Never hand-edit the table between the `usage-table` markers. The script upserts this session's row, recomputes totals, locks each file against concurrent sessions, and migrates older 5-column tables.
- A warning of `no usage events yet` is normal early in a session. Do not invent values.
- Credits are estimates (`totalNanoAiu / 1e9`), read-only from `~/.copilot/session-state/<id>/events.jsonl`, falling back to `~/.copilot/session-store.db`. The GitHub billing usage report is authoritative.
- Do not commit per-repo ledger files; they are local per-user records.

## Validation

- `python3 ~/.copilot/hooks/scripts/session_usage_ledger.py --self-test` (includes worktree-to-main-checkout and Project/chat attribution cases)
