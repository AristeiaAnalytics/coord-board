# Architecture

## Core design

1. **One writer per board.** Each coordinator thread owns exactly one `BOARD.md` outside tracked git branches (`~/.local/share/coord/boards/<slug>/BOARD.md`).
2. **Generated views are read-only.** `HANDOFF.md` (per board) and `ROLLUP.md` (per umbrella board) are regenerated atomically by `bin/snapshot.py` and `hooks/auto_snapshot.py`. Coordinators never hand-edit them.
3. **Mechanical freshness over prompt discipline.** Hooks compare `mtime(BOARD.md)` against `mtime(HANDOFF.md)` on `PostToolUse` and `Stop`. No timers, no polling, no LLM calls. Non-`/coord` chats exit immediately (~1 ms) because they have no guard lock file.
4. **Dispatch-staleness check.** On `PostToolUse` of a dispatch tool (`delegate_task`, `invoke_subagent`, `task_create`), `auto_snapshot.py` records `<session>.last_dispatch`. On `Stop`, if `.last_dispatch` is newer than every `BOARD.md`, it emits a 1-line reminder to update `BOARD.md`.

## Scaling to multiple groups (program-of-boards)

When one project spans multiple parallel domains (e.g. app release, R&D, events), do not share one `BOARD.md` across multiple coordinator threads — they will overwrite each other's rows.

Instead:
- Create one umbrella board: `boards/<program>/BOARD.md` (owned only by the top coordinator).
- Create one board per group: `boards/<program>-<group>/BOARD.md`, with header:
  ```markdown
  - **Parent umbrella:** ~/.local/share/coord/boards/<program>/BOARD.md
  ```
- Child coordinators only edit their own `BOARD.md`.
- The top coordinator never edits child boards; it reads `boards/<program>/ROLLUP.md` and each child's `HANDOFF.md`.

`auto_snapshot.py` updates `ROLLUP.md` automatically whenever any child board changes.

## Expiring guard unlocks

Sometimes a coordinator genuinely needs a tiny direct edit. Instead of disabling the guard permanently, the owner types:

```text
coord unlock 30m: fix one typo in error copy
```

`coord_guard.py` logs timestamp, session, expiry, and reason to `~/.local/share/coord/guard/unlocks.log`, clamps duration to 1m..4h (default 30m), and auto-relocks when expired or on the next `/coord` prompt.

## Known limits

- Hook payloads and hook-loading paths differ across harnesses. Claude Code's `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, and `Stop` are proven in live runs.
- **Codex hook trust:** Codex requires a matching `trusted_hash` entry under `[hooks.state]` in `~/.codex/config.toml` before hooks in `~/.codex/hooks.json` execute. Unapproved entries (or an entry marked `enabled = false`) are skipped silently, so verify guard lock creation on a test chat before relying on Codex hook enforcement.
- **Non-hook harnesses (Gemini CLI, Antigravity, etc.):** use a filesystem watcher (macOS `launchd` `WatchPaths` or Linux `systemd` path unit) calling `hooks/auto_snapshot.py --scan` on `~/.local/share/coord/boards/`. That keeps `HANDOFF.md` and `ROLLUP.md` fresh automatically at zero tokens regardless of which model edited `BOARD.md`.
- `coord-hybrid` does not enforce hard financial budgets or distributed locks across multiple machines. Use it for supervised, single-machine orchestration.
