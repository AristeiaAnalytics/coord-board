---
name: coord-board
description: "Stepped-down coordination with a Stage 0 Mind Map, Lead boards, cross-provider Workers and Verifiers, interactive owner gates, and clean wave breaks."
---

# coord-board

## Roles

A project groups initiatives. Each initiative has one master board. Lead threads run workstreams beneath it and dispatch Workers and independent Verifiers. Lead subboards are optional.

The **owner** approves the Stage 0 Mind Map and answers real gates through the host's interactive input prompts.

1. **Coordinator** owns the top thread, master `BOARD.md` and `MINDMAP.html`. Keep context lean and route work. For two or more distinct workstreams, launch one persistent **Lead** thread per workstream with `t3_thread_launch` (or the host equivalent). Route ticket-level builds and extended design Q&A to the Lead. Direct `delegate_task` calls are only for Stage 0 recon or a single workstream; once recon turns into 2+ workstreams (even after a mid-thread model switch), step up to Lead threads first.
2. **Lead** owns a workstream end to end and is the sole writer of its subboard if it has one. Dispatch disposable Workers and independent Verifiers, run fix loops within the approved scope, rotate at about 140k tokens, and send the Coordinator short milestone summaries with status, evidence and next action.
3. **Worker** builds or fixes one job. **Verifier** independently checks its finish test. Use disposable cross-provider `delegate_task` jobs in isolated worktrees, with logs on disk and receipts of at most 10 lines.

The Coordinator and Leads dispatch and review evidence. Route implementation, heavy tests, commits and deploys through Workers within the approved scope.

**Read-only checks are allowed.** Reading files, searching code (`rg`), checking `git status` / `git diff` / `git worktree list`, reading logs, and running `bin/snapshot.py` or `bin/boards.py` do not require dispatching a worker. Keep checks quick and targeted so your context window stays small.

## 1. Starting and resuming (zero paths to remember)

- **`/coord`** (no name): run `python3 -B <coord-board>/bin/boards.py --cwd .` to match the board for the current folder automatically. If 1 matches, read its `BOARD.md` and `HANDOFF.md` and carry on. If none match or several match, use an interactive input prompt to request a board or let the owner select one.
- **`/coord <name>`**: run `python3 -B <coord-board>/bin/boards.py --name <name>` to jump straight to that board.
- **Project discovery.** With the optional external `projects.json` beside the boards directory, use `bin/boards.py --projects` for all projects, including empty ones, and `--project SLUG` for visible boards and their purposes. The most specific project root wins, including in linked worktrees. Without a registry, use the existing Repo(s) and slug lookup. Check unclassified boards before creating a new one. Parked and history boards require `--include-inactive` even by exact name. Discovery grants no approval to resume.
- **Automatic classification.** With the `auto-classify` marker beside the registry, a clear project root or current parent registers new boards on discovery. Use `bin/boards.py --review` to see ambiguous assignments, completed queues and 30-day inactivity. Ask the owner to resolve uncertain assignments. Retirement and parking require a manual decision. A review flag never authorises work or retirement.
- **Lead without a subboard.** For handoff or rotation, send the Coordinator the workstream status, evidence, blockers and next action. Only the Coordinator updates the master board and its handoff.
- **`/handoff`** (board writer in a warm `/coord` chat): skip writing a long transcript summary. Update `BOARD.md`, run `bin/snapshot.py`, check whether any workers still report to this thread (if yes, let them finish first, or compact per section 10), and print the exact short resume line (`/coord <slug>`).
- **Cold restart** (chat crashed or went idle overnight): do not wake the old chat. Open a fresh thread, run `/coord` (or `/coord <slug>`), verify live workers and `git status -sb` first so nothing is double-launched, then carry on.

## 2. One writer per board (outside git branches)

Keep the single source of truth at:
`~/.local/share/coord/boards/<slug>/BOARD.md`

- Keep one master board per initiative. Add a Lead subboard only when a workstream needs separate tracking.
- Only the Coordinator edits the master board. A Lead without a subboard reports job changes and receipts to the Coordinator for recording. Workers and Verifiers return receipts to their dispatcher.
- In the master board, list optional subboards under `## Lead boards` or `## Groups` with a `Board path` or `Board slug` column. Use a sibling board slug or a path relative to the master board directory. Refresh the master Mind Map when Leads hit milestones and at handoff or rotation.
- Statuses: `Todo`, `Doing`, `Review`, `Blocked`, `Done`.
- Keep the `## Jobs` heading and its exact 8 columns: `ID | Job | Owner thread | Status | Paths / worktree | Finish test | Evidence | Next`. Never rename it (e.g. to `## Rows`) or drop columns, or `snapshot.py` parses 0 jobs.
- `Done` means an independent Verifier checked the finish test and recorded evidence.
- Keep only the last **15 lines** under `## Log`. Put live non-git state (cloud deploys, external consoles, email holds) under `## External / non-git state`.
- Never place the live board inside a tracked git branch where worker worktrees or branch switches will diverge.

## 3. Stage 0: Plan Gate (before a new initiative or unapproved phase)

1. **Recon, zero edits.** The Coordinator uses targeted read-only checks or cheap, fast Workers to learn the real state first.
2. **Show the Execution Plan in chat as a top-down mind map / vision board.** Render it as HTML if the host supports it, else draw the same tree in text. Never tell the owner to go and read an `.md` file. Lay it out from top to bottom:
   - **Top node:** the **Goal** and **Finish Line**
   - **Parallel workstream branches** underneath, side by side. Each shows its own goal, assigned **Worker and independent Verifier models**, phases of work and **Finish Test**. Draw links where one branch waits on another.
   - **Bottom node:** the branches converge into **integration / finish** and the **Real Gates** that still need the owner. Note that waves may rotate into fresh threads.
   Once the jobs are on the board, build this map at zero tokens instead of drawing it by hand. It writes an interactive `MINDMAP.html` beside `BOARD.md`; show that page in chat, and mention any links between branches yourself:
   ```bash
   python3 -B <coord-board>/bin/mindmap.py --board <board> --rollup
   ```
   The map includes Lead boards listed in the master table. `--rollup` also finds sibling boards with a matching `Parent umbrella` header.
3. **Wait for one owner approval** through the interactive input prompt (`go`, or requested changes). Dispatch no Workers to build before approval.

That approval defines the **Authorised Envelope**. Record it on the master board's `Authorised envelope` line and pass each Lead its approved slice. The Coordinator and Leads run waves within the approved scope. Return to the owner for real gates and unapproved scope (section 4).

## 4. Routine work vs real gates

Inside the Authorised Envelope, **keep going automatically** on routine steps:
- dispatching ready jobs and independent checks
- worker fixes, rebases, doc updates, snapshots, and wave rotation

**Stop and ask the owner only for real gates:**
- live deploys or publishing
- spending beyond existing subscriptions
- sending live emails, messages, or posts
- irreversible deletes or destructive data changes
- starting a new unapproved phase / scope change
- hitting a real `BLOCKED` collision, `QUOTA` limit, or `UNATTENDED_CAP`

**Interactive Question Gate.** The Coordinator or Lead that hits a real gate or needs an owner decision must open the host's interactive question input on that thread (e.g. `ask_question`). Give the decision, your recommendation and what is paused. Offer clickable choices when appropriate and accept a written answer. Keep dependent work paused until the owner answers.

## 5. Dispatch rules and worker receipts

Before dispatching any job, confirm the board row has:
- a concrete **finish test** written *before* dispatch
- disjoint **paths or git worktree** so parallel workers never edit the same files
- a named **model / provider** (recorded with the **owner thread** once launched)
- **Lead check (master boards / 2+ workstreams):** if this belongs to one of 2+ distinct workstreams, dispatch it through a persistent Lead thread (`t3_thread_launch` / `t3_thread_send`), not a direct `delegate_task` from the Coordinator.

Tell every Worker and Verifier to write bulky logs, diffs and test dumps to disk (e.g. `receipts/<ID>.log`) and return **10 lines max**:

```text
Job: <ID> (<short title>)
Status: Built | Verified | Blocked
Changed: <files or "none">
Commit: <short SHA + branch, or "none">
Tests: <summary + path to full log>
Risks: <real risks or "none">
Next: <independent verify / fix / ready>
```

Keep large raw logs on disk. Read the receipt and inspect the log selectively if something fails or looks contradictory.

## 6. Cross-provider routing

- **Discover once.** The Coordinator or Lead calls the host's capability discovery (e.g. `orchestrator_capabilities`) once per thread before the first dispatch. Use the listed models.
- **Dispatch board jobs across providers.** Send builds, fixes, verifications and multi-file audits through `delegate_task`, with an isolated worktree for each Worker and Verifier. Reserve native subagents for quick read-only checks.
- **Host dispatch gates.** Include any dispatch header the host requires.

| Tier | Use for |
|---|---|
| **Cheap** | inventory, file, log, and lint checks |
| **Mid** | standard builds and fixes |
| **Strong** | hard bugs, architecture, cutovers, tricky reviews |

**Worker and Verifier subagents.** By default, they do their own job and spawn nothing. A brief may explicitly authorise 2-3 read-only helpers at most. Parallel code changes belong in separate, disjoint rows on `BOARD.md`.

## 7. Independent verification

Workers stop at `Built` (`Review` on the board). Assign an independent Verifier to check the work against the pre-written finish test.

**Worker and Verifier must come from different provider families whenever more than one is available.** If only one is available, use a fresh thread and record that on the board.

Move a job to `Done` only with evidence (commit SHA, command/check result, receipt or artifact path).

## 8. Retries

Keep retry judgement simple:
- Transient network/tool glitch: retry up to 2 times with the same scope.
- Real code/test failure: one targeted correction dispatch using the specific error evidence.
- Still failing or unknown external side effect: mark `Blocked`, preserve evidence, and do not blindly rerun.

## 9. Clear limit labels (no conflation)

Always name which exact limit fired:
- **`DESK_FULL`**: concurrent worker slots are full (typically 3-4). Wait for one worker to finish. Do not spin up a new folder.
- **`CHECKPOINT`**: supervised check-in reached (2 hours). It is a status check, never a rotation trigger. Share a brief status (Done / Review / Doing / Blocked). Inside the Authorised Envelope, carry on; otherwise ask whether to keep going, adjust, or pause.
- **`QUOTA`**: real provider/subscription limit hit. Report which account/model hit it and when it resets, or use an approved fallback.
- **`UNATTENDED_CAP`**: hard launch/time cap for explicitly unattended overnight runs only. Stop cleanly and write `HANDOFF.md`.

## 10. Context window and clean wave rotation

**Wave Break for Codex and other Stop-hook harnesses.** End the turn cleanly after dispatching a wave or recording its receipts so `Stop` hooks can run auto-snapshot and auto-handoff between waves. Resume on the next completion or wake. Never chain hour-long waits across waves. Codex requires `trusted_hash` approval under `[hooks.state]` in `~/.codex/config.toml` for each hook entry before it executes.

1. **Keep context lean.** Use at most 10 lines per receipt, keep raw logs on disk and avoid polling loops.
2. **Snapshot between waves.** Have the board writer run `bin/snapshot.py` before the next batch so real state lives on disk, not only in chat memory.
3. **Coordinator and Lead rotation** depends only on context size. Warn at about 110k tokens and rotate at about 140k. Wake and dispatch counts never trigger rotation. A Lead without a subboard drains its wave and reports its handoff to the Coordinator. The Coordinator records it and gives the replacement Lead its workstream, evidence, next action and approved scope. The replacement continues reporting to the Coordinator without taking board ownership.

   Board writers rotate as follows.
   - Stop dispatching new jobs. Let the active wave finish and record its receipts on `BOARD.md`.
   - Archive older `Done` rows to `ARCHIVE.md` and refresh `HANDOFF.md` with `--archive-done` (section 12).
   - The Coordinator refreshes the master Mind Map. A Lead sends its milestone or handoff summary to the Coordinator.
   - Launch a fresh replacement thread (e.g. `t3_thread_launch`). Give it `/coord <slug>`, its role, a pointer to `HANDOFF.md` and the current Authorised Envelope.
   - End the outgoing thread's work once the replacement starts. Keep one live writer per board. If the host cannot launch threads, print the `/coord <slug>` line for the owner.
4. **Compact only** if active workers still depend on this thread as a relay. Have the board writer snapshot first, then rotate at the next clean break.

## 11. Guard and expiring unlocks

The coordinator guard blocks product edits, test runners, commits, pushes and deploys in locked `/coord` chats. Normal solo chats in the same repo stay unlocked.

If the owner wants this coordinator to make one tiny direct change, they type:
`coord hands-on 30m: <reason>` (alias: `coord unlock 30m: <reason>`)

The hook logs the override to `~/.local/share/coord/guard/unlocks.log` (`0600`) and automatically re-locks when the timer expires, on the next `/coord` message, or immediately on `coord delegate-only` (alias: `coord lock`).

## 12. Snapshot and archive

Run:
```bash
python3 -B <coord-board>/bin/snapshot.py \
  --board ~/.local/share/coord/boards/<slug>/BOARD.md \
  --out ~/.local/share/coord/boards/<slug>/HANDOFF.md \
  --reason "<why>"
```
Repositories listed in `- **Repo(s):**` inside `BOARD.md` are auto-detected (or pass `--repo <path>` explicitly). Omit for pure non-code boards.

Between waves, move older `Done` rows into the sibling `ARCHIVE.md` so the board stays lean (this also refreshes `HANDOFF.md`). `--keep-done N` keeps the last N `Done` rows in board order, not by completion time (default 3). Older `Done` rows without both an artifact/revision reference and review evidence stay on `BOARD.md`; fix their evidence rather than moving them by hand:
```bash
python3 -B <coord-board>/bin/snapshot.py --board ~/.local/share/coord/boards/<slug>/BOARD.md --archive-done
```
