#!/usr/bin/env python3
"""Unit tests for coord-hybrid (snapshot, auto_snapshot, coord_guard, install)."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


snapshot = load_module("snapshot", ROOT / "bin" / "snapshot.py")
install = load_module("install", ROOT / "bin" / "install.py")
boards_mod = load_module("boards", ROOT / "bin" / "boards.py")


class SnapshotTests(unittest.TestCase):
    def test_parses_pipe_in_backticks_and_dashes_without_dropping_rows(self):
        board = """# BOARD — test
## Goal
Verify safe markdown row parsing.

## Finish line
All rows appear in handoff.

## Jobs
| ID | Job | Owner thread | Status | Paths / worktree | Finish test | Evidence | Next |
|---|---|---|---|---|---|---|---|
| J1 | Count matches --- safely | w1 | Doing | `src/a.py` | Run `rg foo | wc -l` == 3 | — | Wait |
| J2 | Handle escaped pipe | w2 | Review | `src/b.py` | Check `a\\|b` | commit `abc1234` | Verify |

## Log
- 2026-12-23 Board created.
"""
        sections = snapshot.parse_sections(board)
        jobs, parse_warnings = snapshot.parse_jobs(sections["Jobs"])
        self.assertEqual(parse_warnings, [])
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["finish_test"], "Run `rg foo | wc -l` == 3")
        self.assertEqual(jobs[1]["finish_test"], "Check `a|b`")

    def test_warns_on_malformed_row(self):
        board = """## Jobs
| ID | Job | Owner | Status | Paths | Finish | Evidence | Next |
|---|---|---|---|---|---|---|---|
| J1 | Only four cols | w1 | Doing |
"""
        jobs, warnings = snapshot.parse_jobs(snapshot.parse_sections(board)["Jobs"])
        self.assertEqual(jobs, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("malformed job row", warnings[0])

    def test_done_free_text_evidence_warns(self):
        board = """## Goal
Test.

## Finish line
Done.

## Jobs
| ID | Job | Owner thread | Status | Paths / worktree | Finish test | Evidence | Next |
|---|---|---|---|---|---|---|---|
| J1 | Build x | w1 | Done | a.py | Passes | looks good | — |
| J2 | Build y | w1 | Done | b.py | Passes | Verified by reviewer on abc1234 | — |

## Log
- 2026-12-24 Started.
"""
        sections = snapshot.parse_sections(board)
        jobs, parse_warnings = snapshot.parse_jobs(sections["Jobs"])
        warnings = snapshot.validate(sections, jobs, parse_warnings)
        self.assertTrue(any("J1: completeness lint" in w for w in warnings))
        self.assertFalse(any("J2:" in w for w in warnings))

    def test_git_status_failure_reports_unknown_not_clean(self):
        orig_git = snapshot.git
        try:
            def fake_git(repo, *args):
                if args[:2] == ("worktree", "list"):
                    return f"worktree {repo}\nHEAD 1234567890abcdef\nbranch refs/heads/main\n"
                if args[:2] == ("status", "--porcelain"):
                    return None
                return "main"
            snapshot.git = fake_git
            lines = snapshot.git_state(["/tmp/fake-repo"])
            joined = "\n".join(lines)
            self.assertIn("dirty: unknown", joined)
            self.assertNotIn("dirty: 0", joined)
        finally:
            snapshot.git = orig_git

    def test_non_code_board_skips_git_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            board_path = Path(td) / "BOARD.md"
            out_path = Path(td) / "HANDOFF.md"
            board_path.write_text(
                """# BOARD — research
## Goal
Test non-git board.

## Finish line
Clean handoff written.

## Jobs
| ID | Job | Owner thread | Status | Paths / worktree | Finish test | Evidence | Next |
|---|---|---|---|---|---|---|---|
| J1 | Draft memo | w1 | Doing | notes/memo.md | Memo reviewed | — | Finish draft |

## Log
- 2026-12-23 Started.
""",
                encoding="utf-8",
            )
            rc = snapshot.main(["--board", str(board_path), "--out", str(out_path)])
            self.assertEqual(rc, 0)
            text = out_path.read_text(encoding="utf-8")
            self.assertIn("Git: omitted (non-code board).", text)
            self.assertIn("J1: Draft memo", text)

    def test_reports_multiple_git_worktrees_and_auto_detects_repo(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            wt = Path(td) / "wt-feature"
            repo.mkdir()
            subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "add", "-b", "feat/x", str(wt)],
                check=True,
                capture_output=True,
            )
            (wt / "dirty.txt").write_text("wip\n", encoding="utf-8")

            board_path = Path(td) / "BOARD.md"
            out_path = Path(td) / "HANDOFF.md"
            board_path.write_text(
                f"""# BOARD — auto
- **Repo(s):** {repo} (main at abc123; notes)

## Goal
Auto repo detect.

## Finish line
All worktrees listed.

## Jobs
| ID | Job | Owner thread | Status | Paths / worktree | Finish test | Evidence | Next |
|---|---|---|---|---|---|---|---|
| J1 | Build | w1 | Doing | README.md | Passes | — | Keep going |

## Log
- 2026-12-24 Started.
""",
                encoding="utf-8",
            )
            rc = snapshot.main(["--board", str(board_path), "--out", str(out_path)])
            self.assertEqual(rc, 0)
            text = out_path.read_text(encoding="utf-8")
            self.assertIn("2 worktree(s)", text)
            self.assertIn("feat/x", text)
            self.assertIn("dirty.txt", text)
            self.assertIn("- Board modified:", text)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["COORD_GUARD_DIR"] = self.tmp.name
        self.guard = load_module("coord_guard", ROOT / "hooks" / "coord_guard.py")

    def tearDown(self):
        os.environ.pop("COORD_GUARD_DIR", None)
        self.tmp.cleanup()

    def test_solo_chat_never_blocked(self):
        res = self.guard.handle(
            "claude",
            {
                "session_id": "solo-1",
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "/tmp/app.py"},
            },
        )
        self.assertIsNone(res)

    def test_expiring_unlock_logs_and_auto_relocks(self):
        t0 = 1_700_000_000
        self.guard.handle(
            "claude",
            {"session_id": "c1", "hook_event_name": "UserPromptSubmit", "prompt": "/coord build x"},
            now=t0,
        )
        denied = self.guard.handle(
            "claude",
            {
                "session_id": "c1",
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "/tmp/project/app.py"},
            },
            now=t0 + 10,
        )
        self.assertIsNotNone(denied)

        msg = self.guard.handle(
            "claude",
            {
                "session_id": "c1",
                "hook_event_name": "UserPromptSubmit",
                "prompt": "coord unlock 30m: tweak error copy",
            },
            now=t0 + 20,
        )
        self.assertIn("30m", msg["hookSpecificOutput"]["additionalContext"])

        allowed = self.guard.handle(
            "claude",
            {
                "session_id": "c1",
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "/tmp/project/app.py"},
            },
            now=t0 + 60,
        )
        self.assertIsNone(allowed)

        relocked = self.guard.handle(
            "claude",
            {
                "session_id": "c1",
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "/tmp/project/app.py"},
            },
            now=t0 + 20 + 1801,
        )
        self.assertIsNotNone(relocked)
        log = Path(self.tmp.name) / "unlocks.log"
        entry = json.loads(log.read_text(encoding="utf-8").strip())
        self.assertEqual(entry["reason"], "tweak error copy")
        self.assertEqual(entry["duration_seconds"], 1800)

    def test_wake_nudges_at_12_and_15(self):
        self.guard.handle(
            "claude",
            {"session_id": "w1", "hook_event_name": "UserPromptSubmit", "prompt": "/coord start"},
        )
        notes = []
        for i in range(15):
            r = self.guard.handle(
                "claude",
                {"session_id": "w1", "hook_event_name": "UserPromptSubmit", "prompt": f"update {i+1}"},
            )
            notes.append(r["hookSpecificOutput"]["additionalContext"] if r else "")
        self.assertEqual(notes[10], "")
        self.assertIn("Snapshot due (wake 12)", notes[11])
        self.assertIn("Context heavy (wake 15)", notes[14])

    def test_antigravity_explicit_allow_preserved(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "hooks" / "coord_guard.py"), "antigravity"],
            input=json.dumps({"conversationId": "ag1", "toolCall": {"name": "read_file", "args": {}}}),
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(json.loads(proc.stdout.strip()), {"decision": "allow"})

    def test_coord_hybrid_start_and_immediate_relock(self):
        t0 = 1_700_000_000
        self.guard.handle(
            "claude",
            {"session_id": "h1", "hook_event_name": "UserPromptSubmit", "prompt": "/coord-hybrid start"},
            now=t0,
        )
        self.assertEqual(self.guard.effective_mode("h1", now=t0), "locked")
        self.guard.handle(
            "claude",
            {"session_id": "h1", "hook_event_name": "UserPromptSubmit", "prompt": "coord unlock 30m: typo"},
            now=t0 + 10,
        )
        self.assertEqual(self.guard.effective_mode("h1", now=t0 + 20), "unlocked")
        res = self.guard.handle(
            "claude",
            {"session_id": "h1", "hook_event_name": "UserPromptSubmit", "prompt": "coord lock"},
            now=t0 + 30,
        )
        self.assertEqual(self.guard.effective_mode("h1", now=t0 + 30), "locked")
        self.assertIn("re-locked", res["hookSpecificOutput"]["additionalContext"])

    def test_antigravity_long_prompt_not_double_counted(self):
        long_prompt = "/coord " + ("x" * 200)
        self.guard.handle("antigravity", {"conversationId": "ag2", "lastUserInput": long_prompt})
        self.guard.handle("antigravity", {"conversationId": "ag2", "lastUserInput": long_prompt})
        self.assertEqual(self.guard.read_state("ag2", ".wakes"), "0")

    def test_corrupt_payload_emits_degraded_diagnostic(self):
        env = dict(os.environ)
        env["COORD_GUARD_DIR"] = self.tmp.name
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "hooks" / "coord_guard.py"), "claude"],
            input="{not-json",
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        payload = json.loads(proc.stdout.strip())
        self.assertIn("DEGRADED", payload["systemMessage"])
        self.assertTrue((Path(self.tmp.name) / "guard_errors.log").exists())

    def test_hands_on_and_delegate_only_aliases_and_audit_denial(self):
        t0 = 1_700_000_000
        self.guard.handle(
            "claude",
            {"session_id": "a1", "hook_event_name": "UserPromptSubmit", "prompt": "/coord-board start"},
            now=t0,
        )
        self.guard.write_state("a1", "/tmp/boards/mine/BOARD.md", ".board")
        deny_log = self.guard.handle(
            "claude",
            {
                "session_id": "a1",
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "/tmp/boards/mine/unlocks.log"},
            },
            now=t0 + 5,
        )
        self.assertIsNotNone(deny_log)
        deny_other = self.guard.handle(
            "claude",
            {
                "session_id": "a1",
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "/tmp/boards/other/BOARD.md"},
            },
            now=t0 + 6,
        )
        self.assertIsNotNone(deny_other)
        allow_own = self.guard.handle(
            "claude",
            {
                "session_id": "a1",
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "/tmp/boards/mine/BOARD.md"},
            },
            now=t0 + 7,
        )
        self.assertIsNone(allow_own)
        self.guard.handle(
            "claude",
            {"session_id": "a1", "hook_event_name": "UserPromptSubmit", "prompt": "coord hands-on 15m: typo"},
            now=t0 + 10,
        )
        self.assertEqual(self.guard.effective_mode("a1", now=t0 + 20), "unlocked")
        self.guard.handle(
            "claude",
            {"session_id": "a1", "hook_event_name": "UserPromptSubmit", "prompt": "coord delegate-only"},
            now=t0 + 30,
        )
        self.assertEqual(self.guard.effective_mode("a1", now=t0 + 30), "locked")


class AutoSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.guard_dir = Path(self.tmp.name) / "guard"
        self.boards_dir = Path(self.tmp.name) / "boards"
        self.guard_dir.mkdir()
        self.boards_dir.mkdir()
        os.environ["COORD_GUARD_DIR"] = str(self.guard_dir)
        os.environ["COORD_BOARDS_DIR"] = str(self.boards_dir)
        self.auto = load_module("auto_snapshot", ROOT / "hooks" / "auto_snapshot.py")

    def tearDown(self):
        os.environ.pop("COORD_GUARD_DIR", None)
        os.environ.pop("COORD_BOARDS_DIR", None)
        self.tmp.cleanup()

    def _write_board(self, slug, status="Doing", evidence="—", mtime=None):
        bdir = self.boards_dir / slug
        bdir.mkdir(exist_ok=True)
        bp = bdir / "BOARD.md"
        bp.write_text(
            f"""# BOARD — {slug}
## Goal
Test auto snapshot.

## Finish line
Handoff stays fresh.

## Jobs
| ID | Job | Owner thread | Status | Paths / worktree | Finish test | Evidence | Next |
|---|---|---|---|---|---|---|---|
| J1 | Task | w1 | {status} | a.py | Test passes | {evidence} | Do it |

## Log
- 2026-12-24 Created.
""",
            encoding="utf-8",
        )
        if mtime is not None:
            os.utime(bp, (mtime, mtime))
        return bp

    def test_skips_non_coord_session(self):
        self._write_board("demo")
        res = self.auto.handle_hook("claude", {"session_id": "solo-9", "hook_event_name": "Stop"})
        self.assertIsNone(res)
        self.assertFalse((self.boards_dir / "demo" / "HANDOFF.md").exists())

    def test_regenerates_only_when_board_is_newer_and_warns_on_missing_evidence(self):
        (self.guard_dir / "c1").write_text("locked", encoding="utf-8")
        bp = self._write_board("demo", status="Done", evidence="—", mtime=1_700_000_010)
        res = self.auto.handle_hook(
            "claude",
            {"session_id": "c1", "hook_event_name": "PostToolUse", "tool_name": "Edit"},
        )
        hp = bp.parent / "HANDOFF.md"
        self.assertTrue(hp.exists())
        self.assertIn("Done with no evidence", res["hookSpecificOutput"]["additionalContext"])

        updated, warnings, _ = self.auto.scan_boards(reason="check")
        self.assertEqual(updated, [])
        self.assertEqual(warnings, [])

    def test_bound_board_dispatch_reminder_not_silenced_by_other_board(self):
        (self.guard_dir / "c3").write_text("locked", encoding="utf-8")
        b1 = self._write_board("mine", mtime=1_700_000_100)
        self._write_board("other", mtime=1_700_000_300)
        self.auto.session_file("c3", ".board", harness="claude").write_text(str(b1), encoding="utf-8")
        self.auto.handle_hook(
            "claude",
            {"session_id": "c3", "hook_event_name": "PostToolUse", "tool_name": "mcp__t3-code__delegate_task"},
            now=1_700_000_200,
        )
        res = self.auto.handle_hook(
            "claude",
            {"session_id": "c3", "hook_event_name": "Stop"},
            now=1_700_000_310,
        )
        self.assertIn("Update BOARD.md", res["systemMessage"])

    def test_stop_nudges_when_dispatch_newer_than_board(self):
        (self.guard_dir / "c2").write_text("locked", encoding="utf-8")
        self._write_board("demo", mtime=1_700_000_100)
        self.auto.handle_hook(
            "claude",
            {"session_id": "c2", "hook_event_name": "PostToolUse", "tool_name": "mcp__t3-code__delegate_task"},
            now=1_700_000_200,
        )
        res = self.auto.handle_hook(
            "claude",
            {"session_id": "c2", "hook_event_name": "Stop"},
            now=1_700_000_210,
        )
        self.assertIn("Update BOARD.md", res["systemMessage"])

    def test_generates_rollup_for_umbrella_parent(self):
        parent = self._write_board("program", status="Doing", mtime=1_700_000_050)
        child1 = self.boards_dir / "grp-a"
        child1.mkdir()
        (child1 / "BOARD.md").write_text(
            f"""# BOARD — grp-a
- **Parent umbrella:** {parent}

## Goal
Group A.

## Finish line
Done.

## Jobs
| ID | Job | Owner thread | Status | Paths / worktree | Finish test | Evidence | Next |
|---|---|---|---|---|---|---|---|
| A1 | One | w1 | Done | a.py | Pass | ok | — |
| A2 | Two | w2 | Doing | b.py | Pass | — | Finish |

## Log
- 2026-12-24 Started.
""",
            encoding="utf-8",
        )
        updated, _, _ = self.auto.scan_boards(reason="test-rollup")
        rollup = parent.parent / "ROLLUP.md"
        self.assertTrue(rollup.exists())
        self.assertIn(str(rollup.resolve()), updated)
        self.assertIn("| grp-a | 1 | 0 | 0 | 0 | 1 |", rollup.read_text(encoding="utf-8"))

        updated2, _, _ = self.auto.scan_boards(reason="test-rollup-2")
        self.assertNotIn(str(rollup.resolve()), updated2)

        # Deleting child board must refresh ROLLUP.md (no ghost rows)
        (child1 / "BOARD.md").unlink()
        updated3, _, _ = self.auto.scan_boards(reason="test-rollup-deleted")
        self.assertIn(str(rollup.resolve()), updated3)
        self.assertIn("(no child boards)", rollup.read_text(encoding="utf-8"))
        self.assertNotIn("| grp-a |", rollup.read_text(encoding="utf-8"))


class InstallTests(unittest.TestCase):
    def test_merge_hooks_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "settings.json"
            target.write_text(json.dumps({"hooks": {}}), encoding="utf-8")
            entries = install.build_entries("claude")
            merged, added = install.merge_hooks(target, entries)
            self.assertEqual(added, 4)
            target.write_text(json.dumps(merged), encoding="utf-8")
            _, added_again = install.merge_hooks(target, entries)
            self.assertEqual(added_again, 0)

    def test_install_skill_copies_to_target_dir(self):
        with tempfile.TemporaryDirectory() as td:
            skills_dir = Path(td) / "skills" / "coord-hybrid"
            dest = install.install_skill("claude", skills_dir=str(skills_dir), apply=True)
            self.assertTrue(dest.exists())
            text = dest.read_text(encoding="utf-8")
            self.assertIn("coord-board", text)
            self.assertNotIn("<coord-hybrid>", text)
            self.assertIn(str(install.ROOT), text)


    def test_uninstall_and_doctor(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "settings.json"
            entries = install.build_entries("claude")
            merged, added = install.merge_hooks(target, entries)
            self.assertEqual(added, 4)
            install.atomic_write_json(target, merged)
            self.assertEqual(install.run_doctor("claude", target), 0)
            cleaned, removed = install.uninstall_hooks(target)
            self.assertEqual(removed, 4)
            install.atomic_write_json(target, cleaned)
            self.assertEqual(install.run_doctor("claude", target), 1)


class BoardsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.boards_dir = Path(self.tmp.name) / "boards"
        self.repo_a = Path(self.tmp.name) / "repo-a"
        self.repo_b = Path(self.tmp.name) / "repo-b"
        self.repo_a.mkdir(parents=True)
        self.repo_b.mkdir(parents=True)
        self.boards_dir.mkdir(parents=True)

        self._write_board("alpha", self.repo_a, "Doing")
        self._write_board("beta", self.repo_b, "Done")
        self._write_board("alpha-docs", self.repo_a, "Todo")

    def tearDown(self):
        self.tmp.cleanup()

    def _write_board(self, slug, repo, status):
        d = self.boards_dir / slug
        d.mkdir(parents=True, exist_ok=True)
        evidence = "ok" if status == "Done" else "—"
        (d / "BOARD.md").write_text(
            f"""# BOARD — {slug}
- **Repo(s):** {repo}

## Goal
Test.

## Finish line
Done.

## Jobs
| ID | Job | Owner thread | Status | Paths / worktree | Finish test | Evidence | Next |
|---|---|---|---|---|---|---|---|
| J1 | Work | w1 | {status} | a.py | Pass | {evidence} | Go |

## Log
- 2026-12-24 Created.
""",
            encoding="utf-8",
        )

    def test_match_by_cwd_and_name(self):
        items = boards_mod.list_boards(self.boards_dir)
        self.assertEqual(len(items), 3)

        sub = self.repo_b / "src"
        sub.mkdir()
        matches_b = boards_mod.match_by_cwd(sub, items)
        self.assertEqual([m["slug"] for m in matches_b], ["beta"])

        matches_a = boards_mod.match_by_cwd(self.repo_a, items)
        self.assertEqual([m["slug"] for m in matches_a], ["alpha", "alpha-docs"])

        exact = boards_mod.match_by_name("alpha", items)
        self.assertEqual([m["slug"] for m in exact], ["alpha"])

        partial = boards_mod.match_by_name("docs", items)
        self.assertEqual([m["slug"] for m in partial], ["alpha-docs"])

    def test_match_by_cwd_finds_sibling_git_worktree(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "main-repo"
            wt = Path(td) / "wt-sibling"
            repo.mkdir()
            subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "add", "-b", "feat/wt", str(wt)],
                check=True,
                capture_output=True,
            )
            self._write_board("wt-board", repo, "Doing")
            items = boards_mod.list_boards(self.boards_dir)
            matches = boards_mod.match_by_cwd(wt, items)
            self.assertEqual([m["slug"] for m in matches], ["wt-board"])


if __name__ == "__main__":
    unittest.main()
