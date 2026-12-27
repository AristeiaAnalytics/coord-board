# Architecture

## Core design

1. **One writer per board.** Each coordinator thread owns exactly one `BOARD.md` outside tracked git branches (`~/.local/share/coord/boards/<slug>/BOARD.md`).
2. **Generated views are read-only.** `HANDOFF.md` (per board) and `ROLLUP.md` (per umbrella board) are regenerated atomically by `bin/snapshot.py` and `hooks/auto_snapshot.py`. `MINDMAP.html` is written on demand by `bin/mindmap.py`; hooks do not refresh it. Coordinators never hand-edit any of them.
3. **Mechanical freshness over prompt discipline.** On `PostToolUse` and `Stop`, `auto_snapshot.py` compares the SHA-256 content hash of `BOARD.md` with the source hash stored in `HANDOFF.md`, and regenerates only when they differ or the handoff is missing. No timers, no polling, no LLM calls. Non-`/coord` chats exit immediately (~1 ms) because they have no guard lock file.
4. **Dispatch-staleness check.** On `PostToolUse` of a dispatch tool (`delegate_task`, `invoke_subagent`, `task_create`), `auto_snapshot.py` records `<session>.last_dispatch`. On `Stop`, it compares that time with the bound board's modification time, or with the newest `BOARD.md` across all boards if the session has no bound board. If the dispatch is newer, it emits a 1-line reminder to update `BOARD.md`.
5. **Threshold tips fire once per step.** The dispatch tip fires at 8, 12, 16... dispatches, and the archive tip when `Done` rows first pass 8, 12, 16.... The last step shown is kept per session in `<session>.nudged_dispatch` and, per board, in `<session>.nudged_done`, so later tool calls stay quiet. Archiving lowers the remembered step, so a board that fills up again is flagged again.
6. **Strict jobs schema.** `## Jobs` keeps its heading and 8 columns. `snapshot.py --check` warns on drift, so a renamed section or dropped column does not go unnoticed.

## Coordination flow (v0.2)

```text
Stage 0 Plan Gate -> one owner approval -> wave -> cross-provider verify -> archive -> rotate -> next wave
```

- **Stage 0 Plan Gate.** Before any new board or phase: read-only recon, then a visual Execution Plan in chat, drawn as a top-down mind map (goal and finish line, parallel workstream branches with builder/verifier models and phases, then integration and real gates). One approval sets the Authorised Envelope, recorded in the `BOARD.md` header so it survives thread changes.
- **Mind map generator.** `python3 -B <coord-hybrid>/bin/mindmap.py --board <board>` reuses the `snapshot.py` parser to draw the board as one self-contained HTML page, with no LLM or network calls. Board text is embedded as escaped JSON and shown through `textContent`, so markup in a board cell is displayed, never run. Malformed job rows are reported on the map and on stderr.
- **Cross-provider routing.** The coordinator discovers available models once per thread, then sends board jobs through the host's cross-provider delegation tool, with a separate git worktree for each parallel builder. Tiers are Cheap (checks), Mid (builds and fixes), and Strong (hard bugs, architecture, cutovers). Builder and verifier come from different provider families when more than one is available, because models from one family tend to share blind spots.
- **Bounded worker subagents.** Workers spawn none by default. A brief may allow 2-3 cheap or read-only, non-recursive helpers. Parallel code changes are separate board rows.
- **Wave rotation.** At about 140k tokens or 8-12 dispatches, the coordinator stops dispatching, lets the active wave finish, and runs `snapshot.py --archive-done` to move older `Done` rows with review evidence into the sibling `ARCHIVE.md`. A fresh `/coord <slug>` thread then starts from `BOARD.md` + `HANDOFF.md`, and the old thread stops coordinating. Compaction is only for a thread that active workers still depend on.

These are procedural rules in `SKILL.md`. The hooks enforce role separation and snapshot freshness, not plan approval or model choice.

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
| Antigravity | Experimental | Wired by `bin/install.py --harness antigravity`. The snapshot hook is registered on plain `Stop`; neither hook reads `fullyIdle`. Verify lock creation in a test chat. |
| Gemini CLI | Experimental | Wired by `bin/install.py --harness gemini` using native hooks (`BeforeTool`, `AfterTool`, `BeforeAgent`, `AfterAgent`). Verify lock creation in a test chat. |
| Other hosts | Manual compatibility | Markdown workflow plus `hooks/auto_snapshot.py --scan`, run on demand or from a watcher. |

**Watcher (any harness, macOS):** `bin/install.py --install-launchd` is a dry run that prints the `launchd` agent; add `--apply` to install it. The agent runs `auto_snapshot.py --scan` when boards change, so edits made outside a hooked chat still refresh `HANDOFF.md`. Its `WatchPaths` cover the boards root and the `BOARD.md` files that exist at install time, not new ones added later. After adding a board folder, re-run `--install-launchd --apply`, or run `--scan` by hand. Remove the agent with `--uninstall-launchd --apply` (also a dry run without `--apply`). On Linux, use a `systemd` path unit with the same scan command.

**Session check (any harness):** `python3 -B hooks/coord_guard.py --check-session <SESSION>` prints the lock file path and exits 0 if that session is a coord session (including one that is temporarily unlocked). Otherwise it prints nothing and exits 1.

## Known limits

- Wake counts (12/15) count **prompt submissions**, not exact token or context-window usage. The 140k-token drain point is the coordinator's own estimate unless the host reports usage.
- `Done` evidence validation is **completeness lint** (checks for a revision/artifact ref and review marker), not cryptographic proof of independent verification.
- Single-writer ownership per `BOARD.md` is procedural; avoid binding two live coordinator chats to the same board at once.
- `coord-board` does not enforce hard financial budgets or distributed locks across multiple machines. Use it for supervised, single-machine orchestration.
