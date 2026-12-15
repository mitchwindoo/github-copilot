---
name: repo-summary
description: 'Summarize recent repository work by workspace session. Use when: user asks for a changelog, work summary, progress update, standup notes, what changed, recent activity, or commit history summary. Reports each session task, solution, verified result, and in-range commits.'
argument-hint: 'Optional: time range like "last 3 days", "since Monday", "this sprint"'
---

# Repository Work Summary

Produce a clean, human-readable summary of recent repository work. The output should be understandable by project managers, stakeholders, and developers.

## When to Use

- User asks "what's been done?", "summarize recent work", "what changed?"
- Generating standup notes or progress updates
- Creating a changelog for a time period
- Reviewing work before a meeting or handoff

## Procedure

### 1. Determine Time Range

Ask the user what period to cover. Offer these common options:
- Since a specific date or day ("since Monday", "last 7 days")
- Since a tag or release
- A number of recent commits ("last 10 commits")
- Between two commits or branches

If the user doesn't specify, ask before proceeding.

### 2. Gather Git Data

Run these commands to collect context:

```bash
# Get commit log with files changed (adjust date/range as needed)
git log --since="<date>" --pretty=format:"%h|%ad|%an|%s" --date=short --name-status

# For a quick overview of what areas were touched
git log --since="<date>" --pretty=format:"%h %ad %s" --date=short --stat
```

If the user specifies a commit range instead of dates:
```bash
git log <start>..<end> --pretty=format:"%h|%ad|%an|%s" --date=short --name-status
```

### Gather Workspace Sessions

For the selected time frame, identify sessions associated with the workspace:

- Use local session history by the session summary, repository, created-at, and updated-at fields.
- Include active or completed sessions whose activity overlaps the selected range.
- For each session, review the task presented, the implementation or investigation performed, and the resulting evidence.
- Do not present an inferred or partial result as verified. Use "Verified", "Partially verified", or "Not verified" exactly when needed.
- Exclude unrelated repositories and sessions that did not work in this workspace.
- Exclude internal plan-only research unless it materially affected the outcome.

### 3. Classify Changes

Group the raw changes into these human-friendly categories:

| Category | What to include |
|----------|----------------|
| **Views & UI** | Perspective views, style classes, stylesheets, page configs |
| **Logic & Scripts** | Python scripts, gateway events, timers, tag-change scripts |
| **Data & Queries** | Named queries, tag configurations, database changes |
| **Configuration** | Project settings, session props, global props, permissions |
| **Documentation** | README files, instructions, comments, task notes |
| **Infrastructure** | Docker, CI/CD, git config, build tooling |

### 4. Format the Summary

Use this structure:

```markdown
## Work Summary: [date range]

### [Date or Date Range]

#### [Session name or short workstream title]

**Task presented**
- [Plain-language description of the request or problem]

**How it was solved**
- [Implementation, diagnosis, or investigation performed]
- [Most important supporting decision or change]

**Verified result**
- [Measured or observed result, test, deployment, or live validation]
- Use "Not verified" when no direct evidence is available.

**Commits**
- `abc1234` — [Short commit summary]
- `def5678` — [Short commit summary]

---
[Repeat for each session or workstream]
```

For a multi-day range, group sections by date first, then list sessions for that date.

Collapse several sessions into one workstream only when they share the same task and result. Otherwise, list sessions separately.

If a session only investigated or planned work and produced no verified result, say so plainly.

Keep the solution section outcome-focused. Mention implementation detail only where it explains why the result was achieved.

Include commit hashes only for the selected time frame. If no commits occurred, write "No commits in this range."

### 5. Tone & Language Rules

- **Default tone**: Friendly and clear — like explaining to a project manager what the team accomplished
- Use plain language: "Added a new status indicator to the dashboard" not "Implemented SVG fill-based alertActive style class on ia.display.icon component"
- Lead with the *what* and *why*, not the *how*
- Use action verbs: Added, Fixed, Updated, Removed, Reorganized, Improved
- If a commit message is cryptic, interpret the file changes to describe the intent
- Keep bullet points to one line each
- Group related commits into a single bullet when they're part of the same effort
- Include the commit hash in parentheses at the end only if the user requests technical detail

### 6. Adjustments by Audience

If the user specifies a different audience, adjust:

| Audience | Adjustments |
|----------|-------------|
| **Project managers** (default) | Focus on features, fixes, progress. Skip implementation details. |
| **Developers** | Include file paths, commit hashes, technical context. Tag each bullet as `[feature]`, `[fix]`, `[refactor]`, or `[chore]`. |
| **Stakeholders** | High-level only. Group into themes like "reliability improvements" or "new features". |
| **All / mixed** | Use the PM default but add a collapsible "Technical Details" section at the end if there's useful detail. |

### 7. Edge Cases

- **Merge commits**: Skip unless they represent meaningful integration points
- **WIP/fixup commits**: Consolidate into the final result they achieved
- **Reverts**: Mention only if the revert itself is significant; otherwise omit both the original and the revert
- **Empty range**: Tell the user "No commits found in that range" and suggest alternative ranges
- **Very large ranges (50+ commits)**: Summarize by theme rather than individual items; offer to break into smaller chunks
- **Long time ranges (1 month+)**: Group by week instead of individual days (e.g., "Week of Jan 13") to keep the summary scannable

## Output Location

- **Default**: Present the summary directly in chat
- If the user asks to save it, write to `tasks/changelog.md` or a path they specify

## Example Output

> ## Work Summary: Jan 13 – Jan 17
>
> ### Monday, Jan 13
>
> #### Operator dashboard
>
> **Task presented**
> - Fix the operator dashboard so active line status is visible at a glance.
>
> **How it was solved**
> - Updated the dashboard status view and aligned the navigation highlight with the active page.
>
> **Verified result**
> - Verified: the dashboard displayed current line status and the active navigation item after a local browser check.
>
> **Commits**
> - `abc1234` — Added operator dashboard status and navigation updates
