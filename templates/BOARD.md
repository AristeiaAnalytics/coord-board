# BOARD — <initiative name>

<!-- Store OUTSIDE tracked git branches: ~/.local/share/coord/boards/<slug>/BOARD.md -->

- **Repo(s):** <path or "none (non-code)">
- **Coordinator thread:** <thread link or id>
- **Mode:** supervised
- **Authorised envelope:** <not approved yet; after the Stage 0 `go`: approved waves/scope + date>
- **Model routing:** Cheap = checks, Mid = builds/fixes, Strong = hard bugs/architecture; verifier from a different provider family than the builder
- **Updated:** <YYYY-MM-DD HH:MM AEST>
- **Desks:** 0/3
- **Checkpoint:** 0/10 dispatches; next check after 10 dispatches or 2h

## Goal

<One sentence: what outcome this initiative delivers.>

## Finish line

<Observable end state. Example: "Feature merged, tests pass, independent verifier confirms flow, ready for owner review.">

## Constraints and real gates

- Workers own only the paths / worktrees listed for their job.
- Real gates needing the owner: live deploy/publish, extra spend, external emails/messages, irreversible deletes, schema/data migrations, new unapproved phase.
- <Add any person/ownership boundaries, e.g. "Do not touch tools/ceo-command-centre/.">

## External / non-git state

<!-- Optional: cloud deploys, secrets/env vars, external consoles, email holds, or "None". -->

- None.

## Jobs

Status is one of: `Todo`, `Doing`, `Review`, `Blocked`, `Done`.
`Done` means independently verified with evidence. Only the coordinator edits this board.
Keep this heading and all 8 columns exactly as they are; `snapshot.py` parses them.

| ID | Job | Owner thread | Status | Paths / worktree | Finish test | Evidence | Next |
|---|---|---|---|---|---|---|---|
| J1 | <verb + outcome> | — | Todo | <paths or wt-name> | <check written before dispatch> | — | Dispatch |

## Blocked / decisions needed

- None.

## Log

<!-- Newest first. Keep only the last 15 lines; snapshots preserve recent context. -->
- <YYYY-MM-DD HH:MM> Board created. Coordinator: <thread id>.
