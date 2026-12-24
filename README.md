# coord-hybrid

A lean, zero-dependency Python coordinator kit for multi-agent coding sessions (Claude Code, Codex, Gemini CLI, Antigravity).

Keep **one clean Markdown board per thread outside git**, enforce coordinator discipline with a **lightweight guard hook**, and keep `HANDOFF.md` + umbrella `ROLLUP.md` files **automatically fresh at zero token cost**.

## Why this exists

Heavy SQLite ledgers and strict ceremony often slow down supervised work and spawn throwaway folders. Pure prompt rules ("remember to update the handoff") quietly rot once sessions get busy.

`coord-hybrid` keeps only the four pieces that earn their keep:

1. **Outside-git `BOARD.md`** (`~/.local/share/coord/boards/<slug>/BOARD.md`) — single-writer table of jobs, finish tests, owners, and evidence. Living outside git avoids merge conflicts across worktrees.
2. **Guard hook (`hooks/coord_guard.py`)** — locks chats started with `/coord` so the coordinator dispatches and verifies instead of editing product files directly. Supports expiring overrides (`coord unlock 30m: <reason>`) logged to `unlocks.log`, plus wake reminders at 12 and 15 turns.
3. **Auto-snapshot (`bin/snapshot.py` + `hooks/auto_snapshot.py`)** — regenerates `HANDOFF.md` on `PostToolUse` / `Stop` (or via `--scan` / macOS `launchd` `WatchPaths`) only when `BOARD.md` is newer than `HANDOFF.md`. Auto-detects git repos from `- **Repo(s):**`, reports all worktrees, stamps the real file mtime, warns on malformed or evidence-free `Done` rows, and nudges on `Stop` if a worker was dispatched without updating `BOARD.md`.
4. **Program-of-boards `ROLLUP.md`** — for large projects with multiple parallel coordinator threads, child boards point to `- **Parent umbrella:** <path>` and `auto_snapshot.py` maintains a read-only `ROLLUP.md` summary table on the umbrella board.

## Layout

```text
coord-hybrid/
  bin/
    boards.py            # Resolve/list boards by cwd or slug (zero paths to remember)
    snapshot.py          # Board -> HANDOFF.md generator (stdlib only)
    install.py           # Idempotent hook & SKILL.md installer (--dry-run default)
  hooks/
    coord_guard.py       # /coord lock, expiring unlocks, wake 12/15 nudges
    auto_snapshot.py     # Zero-token auto-snapshot, row checks, dispatch nudge, ROLLUP.md
  templates/
    BOARD.md             # Starter board template
  docs/
    ARCHITECTURE.md      # Multi-group program-of-boards pattern & trade-offs
  tests/
    test_coord.py        # Unit tests (stdlib unittest)
  SKILL.md               # Lean coordinator skill prompt
```

## Quick start

1. Run the test suite:
   ```bash
   python3 -B tests/test_coord.py -v
   ```
2. Preview the hook config (and optional `SKILL.md` install) for Claude Code or Codex (dry-run by default):
   ```bash
   python3 -B bin/install.py --harness claude --install-skill
   python3 -B bin/install.py --harness codex --install-skill
   ```
   Pass `--apply` to write the entries into `~/.claude/settings.json` or `~/.codex/hooks.json` (creates a timestamped backup first). On Codex, approve the added hook entries under `[hooks.state]` (`trusted_hash`) in `~/.codex/config.toml` so Codex actually executes them.
3. Create a board outside git:
   ```bash
   mkdir -p ~/.local/share/coord/boards/my-project
   cp templates/BOARD.md ~/.local/share/coord/boards/my-project/BOARD.md
   ```
4. Start or resume with zero paths to remember:
   - Run **`/coord`** inside the project folder — it matches the board from `- **Repo(s):**` via `bin/boards.py --cwd .` (or prints a numbered list if 0 or >1 match).
   - Run **`/coord <name>`** to jump straight to a specific board.
   - Run **`/handoff`** inside a warm `/coord` chat to refresh `HANDOFF.md`, check for running workers, and print the short `/coord <slug>` line for the next chat.

## Non-hook fallback (all models / manual edits)

To keep `HANDOFF.md` and `ROLLUP.md` fresh across **every** harness (including models without Claude-style hooks), run `hooks/auto_snapshot.py --scan` on demand or trigger it from a macOS `launchd` `WatchPaths` / Linux `systemd` path unit watching `~/.local/share/coord/boards/`. Zero tokens, zero polling.

## Cost & requirements

- **Python 3.9+ stdlib only** (no `pip install`).
- **0 LLM tokens** on normal runs; only prints a short 1-line warning (~15 tokens) when a board row is broken, a `Done` job has no evidence, or a worker was dispatched without updating `BOARD.md`.
- Normal (non-`/coord`) chats skip the boards directory entirely (~1 ms exit).

## License

MIT — see [LICENSE](LICENSE).
