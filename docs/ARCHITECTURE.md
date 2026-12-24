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

## Role-drift guard (not a security sandbox)

`hooks/coord_guard.py` is an **accidental role-drift guard**: it stops a cooperative coordinator model from slipping into direct product edits, test runs, or commits. It is **not** a hardened security sandbox. Use your host harness's native permissions and sandbox controls for real security boundaries.

Sometimes a coordinator genuinely needs a tiny direct edit. Instead of disabling the guard permanently, the owner types:

```text
coord hands-on 30m: fix one typo in error copy
```

(Aliases: `coord unlock 30m: <reason>` to lift, `coord delegate-only` or `coord lock` to re-lock immediately.)

`coord_guard.py` logs timestamp, session, expiry, and reason to `~/.local/share/coord/guard/unlocks.log` (`0600` inside a `0700` directory), clamps duration to 1m..4h (default 30m), and auto-relocks when expired, on the next `/coord` prompt, or immediately when re-locked. Audit logs and lock files are explicitly denied from coordinator edit tools.

If a locked session hits an unexpected internal exception, `coord_guard.py` logs the traceback to `~/.local/share/coord/guard/guard_errors.log` and emits a visible `DEGRADED` warning instead of failing silently.

## Harness compatibility

| Harness | Current status | Notes |
|---|---|---|
| Claude Code | Primary supported integration | `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop` wired by `bin/install.py`. Note: `Stop` `systemMessage` is an advisory warning, not enforcement. |
| Codex | Experimental | `bin/install.py` writes `~/.codex/hooks.json`. Codex requires matching `trusted_hash` entries under `[hooks.state]` in `~/.codex/config.toml` before hooks execute; verify lock creation in a test chat. |
| Gemini CLI | Experimental / manual setup | Has native hooks (`BeforeTool`, `AfterTool`, `BeforeAgent`, `AfterAgent`). Handler logic exists in `hooks/`; installer does not yet auto-wire Gemini config. |
| Antigravity | Experimental / manual setup | Has native hooks (including `fullyIdle` on `Stop`). Handler logic exists in `hooks/`; installer does not yet auto-wire Antigravity config. |
| Other hosts | Manual compatibility | Markdown workflow plus `hooks/auto_snapshot.py --scan` (or a macOS `launchd` `WatchPaths` / Linux `systemd` path unit watching `~/.local/share/coord/boards/`). |

## Known limits

- Wake counts (12/15) count **prompt submissions**, not exact token or context-window usage.
- `Done` evidence validation is **completeness lint** (checks for a revision/artifact ref and review marker), not cryptographic proof of independent verification.
- Single-writer ownership per `BOARD.md` is procedural; avoid binding two live coordinator chats to the same board at once.
- `coord-board` does not enforce hard financial budgets or distributed locks across multiple machines. Use it for supervised, single-machine orchestration.
