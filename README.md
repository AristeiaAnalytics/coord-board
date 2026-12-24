# coord-board

A lean, zero-dependency Python coordinator kit for multi-agent coding sessions (Claude Code primary, Codex experimental, other hosts via manual scan or native hooks).

Keep **one clean Markdown board per thread outside git**, discourage role drift with a **lightweight guard hook**, and keep `HANDOFF.md` fresh **automatically at zero token cost**.

## Non-goals

- **Not a security sandbox.** Use your harness's native permissions/sandbox for real security boundaries.
- **Not an agent launcher or distributed lock manager.** Designed for supervised, single-machine orchestration.
- **Not cryptographic verification.** `Done` evidence checks are completeness lint; independent reviewers still do the verifying.

## Why this exists

Heavy SQLite ledgers and strict ceremony slow down supervised work and spawn throwaway folders. Pure prompt rules ("remember to update the handoff") quietly rot once sessions get busy.

`coord-board` keeps only the pieces that earn their keep:

1. **Outside-git `BOARD.md`** (`~/.local/share/coord/boards/<slug>/BOARD.md`) — single-writer table of jobs, finish tests, owners, and evidence. Living outside git avoids merge conflicts across worktrees.
2. **Role-drift guard (`hooks/coord_guard.py`)** — locks chats started with `/coord` so the coordinator dispatches instead of slipping into product edits. Supports expiring overrides (`coord hands-on 30m: <reason>`, alias `coord unlock 30m: <reason>`), immediate `coord delegate-only` (alias `coord lock`), and prompt-count reminders at 12 and 15 turns. Logs exceptions visibly (`DEGRADED`) to `~/.local/share/coord/guard/guard_errors.log`.
3. **Auto-snapshot (`bin/snapshot.py` + `hooks/auto_snapshot.py`)** — regenerates `HANDOFF.md` on `PostToolUse` / `Stop` (or via `--scan` / macOS `launchd` `WatchPaths` / Linux `systemd` path unit) using SHA-256 content hashes. Reports `dirty: unknown` if `git status` fails (never false `dirty: 0`), warns on malformed rows or incomplete `Done` evidence, and nudges on `Stop` if a worker was dispatched without updating the bound board.
4. **Program-of-boards `ROLLUP.md`** (optional) — child boards point to `- **Parent umbrella:** <path>` and `auto_snapshot.py` maintains a manifest-hashed `ROLLUP.md` summary table that clears cleanly when child boards are removed.

## Layout

```text
coord-board/
  bin/
    boards.py            # Resolve/list boards by cwd, worktree, or slug
    snapshot.py          # Board -> HANDOFF.md generator (stdlib only)
    install.py           # Idempotent hook & SKILL.md installer, --doctor, --uninstall
  hooks/
    coord_guard.py       # /coord drift guard, expiring overrides, DEGRADED logging
    auto_snapshot.py     # Zero-token auto-snapshot, lint warnings, dispatch nudge, ROLLUP.md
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
   ```
   Pass `--apply` to write entries (creates a timestamped backup first). On Codex, approve the added hook entries under `[hooks.state]` (`trusted_hash`) in `~/.codex/config.toml` so Codex actually executes them.
3. Verify the installation at any time:
   ```bash
   python3 -B bin/install.py --harness claude --doctor
   ```
4. Create a board outside git:
   ```bash
   mkdir -p ~/.local/share/coord/boards/my-project
   cp templates/BOARD.md ~/.local/share/coord/boards/my-project/BOARD.md
   ```
5. Start or resume with zero paths to remember:
   - Run **`/coord`** inside the project folder to match the board from `- **Repo(s):**` via `bin/boards.py --cwd .` (or see a numbered list if 0 or >1 match).
   - Run **`/coord <name>`** to jump straight to a specific board (exact match, or lists candidates if ambiguous).
   - Run **`/handoff`** inside a warm `/coord` chat to refresh `HANDOFF.md`, check for running workers, and print the short `/coord <slug>` line for the next chat.

## Uninstall & privacy

Remove hooks cleanly (creates a backup first):
```bash
python3 -B bin/install.py --harness claude --uninstall
python3 -B bin/install.py --harness codex --uninstall
```
State is stored locally under `~/.local/share/coord/` (`0700` dirs, `0600` log/state files) with no network calls or telemetry. Delete that folder to remove all boards and logs.

## Non-hook fallback (all models / manual edits)

To keep `HANDOFF.md` and `ROLLUP.md` fresh across **every** harness, run `hooks/auto_snapshot.py --scan` on demand or trigger it from a macOS `launchd` `WatchPaths` / Linux `systemd` path unit watching `~/.local/share/coord/boards/`. Zero tokens, zero polling.

## Cost & requirements

- **Python 3.9+ stdlib only** (no `pip install`).
- **0 LLM tokens** on normal runs; only prints a short 1-line warning (~15 tokens) when a board row is broken, `Done` evidence fails completeness lint, or a worker was dispatched without updating the board.
- Normal (non-`/coord`) chats skip the boards directory entirely (~1 ms exit).

## License

MIT — see [LICENSE](LICENSE).
