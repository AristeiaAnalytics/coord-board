# Architecture

## Core design

1. **One writer per board.** The Coordinator owns the master `BOARD.md` and each Lead owns its workstream board, all outside git at `~/.local/share/coord/boards/<slug>/BOARD.md`.
2. **Generated views.** `bin/snapshot.py` and `hooks/auto_snapshot.py` regenerate `HANDOFF.md` per board and `ROLLUP.md` per master board. The Coordinator runs `bin/mindmap.py` to refresh the master `MINDMAP.html` at Lead milestones and at handoff or rotation.
3. **Mechanical freshness over prompt discipline.** On `PostToolUse` and `Stop`, `auto_snapshot.py` compares the SHA-256 content hash of `BOARD.md` with the source hash stored in `HANDOFF.md`, and regenerates only when they differ or the handoff is missing. No timers, no polling, no LLM calls. Non-`/coord` chats exit immediately (~1 ms) because they have no guard lock file.
4. **Dispatch-staleness check.** On `PostToolUse` of a dispatch tool (`delegate_task`, `invoke_subagent`, `task_create`), `auto_snapshot.py` records `<session>.last_dispatch`. On `Stop`, it compares that time with the bound board's modification time, or with the newest `BOARD.md` across all boards if the session has no bound board. If the dispatch is newer, it emits a 1-line reminder to update `BOARD.md`.
5. **Threshold tips fire once per step.** The dispatch tip fires at 8, 12, 16... dispatches, and the archive tip when `Done` rows first pass 8, 12, 16.... The last step shown is kept per session in `<session>.nudged_dispatch` and, per board, in `<session>.nudged_done`, so later tool calls stay quiet. Archiving lowers the remembered step, so a board that fills up again is flagged again.
6. **Strict jobs schema.** `## Jobs` keeps its heading and 8 columns. `snapshot.py --check` warns on drift, so a renamed section or dropped column does not go unnoticed.

## Coordination flow (v0.3)

```text
Stage 0 Plan Gate -> one owner approval -> wave -> cross-provider verify -> archive -> rotate -> next wave
```

- **Stage 0 Plan Gate.** After read-only recon, the Coordinator shows the Mind Map with the goal, finish line, workstreams, Worker and Verifier models, and real gates. The owner approves through an interactive input prompt, setting the Authorised Envelope in the master `BOARD.md`. A Coordinator or Lead that needs a later owner decision opens the same kind of prompt on its own thread.
- **Three tiers.** For two or more distinct workstreams, the Coordinator launches one Lead per workstream with `t3_thread_launch`. Leads own their workstream and fix loops and report milestones to the Coordinator. Workers and independent Verifiers are disposable `delegate_task` jobs with isolated worktrees, logs on disk and receipts of at most 10 lines. Use different provider families for the Worker and Verifier whenever possible.
- **Mind map generator.** `python3 -B bin/mindmap.py --board <board> --rollup` uses the shared board parser and produces self-contained HTML with no LLM or network calls. The map reports malformed rows and unavailable Lead boards on their nodes and on stderr. Board text reaches the page as escaped JSON and is displayed through text nodes.
- **Wave Break.** On Codex and other Stop-hook harnesses, end the turn after dispatching a wave or recording its receipts so snapshot and handoff hooks run between waves.
- **Wave rotation.** At about 140k tokens or 8-12 dispatches, the Coordinator and each Lead drain their own active wave and run `snapshot.py --archive-done`. A fresh `/coord <slug>` thread resumes from `BOARD.md` and `HANDOFF.md`.

These are procedural rules in `SKILL.md`. The hooks enforce role separation and snapshot freshness, not plan approval or model choice.

## Lead boards

In the master `BOARD.md`, add a `## Lead boards` or `## Groups` table with a `Board path` or `Board slug` column. Paths are relative to the master board directory. Bare slugs refer to siblings under `boards/`. The Mind Map automatically includes these boards with job counts and their `Updated` header. Headline priority is Blocked, Doing, Review, Todo, then Done.

For an existing setup with `- **Parent umbrella:** <absolute path to master BOARD.md>` in each Lead board, `--rollup` also discovers those sibling boards. The same header lets `auto_snapshot.py` update `ROLLUP.md` automatically.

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
