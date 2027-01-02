# coord-board

A lean, zero-dependency Python coordinator kit for multi-agent coding sessions (Claude Code primary; Codex, Antigravity, and Gemini CLI experimental; other hosts via manual scan).

Keep **one clean Markdown board per thread outside git**, discourage role drift with a **lightweight guard hook**, and keep `HANDOFF.md` fresh **automatically at zero token cost**.

## Non-goals

- **Not a security sandbox.** Use your harness's native permissions/sandbox for real security boundaries.
- **Not an agent launcher or distributed lock manager.** Designed for supervised, single-machine orchestration.
- **Not cryptographic verification.** `Done` evidence checks are completeness lint; independent reviewers still do the verifying.

## Why this exists

Heavy SQLite ledgers and strict ceremony slow down supervised work and spawn throwaway folders. Pure prompt rules ("remember to update the handoff") quietly rot once sessions get busy.

`coord-board` keeps only the pieces that earn their keep:

1. **Outside-git `BOARD.md`** (`~/.local/share/coord/boards/<slug>/BOARD.md`) — single-writer table of jobs, finish tests, owners, and evidence. Living outside git avoids merge conflicts across worktrees.
2. **Role-drift guard (`hooks/coord_guard.py`)** — locks chats started with `/coord` so the coordinator dispatches instead of slipping into product edits. Supports expiring overrides (`coord hands-on 30m: <reason>`, alias `coord unlock 30m: <reason>`), immediate `coord delegate-only` (alias `coord lock`), and context-token limits (warning at 110k, rotation lock at 140k; prompt and dispatch counts never lock or nudge). Logs exceptions visibly (`DEGRADED`) to `~/.local/share/coord/guard/guard_errors.log`.
3. **Auto-snapshot (`bin/snapshot.py` + `hooks/auto_snapshot.py`)** — regenerates `HANDOFF.md` on `PostToolUse` / `Stop` (or via `--scan` / macOS `launchd` `WatchPaths` / Linux `systemd` path unit) using SHA-256 content hashes. Reports `dirty: unknown` if `git status` fails (never false `dirty: 0`), warns on malformed rows or incomplete `Done` evidence, and nudges on `Stop` if a worker was dispatched without updating the bound board.
4. **`ROLLUP.md`** (optional). Lead boards with a `- **Parent umbrella:** <path>` header feed the master board's summary table, maintained by `auto_snapshot.py`.

## Coordination in v0.3

- **Stage 0 Plan Gate.** The Coordinator shows the Mind Map in chat and uses an interactive prompt for owner approval. The Coordinator or Lead opens an interactive, clickable or writable prompt on its own thread whenever it needs an owner decision.
- **Project hierarchy.** A project groups initiatives. Each initiative has one master board and Mind Map owned by its Coordinator. Each board has one writer. For two or more distinct workstreams, the Coordinator launches one Lead thread per workstream. A Lead can own an optional subboard. Each Lead dispatches disposable Workers and independent Verifiers via `delegate_task` in isolated worktrees. Use different provider families for Workers and Verifiers whenever possible.
- **Zero-token Mind Map.** `bin/mindmap.py` turns `BOARD.md` into a self-contained interactive `MINDMAP.html`. List Lead boards in a `## Lead boards` or `## Groups` table with a `Board path` or `Board slug` column to include their counts, status and last update. Pass `--rollup` to also find sibling boards with a matching `Parent umbrella` header. The Coordinator refreshes the map at Lead milestones and on handoff or rotation.
- **Wave Break and rotation.** End the turn after dispatching a wave or recording its receipts so Codex and other Stop-hook harnesses can snapshot and generate handoffs. Around 140k context tokens, drain the wave. Board writers archive older verified jobs and continue in a fresh `/coord <slug>` thread. Leads without a subboard report milestones and rotation handoffs to the Coordinator, who records status, evidence, blockers and next steps on the master board and briefs the replacement Lead.
- **More harnesses.** `install.py` accepts `--harness antigravity` and `--harness gemini`, plus `--install-launchd` for a macOS `WatchPaths` watcher.

Plan, routing, and rotation are coordinator instructions in `SKILL.md`, not mechanically enforced.

## Layout

```text
coord-board/
  bin/
    boards.py            # Resolve/list boards by cwd, worktree, or slug
    snapshot.py          # Board -> HANDOFF.md generator, --check, --archive-done
    mindmap.py           # Board -> interactive MINDMAP.html generator, --rollup, --out, --stdout
    install.py           # Idempotent hook & SKILL.md installer, --install-launchd, --uninstall-launchd, --doctor, --uninstall
  hooks/
    coord_guard.py       # /coord drift guard, expiring overrides, --check-session, DEGRADED logging
    auto_snapshot.py     # Zero-token auto-snapshot, lint warnings, stale-board reminder, ROLLUP.md
  templates/
    BOARD.md             # Starter board template
  docs/
    ARCHITECTURE.md      # Architecture, harness compatibility table, limits
  tests/
    test_coord.py        # Unit & regression tests (stdlib unittest)
  SKILL.md               # Lean coordinator skill prompt
```

## Quick start

1. Run the test suite:
   ```bash
   python3 -B tests/test_coord.py -v
   ```
2. Preview the hook config and optional `SKILL.md` install (dry-run by default):
   ```bash
   python3 -B bin/install.py --harness claude --install-skill
   python3 -B bin/install.py --harness codex --install-skill
   python3 -B bin/install.py --harness antigravity --install-skill
   python3 -B bin/install.py --harness gemini --install-skill
   ```
   Pass `--apply` to write entries (creates a timestamped backup first). On Codex, approve the added hook entries under `[hooks.state]` (`trusted_hash`) in `~/.codex/config.toml` so Codex actually executes them.
3. Verify the installation at any time:
   ```bash
   python3 -B bin/install.py --harness claude --doctor
   ```
   To check whether a chat is a coord session (prints the lock path and exits 0 if so, otherwise exits 1):
   ```bash
   python3 -B hooks/coord_guard.py --check-session <SESSION>
   ```
4. Create a board outside git:
   ```bash
   mkdir -p ~/.local/share/coord/boards/my-project
   cp templates/BOARD.md ~/.local/share/coord/boards/my-project/BOARD.md
   ```
5. Start or resume with zero paths to remember:
   - Run **`/coord`** inside the project folder to match the registered project or `- **Repo(s):**` via `bin/boards.py --cwd .` (or see a numbered list if 0 or >1 match).
   - Run **`/coord <name>`** to jump straight to a specific board (exact match, or lists candidates if ambiguous).
   - Run **`/handoff`** inside a warm `/coord` chat to refresh `HANDOFF.md`, check for running workers, and print the short `/coord <slug>` line for the next chat.
6. See the whole board as an interactive radial mind map: the goal in the centre, a branch per Lead board and per status, and a card per job. Tap anything for its full text, or switch to `List`. This writes `MINDMAP.html` beside the board; use `--out <path>` or `--stdout` to send it elsewhere, and re-run it after the board changes:
   ```bash
   python3 -B bin/mindmap.py --board ~/.local/share/coord/boards/my-project/BOARD.md --rollup
   ```
7. Between waves, archive older `Done` rows into the sibling `ARCHIVE.md`. `--keep-done N` keeps the last N `Done` rows in board order, not by completion time (default 3). Older `Done` rows without both an artifact/revision reference and review evidence stay on `BOARD.md`:
   ```bash
   python3 -B bin/snapshot.py --board ~/.local/share/coord/boards/my-project/BOARD.md --archive-done
   ```

## Project discovery

The optional registry lives at `~/.local/share/coord/projects.json`, beside the boards directory. With `COORD_BOARDS_DIR` set, use its parent directory. The CLI reads this file without changing it. Without it, existing Repo(s) and name lookups work as before.

```json
{
  "projects": {
    "sample-project": {
      "root": "/absolute/path",
      "title": "Sample Project",
      "boards": {
        "search-index": {"state": "current", "purpose": "Index documents"}
      }
    }
  }
}
```

Use unique absolute roots and assign each board slug once. An empty project uses `"boards": {}`. Invalid registries stop discovery with an error.

- `python3 -B bin/boards.py --projects` lists every registered project and its visible board count, including zero.
- `python3 -B bin/boards.py --project sample-project` lists boards with their state, purpose and job counts. Add `--json` for structured results.
- `python3 -B bin/boards.py --cwd .` selects the most specific registered root, including in linked Git worktrees. Outside registered roots it falls back to board Repo(s).
- `python3 -B bin/boards.py --list` shows current boards and unclassified boards. New boards stay visible and appear under a project when their Repo(s) identify one project.
- `python3 -B bin/boards.py --name search-index --include-inactive` also searches parked and history boards. Both states are hidden by default, even for exact names. The flag works with all discovery modes. It does not change board state or authorise work.

## Automatic classification

Create an empty `auto-classify` file beside `projects.json` to opt in. The picker computes automatic entries on every read. Explicit registry entries always win. New boards become current when all declared repo paths identify the same project or a current parent provides that project. The deepest registered root wins. Use a parent slug, an absolute path or a relative path such as `../parent/BOARD.md`. Missing or conflicting information, circular ancestry and inactive parents require review.

Use `python3 -B bin/boards.py --review` to see unresolved assignments, current boards with all jobs Done and boards whose file has been idle for 30 days. A flag never changes lifecycle or grants permission. Confirm a project or manually park or retire a board by setting an explicit entry with its purpose and state in the registry. Removing the opt-in file restores the original discovery behaviour.

For a scheduled inventory, run `python3 -B bin/classification.py` nightly. It atomically replaces only the generated `classification.json` beside the registry. The picker never relies on that snapshot. New boards are visible immediately without a scheduled run.

## Uninstall & privacy

Remove hooks cleanly (creates a backup first; use the same `--harness` you installed):
```bash
python3 -B bin/install.py --harness claude --uninstall
python3 -B bin/install.py --harness codex --uninstall
```
If you installed the macOS watcher, remove it separately (dry run without `--apply`):
```bash
python3 -B bin/install.py --uninstall-launchd --apply
```
State is stored locally under `~/.local/share/coord/` (`0700` dirs, `0600` log/state files) with no network calls or telemetry. Delete that folder to remove all boards and logs.

## Non-hook fallback (all models / manual edits)

To keep `HANDOFF.md` and `ROLLUP.md` fresh across **every** harness, run `hooks/auto_snapshot.py --scan` on demand or trigger it from a file watcher:

- **macOS:** preview the `launchd` `WatchPaths` watcher, then re-run with `--apply` to install it:
  ```bash
  python3 -B bin/install.py --install-launchd
  ```
  It watches the boards root and existing board files. After adding a board folder, re-run with `--install-launchd --apply`, or run `--scan`.
- **Linux:** set up a `systemd` path unit yourself that runs the same `--scan` command.

Zero tokens, zero polling.

## Cost & requirements

- **Python 3.9+ stdlib only** (no `pip install`).
- **0 LLM tokens** on normal runs; hooks print a short 1-line message only when a board row is broken, `Done` evidence fails completeness lint, or a worker was dispatched without updating the board, plus a 1-line tip to archive (more than 8 `Done` rows). It shows once, then again only after another 4 rows.
- Normal (non-`/coord`) chats skip the boards directory entirely (~1 ms exit).

## License

MIT — see [LICENSE](LICENSE).
