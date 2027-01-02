#!/usr/bin/env python3
"""Unit tests for coord-hybrid (snapshot, mindmap, auto_snapshot, coord_guard, install)."""

import importlib.util
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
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
mindmap = load_module("mindmap", ROOT / "bin" / "mindmap.py")


def run_script(script, *args, payload=None, env=None, check=True):
    return subprocess.run(
        [sys.executable, "-B", str(ROOT / script), *map(str, args)],
        input=json.dumps(payload), capture_output=True, text=True, env=env, check=check,
    )


def done_row(n):
    return f"| D{n} | Check a\\|b | worker | Done | a.py | Run `a | b` | verified in {n}.log | — |\n"


class SnapshotTests(unittest.TestCase):
    def test_archive_keeps_last_three_and_appends_without_touching_other_sections(self):
        with tempfile.TemporaryDirectory() as td:
            board = Path(td) / "BOARD.md"
            archive = board.with_name("ARCHIVE.md")
            header = "## Goal\nShip\n## Finish line\nPass\n## Jobs\n\n" + snapshot.JOB_HEADER + "\n|" + "---|" * 8 + "\n"
            active = "| T | Write | — | Todo | a | Pass | — | Dispatch |\n"
            tail = "\n## Log\n- Keep this example\n" + done_row(42)
            text = header + done_row(1) + active + "".join(map(done_row, range(2, 6))) + tail
            board.write_bytes(text.replace("\n", "\r\n").encode())
            args = ["--board", board, "--archive-done"]
            run_script("bin/snapshot.py", *args, "--check")
            self.assertFalse(archive.exists())
            run_script("bin/snapshot.py", *args)
            expected = header + active + "".join(map(done_row, range(3, 6))) + tail
            self.assertEqual(board.read_bytes(), expected.replace("\n", "\r\n").encode())
            archived = archive.read_text()
            self.assertTrue(archived.startswith("# ARCHIVE\n\n## Done jobs\n\n" + snapshot.JOB_HEADER))
            self.assertTrue(archived.endswith(done_row(1) + done_row(2)))
            self.assertNotIn("D1 ", board.with_name("HANDOFF.md").read_text())
            run_script("bin/snapshot.py", *args)
            self.assertEqual(archive.read_text(), archived)
            archive.write_text(archived + "\n## Notes\nKeep\n")
            run_script("bin/snapshot.py", *args, "--keep-done", "1")
            self.assertEqual(archive.read_text(), archived + done_row(3) + done_row(4) + "\n## Notes\nKeep\n")
            self.assertEqual(board.read_text(), header + active + done_row(5) + tail)

    def test_archive_preserves_mode_and_jobs_after_blank_lines(self):
        with tempfile.TemporaryDirectory() as td:
            board = Path(td) / "BOARD.md"
            header = "## Goal\nShip\n## Finish line\nPass\n## Jobs\n" + snapshot.JOB_HEADER + "\n|" + "---|" * 8 + "\n"
            gap = "\n  \n"
            tail = "\n## Log\nKeep\n"
            board.write_text(header + done_row(1) + gap + done_row(2) + done_row(3) + tail)
            board.chmod(0o644)
            run_script("bin/snapshot.py", "--board", board, "--archive-done", "--keep-done", "1")
            self.assertEqual(board.stat().st_mode & 0o777, 0o644)
            self.assertEqual(board.read_text(), header + gap + done_row(3) + tail)
            self.assertTrue(board.with_name("ARCHIVE.md").read_text().endswith(done_row(1) + done_row(2)))

    def test_archive_zero_keep_skips_unverified_and_recovers_after_interrupted_replace(self):
        with tempfile.TemporaryDirectory() as td:
            board = Path(td) / "BOARD.md"
            archive = board.with_name("ARCHIVE.md")
            unverified = done_row(2).replace("verified in 2.log", "pending")
            original = "## Jobs\n" + snapshot.JOB_HEADER + "\n|" + "---|" * 8 + "\n" + done_row(1) + unverified
            board.write_text(original)
            write = snapshot.atomic_write

            def interrupt(path, content, mode=None):
                if path == board:
                    raise OSError("interrupted")
                write(path, content, mode=mode)

            with mock.patch.object(snapshot, "atomic_write", interrupt), self.assertRaises(OSError):
                snapshot.archive_done(board, 0)
            self.assertEqual(board.read_text(), original)
            snapshot.archive_done(board, 0)
            self.assertEqual(archive.read_text().count(done_row(1)), 1)
            self.assertEqual(board.read_text(), original.replace(done_row(1), ""))

    def test_schema_drift_action_and_next_wave(self):
        for heading in ("Rows", "Tasks", "Jobs"):
            sections = snapshot.parse_sections(f"## {heading}\n| ID | Job |\n|---|---|\n| A | Work |")
            warnings = snapshot.validate(sections, *snapshot.parse_jobs(sections.get("Jobs", "")))
            self.assertIn("restore the standard 8-column ## Jobs table", " ".join(warnings))
        with tempfile.TemporaryDirectory() as td:
            board = Path(td) / "BOARD.md"
            board.write_text(
                "## Goal\nShip\n## Finish line\nPass\n## Jobs\n" + snapshot.JOB_HEADER + "\n|" + "---|" * 8 + "\n"
                "| A | Build | — | Todo | a | Pass | — | Dispatch |\n"
                "| B | Test | b | Review | b | Pass | test.log | Verify B |\n"
                "| C | Wait | c | Blocked | c | Pass | — | Unblock |\n" + done_row(1) + "## Log\n"
            )
            run_script("bin/snapshot.py", "--board", board)
            wave = snapshot.parse_sections(board.with_name("HANDOFF.md").read_text())["Next wave"]
            self.assertIn("Doing: 0 / Review: 1 / Blocked: 1 / Todo: 1 / Done: 1", wave)
            self.assertIn("Todo A: Dispatch", wave)
            self.assertIn("Review B: Verify B", wave)
            self.assertNotIn("Unblock", wave)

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


class MindmapTests(unittest.TestCase):
    HOSTILE = "</script><img src=x onerror=1>"

    def _board(self, rows="", title="Demo", goal="Ship it."):
        return (f"# BOARD — {title}\n\n- **Coordinator thread:** lead-1 (Model X)\n- **Mode:** supervised\n\n"
                f"## Goal\n\n{goal}\n\n## Finish line\n\nAll green.\n\n"
                "## Constraints and real gates\n\n- Own your paths.\n"
                "- Real gates needing the owner: `git push a, b`, extra spend (paid, or credits), and live deploys.\n\n"
                f"## Jobs\n\n{snapshot.JOB_HEADER}\n|{'---|' * 8}\n{rows}\n"
                "## Blocked / decisions needed\n\n- Pick a region.\n\n## Log\n- Created.\n")

    def _data(self, page):
        blocks = re.findall(r'<script type="application/json" id="board-data">(.*?)</script>', page, re.S)
        self.assertEqual(len(blocks), 1)
        return json.loads(blocks[0])

    def test_template_board_writes_default_output_and_leaves_board_alone(self):
        with tempfile.TemporaryDirectory() as td:
            board = Path(td) / "BOARD.md"
            source = (ROOT / "templates" / "BOARD.md").read_bytes()
            board.write_bytes(source)
            run_script("bin/mindmap.py", "--board", board)
            page = (Path(td) / "MINDMAP.html").read_text(encoding="utf-8")
            self.assertEqual(board.read_bytes(), source)
            self.assertEqual(sorted(p.name for p in Path(td).iterdir()), ["BOARD.md", "MINDMAP.html"])
            data = self._data(page)
            self.assertEqual(data["title"], "<initiative name>")
            self.assertEqual(len(data["jobs"]), 1)
            self.assertNotIn("<!--", json.dumps(data))
            bad = run_script("bin/mindmap.py", "--board", board, "--out", board, check=False)
            self.assertEqual(bad.returncode, 2)
            self.assertEqual(board.read_bytes(), source)
            self.assertEqual(run_script("bin/mindmap.py", "--board", Path(td) / "none.md", check=False).returncode, 2)

    def test_multi_job_board_maps_statuses_owners_leaves_and_gates(self):
        long = "Check " + "every last detail " * 30 + "END"
        statuses = ("Done", "Doing", "Review", "Blocked", "Todo", "Doing", "Todo")
        rows = "".join(
            f"| J{i} | Build part {i} | alpha m-1 (`t-{i}`); verified beta m-2 (`v-{i}`) | {s} | src/{i} | {long} | proof {i} | next {i} |\n"
            for i, s in enumerate(statuses))
        data = self._data(mindmap.render(self._board(rows))[0])
        self.assertEqual([j["status"] for j in data["jobs"]], list(statuses))
        self.assertEqual([j["colour"] for j in data["jobs"]], [1, 2, 3, 4, 5, 6, 1])
        self.assertEqual(data["jobs"][0]["kicker"], "J0 · DONE")
        self.assertEqual(data["jobs"][0]["pills"], ["Build: alpha m-1", "Verify: beta m-2"])
        for job in data["jobs"]:
            outcome = "Evidence" if job["status"] in ("Done", "Review") else "Next"
            self.assertEqual([leaf["title"] for leaf in job["leaves"]], ["Scope", "Finish Test", outcome])
            finish = job["leaves"][1]
            self.assertLessEqual(len(finish["sub"]), 78)
            self.assertTrue(finish["sub"].endswith("…"))
            self.assertEqual(finish["fields"], [["Finish test", long]])
        pills = data["root"]["pills"]
        self.assertIn("Coord: lead-1 (Model X)", pills)
        self.assertIn("1 Done · 2 Doing · 1 Review · 1 Blocked · 2 Todo", pills)
        self.assertTrue(any(p.startswith("3 real gates") for p in pills), pills)
        self.assertIn("1 blocked / to decide", pills)

    def test_stdout_prints_page_with_both_modes_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            board = Path(td) / "BOARD.md"
            board.write_text(self._board(done_row(1)), encoding="utf-8")
            page = run_script("bin/mindmap.py", "--board", board, "--stdout").stdout
            self.assertEqual([p.name for p in Path(td).iterdir()], ["BOARD.md"])
        self.assertTrue(page.startswith("<!doctype html>"))
        self.assertIn(">Radial</button>", page)
        self.assertIn(">List</button>", page)
        self.assertNotRegex(page, r"\d\s*[sld]?vh\b")
        self.assertNotRegex(page, r"(?<![-\w])height:\s*100%")
        self.assertNotRegex(page, r"(?m)^\s*(?:html|body)[^{]*\{[^}]*background")
        self.assertNotRegex(page, r"https?://(?!www\.w3\.org/2000/svg)")

    def test_board_text_cannot_break_out_of_the_page(self):
        bad = self.HOSTILE
        row = f"| {bad} | {bad} | {bad} | {bad} | {bad} | {bad} & @@TITLE@@ | {bad} | {bad} |\n"
        page = mindmap.render(self._board(row, title=bad + "@@DATA@@", goal=bad))[0]
        self.assertNotIn("<img", page)
        self.assertEqual(page.count("</script>"), 2)
        raw = {"x": bad + "&\u2028\u2029"}
        self.assertNotRegex(mindmap.safe_json(raw), "[<>&\u2028\u2029]")
        self.assertEqual(json.loads(mindmap.safe_json(raw)), raw)
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(sink, page)
        job = self._data(page)["jobs"][0]
        self.assertEqual(job["status"], "Other")
        self.assertIn(["Job", bad], job["fields"])
        self.assertIn("@@TITLE@@", dict(job["fields"])["Finish test"])

    def test_empty_missing_and_malformed_jobs_do_not_crash(self):
        for text, warned in ((self._board(), False), ("", True), ("# X\n## Goal\nY\n", True),
                             (self._board("| J1 | too | few |\n"), True)):
            page, data = mindmap.render(text)
            self.assertEqual(data["jobs"], [])
            self.assertEqual(bool(data["warnings"]), warned)
            self.assertIn("No jobs on this board yet", page)

    def _write_board(self, root, slug, text):
        board = Path(root) / slug / "BOARD.md"
        board.parent.mkdir()
        board.write_text(text, encoding="utf-8")
        return board

    def test_rolls_up_lead_board_slugs_and_group_paths(self):
        statuses = ("Todo", "Doing", "Doing", "Review", "Blocked", "Done")
        rows = "".join(
            f"| J{i} | Job {i} | Worker | {status} | src | Pass | verified in receipt.log | Check |\n"
            for i, status in enumerate(statuses)
        )
        with tempfile.TemporaryDirectory() as td:
            board = self._write_board(td, "master", self._board(done_row(1)) + """
## Lead boards

| Workstream | Board slug |
|---|---|
| Service | `service` |

## Groups

| Board path / slug | Group |
|---|---|
| [UI](../interface/BOARD.md) | UI |
""")
            service = self._board(rows, title="Service work").replace(
                "- **Mode:** supervised", "- **Updated:** 2026-12-27 09:00 UTC")
            child = self._write_board(td, "service", service)
            self._write_board(td, "interface", self._board(done_row(2), title="Interface work"))
            result = run_script("bin/mindmap.py", "--board", board, "--stdout")
            self.assertEqual(child.read_text(encoding="utf-8"), service)
            self.assertFalse(child.with_name("MINDMAP.html").exists())
            self.assertEqual(result.stderr, "")

        job, service, ui = self._data(result.stdout)["jobs"]
        self.assertEqual(job["id"], "job-0")
        self.assertEqual(service["title"], "Service work")
        self.assertEqual(service["status"], "Blocked")
        self.assertEqual(service["colour"], 5)
        self.assertEqual(service["pills"], ["2 Doing", "1 Review", "1 Blocked", "1 Todo", "1 Done"])
        self.assertEqual(service["sub"], "Last updated: 2026-12-27 09:00 UTC")
        self.assertEqual(ui["title"], "Interface work")
        self.assertEqual(ui["status"], "Done")
        self.assertEqual(ui["colour"], 2)
        self.assertEqual(ui["pills"], ["0 Doing", "0 Review", "0 Blocked", "0 Todo", "1 Done"])

    def test_trailing_slash_slug_resolves_to_sibling_board(self):
        with tempfile.TemporaryDirectory() as td:
            board = self._write_board(td, "master", self._board() + """
## Groups

| Group | Board |
|---|---|
| Vision | `lv-vision/` |
""")
            child = self._write_board(td, "lv-vision", self._board(title="Vision"))

            result = run_script("bin/mindmap.py", "--board", board, "--stdout")
            lead, = self._data(result.stdout)["jobs"]
            self.assertEqual(lead["title"], "Vision")
            self.assertEqual(dict(lead["fields"])["Board"], mindmap.short_path(str(child.resolve())))
            self.assertEqual(result.stderr, "")

    def test_rollup_deduplicates_group_references_and_backlinks(self):
        with tempfile.TemporaryDirectory() as td:
            board = self._write_board(td, "master", self._board() + """
## Groups

| Group | Board |
|---|---|
| Linked | linked/ |
| Same board | ../linked/BOARD.md |
""")
            linked = self._board(title="Linked").replace(
                "- **Mode:** supervised", f"- **Parent umbrella:** `{board.resolve()}`")
            self._write_board(td, "linked", linked)

            result = run_script("bin/mindmap.py", "--board", board, "--rollup", "--stdout")
            self.assertEqual([lead["title"] for lead in self._data(result.stdout)["jobs"]], ["Linked"])
            self.assertEqual(result.stderr, "")

    def test_ignores_unrelated_tables_in_lead_sections(self):
        for heading in ("Groups", "Lead boards"):
            with self.subTest(heading=heading), tempfile.TemporaryDirectory() as td:
                board = self._write_board(td, "master", self._board() + f"""
## {heading}

| Group | Board slug |
|---|---|
| Vision | vision |

| Component | Path |
|---|---|
| Web | src/web |
| Labels | Board slug |
| API | src/api |
""")
                self._write_board(td, "vision", self._board(title="Vision"))

                result = run_script("bin/mindmap.py", "--board", board, "--stdout")
                self.assertEqual([lead["title"] for lead in self._data(result.stdout)["jobs"]], ["Vision"])
                self.assertEqual(result.stderr, "")

    def test_rollup_flag_discovers_sibling_backlinks(self):
        with tempfile.TemporaryDirectory() as td:
            board = self._write_board(td, "master", self._board())
            linked = self._board(done_row(1), title="Linked").replace(
                "- **Mode:** supervised", f"- **Parent umbrella:** `{board}`")
            self._write_board(td, "linked", linked)
            self._write_board(td, "unrelated", self._board(title="Unrelated"))

            plain = run_script("bin/mindmap.py", "--board", board, "--stdout")
            rollup = run_script("bin/mindmap.py", "--board", board, "--rollup", "--stdout")
            self.assertEqual(self._data(plain.stdout)["jobs"], [])
            self.assertEqual([lead["title"] for lead in self._data(rollup.stdout)["jobs"]], ["Linked"])
            self.assertEqual(rollup.stderr, "")

    def test_missing_and_unreadable_lead_boards_warn_in_map_and_on_stderr(self):
        with tempfile.TemporaryDirectory() as td:
            board = self._write_board(td, "master", self._board() + """
## Groups

| Group | Board |
|---|---|
| Pending | missing |
| Invalid | invalid |
""")
            invalid = self._write_board(td, "invalid", "")
            invalid.write_bytes(b"\xff")
            result = run_script("bin/mindmap.py", "--board", board, "--rollup", "--stdout")
            data = self._data(result.stdout)
            self.assertEqual(len(data["warnings"]), 2)
            for lead, slug in zip(data["jobs"], ("missing", "invalid")):
                self.assertEqual(lead["title"], slug)
                self.assertEqual(lead["status"], "Other")
                self.assertEqual(lead["sub"], "Board unavailable")
                warning = dict(lead["fields"])["Board warnings"]
                self.assertIn("Cannot read Lead board", warning)
                self.assertIn(f"/{slug}/BOARD.md", warning)
                self.assertIn(warning, data["warnings"])
                self.assertIn(f"warning: {warning}", result.stderr)
            self.assertEqual(len(data["jobs"]), 2)
            self.assertFalse((Path(td) / "missing").exists())
            self.assertEqual(invalid.read_bytes(), b"\xff")

    def test_rollup_without_leads_preserves_single_board_output(self):
        source = self._board(done_row(1))
        with tempfile.TemporaryDirectory() as td:
            board = self._write_board(td, "master", source)
            plain = run_script("bin/mindmap.py", "--board", board, "--stdout")
            rollup = run_script("bin/mindmap.py", "--board", board, "--rollup", "--stdout")
        self.assertEqual(plain.stdout, mindmap.render(source)[0] + "\n")
        self.assertEqual(rollup.stdout, plain.stdout)
        self.assertEqual(rollup.stderr, "")

    def test_lead_titles_are_escaped_and_lead_boards_cannot_be_overwritten(self):
        title = self.HOSTILE + " & @@TITLE@@"
        with tempfile.TemporaryDirectory() as td:
            child_text = self._board(done_row(1), title=title)
            child = self._write_board(td, "lead", child_text)
            board = self._write_board(td, "master", self._board() + """
## Lead boards

| Board slug |
|---|
| lead |
""")
            page = run_script("bin/mindmap.py", "--board", board, "--stdout").stdout
            bad = run_script("bin/mindmap.py", "--board", board, "--out", child, check=False)
            self.assertEqual(bad.returncode, 2)
            self.assertIn("--out must differ from every Lead board", bad.stderr)
            self.assertEqual(child.read_text(encoding="utf-8"), child_text)
        self.assertNotIn("<img", page)
        self.assertEqual(page.count("</script>"), 2)
        self.assertEqual(self._data(page)["jobs"][0]["title"], title)

    def _rows(self, count, statuses=("Done", "Doing", "Review", "Blocked", "Todo", "Parked by owner", "Failed check")):
        return "".join(
            f"| J{i} | Build part {i} | alpha | {statuses[i % len(statuses)]} | src/{i} | Pass | checked abc1234 | Next |\n"
            for i in range(count))

    def _leads(self, *counts):
        return {Path(f"/boards/w{i}/BOARD.md"): (self._board(self._rows(n), title=f"Stream {i}"), "")
                for i, n in enumerate(counts)}

    @staticmethod
    def _trace(d):
        """Sample points along an absolute M/C/Q/H/V path."""
        tokens = d.split()
        x = y = 0.0
        points = []
        while tokens:
            command = tokens.pop(0)
            size = {"M": 2, "C": 6, "Q": 4, "H": 1, "V": 1}[command]
            n = [float(tokens.pop(0)) for _ in range(size)]
            if command == "M":
                x, y = n
                points.append((x, y))
                continue
            curve = {"H": [x, y, n[0], y], "V": [x, y, x, n[0]]}.get(command, [x, y, *n])
            curve = list(zip(curve[::2], curve[1::2]))
            for step in range(1, 41):
                level, t = curve, step / 40
                while len(level) > 1:
                    level = [(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t) for a, b in zip(level, level[1:])]
                points.append(level[0])
            x, y = curve[-1]
        return points

    def test_layout_places_every_node_without_overlaps_or_crossed_lines(self):
        unavailable = {Path("/boards/gone/BOARD.md"): ("", "Cannot read Lead board")}
        cases = {
            "0 jobs": (0, {}), "1 job": (1, {}), "5 jobs": (5, {}), "16 jobs": (16, {}), "60 jobs": (60, {}),
            "1 lead": (0, self._leads(4)), "empty lead": (0, self._leads(0)),
            "rollup": (16, {**self._leads(3, 8, 4, 7, 6, 5), **unavailable}),
            "uneven": (3, self._leads(0, 30, 1, 0, 12, 2, 9, 1, 1)),
        }
        for name, (count, leads) in cases.items():
            with self.subTest(name):
                data = mindmap.render(self._board(self._rows(count)), leads)[1]
                json.dumps(data["layout"], allow_nan=False)
                layout, boxes = data["layout"], data["layout"]["boxes"]
                expected = {"goal"} | {b["id"] for b in data["branches"]} | {n["id"] for n in data["jobs"]}
                expected |= {card["id"] for n in data["jobs"] for card in n.get("cards", [])}
                self.assertEqual(set(boxes), expected if data["branches"] else {"goal", "empty"})
                drawn = [card for b in data["branches"] for card in b["cards"]]
                self.assertEqual(len(drawn), len(set(drawn)))

                pills = {b["id"] for b in data["branches"]}
                # Cards include the status chip that straddles their top edge.
                solid = {k: (x, y - (9 if k in drawn else 0), x + w, y + h) for k, (x, y, w, h) in boxes.items()}
                for key, (x1, y1, x2, y2) in solid.items():
                    self.assertTrue(0 <= x1 and 0 <= y1 and x2 <= layout["w"] and y2 <= layout["h"], key)
                    for other, (a1, b1, a2, b2) in solid.items():
                        if key < other:
                            self.assertFalse(x1 < a2 and a1 < x2 and y1 < b2 and b1 < y2, (key, other))
                for edge in layout["edges"]:
                    self.assertRegex(edge["d"], r"^M(?: (?:[MCQHV]|-?\d+\.\d))+$")
                    points = self._trace(edge["d"])
                    hits = {k for k, (x, y, w, h) in boxes.items() for px, py in points
                            if x + 1 < px < x + w - 1 and y + 1 < py < y + h - 1}
                    if edge["kind"] == "twig":
                        self.assertLessEqual(hits, pills)  # a spine starts behind its own pill
                        self.assertLessEqual(len(hits), 1)
                    else:
                        self.assertEqual(hits, set())
                self.assertEqual(sum(e["kind"] != "twig" for e in layout["edges"]), len(pills))
                self.assertEqual(sum(e["kind"] == "twig" for e in layout["edges"]), len(drawn))

    def test_rolled_up_map_is_compact_landscape_and_balanced(self):
        layout = mindmap.render(self._board(self._rows(16)), self._leads(3, 8, 4, 7, 6, 5))[1]["layout"]
        self.assertGreater(layout["w"], layout["h"])
        # On-screen height once fitted to a 1440px wide window.
        self.assertLessEqual(layout["h"] * min(1, 1440 / layout["w"]), 950)
        x, _, w, _ = layout["boxes"]["goal"]
        self.assertLess(abs(x + w / 2 - layout["w"] / 2), layout["w"] * 0.15)

    def test_branches_group_own_jobs_and_summarise_leads(self):
        data = mindmap.render(self._board(self._rows(7)), self._leads(4, 0))[1]
        first, empty, *groups = data["branches"]
        self.assertEqual((first["id"], first["badge"], first["state"], first["progress"], first["tone"], first["trunk"]),
                         ("lead-0", "1", "Blocked", "1 of 4 done", "bad", "main"))
        self.assertEqual((empty["state"], empty["progress"], empty["trunk"]), ("Not started", "No jobs yet", "dashed"))
        self.assertEqual([g["title"] for g in groups],
                         ["Blocked", "Failed", "Being checked", "In progress", "Up next", "Parked", "Done"])
        self.assertEqual(data["root"]["progress"], "1 of 2 streams blocked")
        self.assertEqual(data["root"]["card"], "Ship it.")
        card = data["jobs"][-2]["cards"][0]
        self.assertEqual(dict(card["fields"])["Evidence"], "checked abc1234")
        self.assertEqual(mindmap.render(self._board(self._rows(7, ("Done",))))[1]["root"]["progress"], "7 of 7 jobs done")

    def test_chips_claim_a_pass_only_with_clean_review_evidence(self):
        for status, evidence, label in (
                ("Done", "verified in run.log", "Passed"), ("Done", "—", "Done"),
                ("Done", "independent check in run.log: FAIL, then parked", "Done"),
                ("Todo", "—", ""), ("Blocked", "—", "Blocked"), ("Review", "—", "Review"),
                ("Failed", "—", "Failed"), ("Parked (27 Dec)", "—", "Parked"), ("Waiting", "—", "Waiting")):
            with self.subTest(status=status, evidence=evidence):
                row = f"| J1 | Job | me | {status} | src | Pass | {evidence} | Next |\n"
                self.assertEqual(mindmap.render(self._board(row))[1]["jobs"][0]["chip"][0], label)

    def test_page_puts_board_text_in_the_dom_only_as_text_content(self):
        page = mindmap.render(self._board(self._rows(1), title="Secret plan"))[0]
        template = page.split('<script type="application/json"')[0]
        self.assertNotIn("Secret plan", template)
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "createTextNode", "el.title",
                     "setAttribute('aria-label', label)"):
            with self.subTest(sink):
                self.assertNotIn(sink, page)

    def test_negated_pass_evidence_is_never_passed(self):
        for evidence in ("did not pass", "not passed", "failed to pass", "didn't pass", "didn’t pass",
                         "does not yet pass", "never passed", "no tests passed", "cannot pass"):
            with self.subTest(evidence):
                row = f"| J1 | Job | me | Done | src | Pass | run.log: {evidence} | Next |\n"
                self.assertEqual(mindmap.render(self._board(row))[1]["jobs"][0]["chip"][0], "Done")

    def test_lead_with_a_failed_or_blocked_job_is_never_not_started(self):
        for status, label in (("Failed", "Failed"), ("Failed check", "Failed"), ("**Blocked**", "Blocked")):
            with self.subTest(status):
                data = mindmap.render(self._board(), self._leads_of(status, "Todo"))[1]
                self.assertEqual(data["branches"][0]["state"], label)
                self.assertEqual(data["jobs"][0]["status"], label)

    def _leads_of(self, *statuses):
        return {Path("/boards/w/BOARD.md"): (self._board(self._rows(len(statuses), statuses)), "")}


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["COORD_GUARD_DIR"] = self.tmp.name
        self.guard = load_module("coord_guard", ROOT / "hooks" / "coord_guard.py")

    def tearDown(self):
        os.environ.pop("COORD_GUARD_DIR", None)
        self.tmp.cleanup()

    def test_exact_lock_matching_and_check_session_cli(self):
        sid = "prefix:" + "s" * 60
        for harness in ("", "claude", "codex", "antigravity", "gemini"):
            lock = Path(self.guard.state_path(sid, harness=harness))
            lock.write_text("unlocked:1234567890")
            self.assertEqual(self.guard.find_session_lock(sid), lock)
            self.assertIsNone(self.guard.find_session_lock(sid + "different"))
            self.assertEqual(run_script("hooks/coord_guard.py", "--check-session", sid).stdout.strip(), str(lock))
            lock.unlink()
        legacy = Path(self.tmp.name) / "old-session"
        legacy.write_text("locked")
        self.assertEqual(self.guard.find_session_lock("old-session"), legacy)
        legacy.write_text("garbage")
        self.assertEqual(run_script("hooks/coord_guard.py", "--check-session", "old-session", check=False).returncode, 1)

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

    def test_wake_count_never_nudges(self):
        ev = {"session_id": "w1", "hook_event_name": "UserPromptSubmit", "prompt": "/coord start"}
        self.guard.handle("claude", ev)
        for i in range(30):
            self.assertIsNone(self.guard.handle("claude", {**ev, "prompt": f"update {i}"}))

    def test_antigravity_explicit_allow_preserved(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "hooks" / "coord_guard.py"), "antigravity"],
            input=json.dumps({"conversationId": "ag1", "toolCall": {"name": "read_file", "args": {}}}),
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(json.loads(proc.stdout.strip()), {"decision": "allow"})

    def test_antigravity_degraded_output_matches_event(self):
        for event in ("PreInvocation", "PreToolUse"):
            proc = subprocess.run(
                [sys.executable, "-B", str(ROOT / "hooks" / "coord_guard.py"), "antigravity"],
                input='{"hookEventName":"' + event + '",', capture_output=True, text=True, check=True,
                env=dict(os.environ, COORD_GUARD_DIR=self.tmp.name),
            )
            out = json.loads(proc.stdout)
            if event == "PreInvocation":
                diag = out["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertEqual(out, {"injectSteps": [{"systemMessage": {"systemMessage": diag}}]})
            else:
                diag = out["reason"]
                self.assertEqual(out, {"decision": "allow", "reason": diag})
            self.assertIn("DEGRADED", diag)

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
        self.assertEqual(self.guard.effective_mode("ag2"), "locked")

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

    def test_locked_dispatches_count_once_without_prompts(self):
        guard = load_module("coord_guard", ROOT / "hooks" / "coord_guard.py")
        for harness in ("claude", "codex", "gemini", "antigravity"):
            sid = "dispatch-" + harness
            lock = self.auto.session_file(sid, harness=harness)
            lock.write_text("locked")
            pre = {"session_id": sid, "hook_event_name": "BeforeTool" if harness == "gemini" else "PreToolUse",
                   "tool_name": "mcp__t3__delegate_task"}
            post = {**pre, "hook_event_name": "AfterTool" if harness == "gemini" else "PostToolUse"}
            if harness == "antigravity":
                pre = {"conversationId": sid, "rootConversationId": sid, "toolCall": {"name": "delegate_task"}}
                post = {**pre, "hookEventName": "PostToolUse"}
            for n in range(8):
                payload = {**pre, "tool_use_id": str(n), "toolCallId": str(n)}
                guard.handle(harness, payload)
                guard.handle(harness, payload)
                result = self.auto.handle_hook(harness, post)
                if harness == "antigravity":
                    self.assertEqual(result, {})
                    result = guard.handle(harness, {"conversationId": sid, "hookEventName": "PreInvocation"})
                if n < 7:
                    if harness == "antigravity" and (n + 1) % 3 == 0:
                        self.assertIn(f"Lead-thread check: {n + 1}", json.dumps(result))
                    else:
                        self.assertIsNone(result)
            self.assertNotIn("Context check", json.dumps(result))
            self.assertFalse(Path(str(lock) + ".wakes").exists())
            lock.write_text("unlocked:9999999999")
            guard.handle(harness, pre)
            self.assertEqual(Path(str(lock) + ".dispatches").read_text(), "8")

    def test_done_tip_only_over_eight_and_bound_to_current_board(self):
        lock = self.auto.session_file("ag", harness="antigravity")
        lock.write_text("locked")
        board = self._write_board("active")
        other = self._write_board("other")
        Path(str(lock) + ".board").write_text(str(board))
        for bp, count in ((board, 8), (other, 9)):
            bp.write_text(bp.read_text().replace("## Log", "".join(map(done_row, range(count))) + "\n## Log"))
        stop = {"conversationId": "ag", "hookEventName": "Stop"}
        pending = self.auto.session_file("ag", ".pending_msg", harness="antigravity")
        self.assertEqual(json.loads(run_script("hooks/auto_snapshot.py", "antigravity", payload=stop).stdout), {})
        self.assertFalse(pending.exists())
        board.write_text(board.read_text().replace("## Log", done_row(9) + "\n## Log"))
        post = {"conversationId": "ag", "hookEventName": "PostToolUse", "toolCall": {"name": "run_command"}}
        for payload in (stop, post):
            Path(str(lock) + ".nudged_done").unlink(missing_ok=True)
            result = json.loads(run_script("hooks/auto_snapshot.py", "antigravity", payload=payload).stdout)
            self.assertEqual(result, {})
            self.assertEqual(pending.stat().st_mode & 0o777, 0o600)
            msg = pending.read_text().strip()
            self.assertIn("Tip: 9 Done rows on active", msg)
            self.assertIn("--archive-done", msg)
            self.assertEqual(self._guard_event("ag", "PreToolUse", toolCall={"name": "read_file"}), {"decision": "allow"})
            self.assertEqual(self._guard_event("ag", "PreInvocation", rootConversationId="parent"), {})
            self.assertEqual(self._guard_event("ag", "PreInvocation"),
                             {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]})
            self.assertFalse(pending.exists())
            self.assertEqual(self._guard_event("ag", "PreInvocation"), {})
        self.assertIsNone(self.auto.handle_hook("antigravity", {**stop, "rootConversationId": "parent"}))

    def _tool_call(self, harness, sid):
        """One ordinary tool call; returns whatever text would reach the model."""
        if harness == "antigravity":
            payload = {"conversationId": sid, "hookEventName": "PostToolUse", "toolCall": {"name": "view_file"}}
            self.assertEqual(self.auto.handle_hook(harness, payload), {})
            return json.dumps(self._guard_event(sid, "PreInvocation"))
        event = "AfterTool" if harness == "gemini" else "PostToolUse"
        return json.dumps(self.auto.handle_hook(
            harness, {"session_id": sid, "hook_event_name": event, "tool_name": "Read"}))

    def _set_done(self, board, count):
        self._write_board(board.parent.name)
        board.write_text(board.read_text().replace("## Log", "".join(map(done_row, range(count))) + "\n## Log"))

    def test_dispatch_count_never_tips(self):
        for harness in ("claude", "codex", "gemini", "antigravity"):
            sid = "spam-" + harness
            lock = self.auto.session_file(sid, harness=harness)
            lock.write_text("locked")
            for count in (8, 12, 16, 99):
                Path(str(lock) + ".dispatches").write_text(str(count))
                self.assertNotIn("Context check", self._tool_call(harness, sid))

    def test_done_tip_fires_once_per_step_and_again_after_archiving(self):
        for harness in ("claude", "antigravity"):
            sid = "done-" + harness
            lock = self.auto.session_file(sid, harness=harness)
            lock.write_text("locked")
            board = self._write_board("active-" + harness)
            Path(str(lock) + ".board").write_text(str(board))
            fired = []
            for count in (8, 9, 10, 12, 13, 3, 9):
                self._set_done(board, count)
                fired += [count for _ in range(5) if "Done rows on" in self._tool_call(harness, sid)]
            self.assertEqual(fired, [9, 13, 9], harness)

    def test_every_unbound_board_done_tip_is_delivered_once(self):
        lock = self.auto.session_file("both", harness="claude")
        lock.write_text("locked")
        Path(str(lock) + ".nudged_done").write_text("not json")
        for slug in ("one", "two"):
            self._set_done(self._write_board(slug), 9)
        seen = "".join(self._tool_call("claude", "both") for _ in range(8))
        for tip in ("Done rows on one", "Done rows on two"):
            self.assertEqual(seen.count(tip), 1, tip)

    def _guard_event(self, sid, event, **kwargs):
        payload = {"conversationId": sid, "hookEventName": event, **kwargs}
        return json.loads(run_script("hooks/coord_guard.py", "antigravity", payload=payload).stdout)

    def test_antigravity_queues_warning_and_stop_reminder_together(self):
        self.auto.session_file("ag").write_text("locked")
        self._write_board("demo", status="Done", mtime=1_700_000_100)
        post = {"conversationId": "ag", "hookEventName": "PostToolUse", "toolCall": {"name": "delegate_task"}}
        stop = {"conversationId": "ag", "hookEventName": "Stop"}
        for payload in (post, stop):
            self.assertEqual(self.auto.handle_hook("antigravity", payload, now=1_700_000_200), {})
        msg = self._guard_event("ag", "PreInvocation")["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Done with no evidence", msg)
        self.assertIn("Update BOARD.md", msg)
        self.assertEqual(self._guard_event("ag", "PreInvocation"), {})

    def test_antigravity_snapshot_failure_parks_diagnostic(self):
        self.auto.session_file("ag").write_text("locked")
        self._write_board("broken").write_bytes(b"\xff")
        payload = {"conversationId": "ag", "hookEventName": "Stop"}
        result = run_script("hooks/auto_snapshot.py", "antigravity", payload=payload)
        self.assertEqual(json.loads(result.stdout), {})
        msg = self._guard_event("ag", "PreInvocation")["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Auto-snapshot DEGRADED", msg)
        self.assertEqual(self._guard_event("ag", "PreInvocation"), {})

    def test_gemini_after_agent_uses_system_message(self):
        self.auto.session_file("g1").write_text("locked")
        self._write_board("demo", mtime=1_700_000_100)
        payload = {"session_id": "g1", "hook_event_name": "AfterTool", "tool_name": "delegate_task"}
        self.auto.handle_hook("gemini", payload, now=1_700_000_200)
        result = run_script("hooks/auto_snapshot.py", "gemini", payload={**payload, "hook_event_name": "AfterAgent"})
        out = json.loads(result.stdout)
        self.assertEqual(set(out), {"systemMessage"})
        self.assertIn("Update BOARD.md", out["systemMessage"])

    def test_gemini_agent_exemption_ends_on_after_tool(self):
        sid = "g1"
        lock = self.auto.session_file(sid)
        lock.write_text("locked")
        payload = {"session_id": sid, "tool_name": "invoke_agent", "hook_event_name": "BeforeTool"}
        run_script("hooks/coord_guard.py", "gemini", payload=payload)
        self.assertEqual(Path(str(lock) + ".agents").read_text(), "1")
        run_script("hooks/auto_snapshot.py", "gemini", payload={**payload, "hook_event_name": "AfterTool"})
        self.assertEqual(Path(str(lock) + ".agents").read_text(), "0")

    def test_skips_non_coord_session(self):
        self._write_board("demo")
        res = self.auto.handle_hook("claude", {"session_id": "solo-9", "hook_event_name": "Stop"})
        self.assertIsNone(res)
        self.assertFalse((self.boards_dir / "demo" / "HANDOFF.md").exists())

    def test_unchanged_old_handoff_upgrades_once(self):
        board = self._write_board("old")
        handoff = board.with_name("HANDOFF.md")
        handoff.write_text(f"# HANDOFF\n- Source hash: {snapshot.content_hash(board.read_text())}\n")
        self.assertEqual(self.auto.scan_boards()[0], [str(handoff)])
        self.assertIn("## Next wave", handoff.read_text())
        self.assertEqual(self.auto.scan_boards()[0], [])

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
    def test_antigravity_commands_round_trip_and_preserve_solo_output(self):
        entries = install.build_entries("antigravity")
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, COORD_GUARD_DIR=td, COORD_BOARDS_DIR=str(Path(td) / "boards"))
            sid = "session"
            payload = {"conversationId": sid, "lastUserInput": "/coord"}
            for group, event in (("coord-guard", "PreInvocation"), ("coord-guard", "PreToolUse"),
                                 ("coord-snapshot", "PostToolUse"), ("coord-snapshot", "Stop")):
                command = entries[group][event][0]
                if event.endswith("ToolUse"):
                    command = command["hooks"][0]
                    payload["toolCall"] = {"name": "delegate_task", "id": "1"}
                else:
                    payload.pop("toolCall", None)
                result = subprocess.run(command["command"], shell=True, env=env, input=json.dumps(payload),
                                        capture_output=True, text=True, check=True)
                expected = {"decision": "allow"} if event == "PreToolUse" else {}
                self.assertEqual(json.loads(result.stdout), expected)
            self.assertEqual(next(Path(td).glob("*.dispatches")).read_text(), "1")

    def test_install_keeps_other_snapshot_scripts(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "settings.json"
            other = {"hooks": [{"command": "python3 /backup/auto_snapshot.py"}]}
            target.write_text(json.dumps({"hooks": {"AfterAgent": [other]}}))
            merged, _ = install.merge_hooks(target, install.build_entries("gemini"))
            self.assertEqual(merged["hooks"]["AfterAgent"][0], other)
            install.atomic_write_json(target, merged)
            cleaned, removed = install.uninstall_hooks(target)
            self.assertEqual(removed, 4)
            self.assertEqual(cleaned["hooks"]["AfterAgent"], [other])

    def test_upgrade_and_remove_new_harness_hooks_in_isolated_home(self):
        old = {"type": "command", "command": "python3 ~/tools/coord-0.1.0/coord/hooks/coord_guard.py"}
        other = {"type": "command", "command": "other-hook"}
        for harness, relative, initial, retained in (
            ("antigravity", ".gemini/config/hooks.json", {
                "coord-guard": {"PreInvocation": [old], "PreToolUse": [{"matcher": "*", "hooks": [old]}]},
                "example-check": {"PreToolUse": [{"matcher": "run_command", "hooks": [other]}]},
                "example-stop": {"Stop": [other]},
            }, {
                "example-check": {"PreToolUse": [{"matcher": "run_command", "hooks": [other]}]},
                "example-stop": {"Stop": [other]},
            }),
            ("gemini", ".gemini/settings.json", {
                "ui": {"theme": "dark"},
                "hooks": {"BeforeAgent": [{"hooks": [old]}],
                          "AfterTool": [{"matcher": "invoke_agent", "hooks": [other, old]}]},
            }, {
                "ui": {"theme": "dark"}, "hooks": {"AfterTool": [{"matcher": "invoke_agent", "hooks": [other]}]},
            }),
        ):
            with self.subTest(harness=harness), tempfile.TemporaryDirectory() as td:
                target = Path(td) / relative
                target.parent.mkdir(parents=True)
                target.write_text(json.dumps(initial))

                def run(*args, check=True):
                    return run_script("bin/install.py", "--harness", harness, *args, env=dict(os.environ, HOME=td), check=check)

                self.assertIn(str(target), run().stdout)
                self.assertEqual(json.loads(target.read_text()), initial)
                self.assertIn("retired coord-0.1.0", run("--doctor", check=False).stdout)
                run("--apply")
                data = json.loads(target.read_text())
                self.assertNotIn("coord-0.1.0", target.read_text())
                if harness == "antigravity":
                    self.assertIn(str(install.GUARD), data["coord-guard"]["PreInvocation"][0]["command"])
                    self.assertEqual(data["coord-guard"]["PreToolUse"][0]["matcher"], "*")
                    self.assertIn(str(install.AUTO_SNAP), data["coord-snapshot"]["PostToolUse"][0]["hooks"][0]["command"])
                    self.assertIn(str(install.AUTO_SNAP), data["coord-snapshot"]["Stop"][0]["command"])
                else:
                    for event in ("BeforeAgent", "BeforeTool", "AfterTool", "AfterAgent"):
                        entry = data["hooks"][event][-1]["hooks"][0]
                        script = install.GUARD if event.startswith("Before") else install.AUTO_SNAP
                        self.assertIn(f"{script} gemini", entry["command"])
                        self.assertEqual(entry["timeout"], 10000)
                run("--apply")
                self.assertEqual(json.loads(target.read_text()), data)
                self.assertIn("guard hook:  present", run("--doctor").stdout)
                run("--uninstall")
                self.assertEqual(json.loads(target.read_text()), retained)
                self.assertEqual(run("--doctor", check=False).returncode, 1)

    def test_launchd_dry_run_apply_doctor_and_remove(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, HOME=td)
            path = Path(td) / "test.plist"
            board = Path(td) / ".local/share/coord/boards/demo/BOARD.md"
            board.parent.mkdir(parents=True)
            board.touch()

            def run(*args, check=True):
                return run_script("bin/install.py", "--no-load", "--plist-path", path, *args, env=env, check=check)

            self.assertIn("WatchPaths", run("--install-launchd").stdout)
            self.assertFalse(path.exists())
            run("--install-launchd", "--apply")
            config = plistlib.loads(path.read_bytes())
            self.assertEqual(config["Label"], "com.coord-board.watch")
            self.assertEqual(config["ProgramArguments"], [sys.executable, "-B", str(install.AUTO_SNAP), "--scan"])
            self.assertIn(str(board.parent.parent), config["WatchPaths"])
            self.assertIn(str(board), config["WatchPaths"])
            for name in install.TARGETS:
                run("--harness", name, "--apply")
            doc_present = run("--doctor", check=False)
            self.assertIn("launchd:     present", doc_present.stdout)
            self.assertIn("codex trust: MISSING", doc_present.stdout)
            run("--uninstall-launchd")
            self.assertTrue(path.exists())
            run("--uninstall-launchd", "--apply")
            self.assertFalse(path.exists())
            self.assertIn("launchd:     missing", run("--doctor", check=False).stdout)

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
            skills_dir = Path(td) / "skills" / "coord-board"
            dest = install.install_skill("claude", skills_dir=str(skills_dir), apply=True)
            self.assertTrue(dest.exists())
            text = dest.read_text(encoding="utf-8")
            self.assertIn("coord-board", text)
            self.assertNotIn("<coord-board>", text)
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

    def _discover(self, *args, check=True):
        env = dict(os.environ, COORD_BOARDS_DIR=str(self.boards_dir))
        return run_script("bin/boards.py", *args, env=env, check=check)

    def _registry(self):
        return {
            "a": {"title": "Project A", "root": str(self.repo_a), "boards": {
                "alpha": {"state": "parked", "purpose": "Deferred"},
                "alpha-docs": {"state": "current", "purpose": "Write docs"},
                "beta": {"state": "history", "purpose": "Completed"}}},
            "b": {"title": "Empty", "root": str(self.repo_b), "boards": {}},
        }

    def _register(self, projects):
        (self.boards_dir.parent / "projects.json").write_text(json.dumps({"projects": projects}))

    def test_cli_without_registry_preserves_legacy_shape_and_partial_exit(self):
        data = json.loads(self._discover("--cwd", self.repo_b, "--json").stdout)
        boards = boards_mod.list_boards(self.boards_dir)
        self.assertEqual(data, {"matches": [boards[-1]], "all": boards})
        self.assertEqual(self._discover("--name", "docs", check=False).returncode, 1)

    def _automatic(self):
        self._register(self._registry())
        (self.boards_dir.parent / "auto-classify").touch()

    def _rows(self, *args):
        data = json.loads(self._discover(*args, "--json").stdout)
        return {b["slug"]: b for b in data["matches"]}

    def _child(self, name, parent, repo="none"):
        self._write_board(name, repo, "Todo")
        path = self.boards_dir / name / "BOARD.md"
        path.write_text(f"- **Parent umbrella:** {parent}\n" + path.read_text())

    def test_auto_nested_and_parent_chain(self):
        self._automatic()
        nested = self.repo_a / "nested"
        nested.mkdir()
        projects = self._registry()
        projects["b"]["root"] = str(nested)
        self._register(projects)
        self._write_board("root", nested, "Doing")
        self._child("child", "../root/BOARD.md")
        self._child("aa", "child")
        self._child("absolute", self.boards_dir / "root" / "BOARD.md")
        rows = self._rows("--cwd", nested)
        self.assertEqual(set(rows), {"root", "child", "aa", "absolute"})
        for b in rows.values():
            self.assertEqual((b["state"], b["project"]), ("current", "b"))

    def test_auto_ambiguity_and_holds(self):
        self._automatic()
        self._child("x", "y")
        self._child("y", "x")
        self._child("missing", "absent", self.repo_a)
        self._child("conflict", "alpha-docs", self.repo_b)
        self._child("paused", "alpha")
        self._write_board("mixed", f"{self.repo_a}, {self.repo_b}", "Done")
        self._write_board("unknown", f"{self.repo_a}, {self.repo_b / 'missing'}", "Todo")
        self._write_board("orphan", "none", "Todo")
        flagged = self._rows("--review")
        self.assertEqual(set(flagged), {"x", "y", "missing", "conflict", "mixed", "unknown", "orphan", "paused"})
        self.assertTrue(all(b["state"] == "unclassified" and not b["project"] for b in flagged.values()))
        self.assertNotIn("alpha", self._rows())
        self.assertEqual(self._rows("--include-inactive")["beta"]["state"], "history")

    def test_auto_review_never_retires(self):
        self._automatic()
        self._write_board("done", self.repo_a, "Done")
        self._write_board("bad", self.repo_a, "Done")
        path = self.boards_dir / "bad" / "BOARD.md"
        path.write_text(path.read_text().replace("## Log", "| broken |\n## Log"))
        os.utime(self.boards_dir / "alpha-docs" / "BOARD.md", (1, 1))
        self.assertEqual(set(self._rows("--review")), {"done", "alpha-docs"})
        self.assertEqual(self._rows()["done"]["state"], "current")
        parent = self.boards_dir.parent
        registry = (parent / "projects.json").read_bytes()
        env = dict(os.environ, COORD_BOARDS_DIR=str(self.boards_dir))
        run_script("bin/classification.py", env=env)
        self.assertEqual((parent / "projects.json").read_bytes(), registry)
        report = json.loads((parent / "classification.json").read_text())
        self.assertEqual(report["automatic"]["done"], "a")
        self.assertEqual(report["review"]["alpha-docs"], ["idle 30 days"])
        projects = self._registry()
        projects["a"]["boards"]["done"] = {"state": "history", "purpose": "Closed manually"}
        self._register(projects)
        self.assertNotIn("done", self._rows())
        run_script("bin/classification.py", env=env)
        self.assertNotIn("done", json.loads((parent / "classification.json").read_text())["automatic"])

    def test_legacy_picker_without_registry(self):
        board = self.boards_dir / "alpha" / "BOARD.md"
        board.write_text("- **Picker boards:** alpha-docs\n" + board.read_text())
        data = json.loads(self._discover("--cwd", self.repo_a, "--json").stdout)
        self.assertEqual([b["slug"] for b in data["matches"]], ["alpha-docs"])

    def test_registry_filters_and_never_redirects_hidden_exact_name(self):
        self._register(self._registry())
        for name in ("ALPHA", "beta"):
            data = json.loads(self._discover("--name", name, "--json").stdout)
            self.assertEqual(data["matches"], [])
            self.assertEqual([b["slug"] for b in data["all"]], ["alpha-docs"])
            self.assertEqual(self._discover("--name", name, check=False).returncode, 1)
        self.assertIn("[a / current] Write docs", self._discover("--list").stdout)
        data = json.loads(self._discover("--project", "a", "--include-inactive", "--json").stdout)
        self.assertEqual([b["state"] for b in data["matches"]], ["parked", "current", "history"])
        self.assertIn("Deferred", self._discover("--name", "alpha", "--include-inactive").stdout)
        rows = json.loads(self._discover("--projects", "--json").stdout)["projects"]
        self.assertEqual([r["boards"] for r in rows], [["alpha-docs"], []])
        self.assertIn("Empty", self._discover("--projects").stdout)
        self.assertIn("unknown project", self._discover("--project", "missing", check=False).stderr)

    def test_nested_root_wins_even_when_empty_and_unclassified_boards_stay_visible(self):
        projects = self._registry()
        nested = self.repo_a / "nested"
        nested.mkdir()
        projects["b"]["root"] = str(nested)
        self._register(projects)
        self.assertEqual(json.loads(self._discover("--cwd", nested, "--json").stdout)["matches"], [])
        self._write_board("new", nested, "Todo")
        self._write_board("outside", self.repo_b, "Todo")
        for args in [("--cwd", nested), ("--project", "b"), ("--cwd", self.repo_b)]:
            matches = json.loads(self._discover(*args, "--json").stdout)["matches"]
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0]["state"], "unclassified")
            self.assertEqual(matches[0]["slug"], "outside" if self.repo_b in args else "new")

    def test_bad_registry_fails_closed(self):
        path = self.boards_dir.parent / "projects.json"
        for raw in ["{", "[]", '{"projects": {}, "projects": {}}']:
            path.write_text(raw)
            result = self._discover("--list", check=False)
            self.assertEqual(result.returncode, 2)
            self.assertIn(str(path), result.stderr)
        for field, value in [("root", "relative"), ("root", str(self.repo_a)),
                             ("boards", {"alpha": {"state": "current", "purpose": "Duplicate"}}),
                             ("boards", {"other": {"state": "bad", "purpose": "Bad"}}),
                             ("boards", {"other": {"state": "current"}})]:
            projects = self._registry()
            projects["b"][field] = value
            self._register(projects)
            result = self._discover("--json", check=False)
            self.assertEqual(result.returncode, 2)
            self.assertIn(str(path), result.stderr)
            self.assertFalse(result.stdout)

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

            projects = self._registry()
            projects["a"]["root"] = str(repo)
            projects["b"]["root"] = str(repo / "pkg")
            projects["b"]["boards"]["beta"] = projects["a"]["boards"].pop("beta")
            (repo / "pkg").mkdir()
            (wt / "pkg").mkdir()
            self._register(projects)
            for cwd, expected in [(wt, ["alpha", "alpha-docs", "wt-board"]), (wt / "pkg", ["beta"])]:
                data = json.loads(self._discover("--cwd", cwd, "--include-inactive", "--json").stdout)
                self.assertEqual([b["slug"] for b in data["matches"]], expected)


class LeadNudgeTests(unittest.TestCase):
    def _run_guard(self, harness, payload, state_dir):
        env = {**os.environ, "COORD_GUARD_DIR": str(state_dir)}
        return run_script("hooks/coord_guard.py", harness, payload=payload, env=env)

    def test_master_board_nudges_at_2_dispatches_and_stops_after_lead_launch(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td) / "guard"
            board = Path(td) / "BOARD.md"
            board.write_text("# Master\n\n## Groups\n\n| Group |\n|---|\n| a |\n", encoding="utf-8")
            sd.mkdir()
            guard = load_module("coord_guard_t", ROOT / "hooks" / "coord_guard.py")
            lock = Path(guard.state_path("s1", state_dir=str(sd)))
            lock.write_text("locked", encoding="utf-8")
            Path(str(lock) + ".board").write_text(str(board), encoding="utf-8")

            p1 = {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "mcp__t3__delegate_task", "tool_use_id": "c1", "tool_input": {}}
            p2 = {**p1, "tool_use_id": "c2"}
            self.assertEqual(self._run_guard("claude", p1, sd).stdout.strip(), "")
            out2 = json.loads(self._run_guard("claude", p2, sd).stdout)
            self.assertIn("Master coordinator check", out2["hookSpecificOutput"]["additionalContext"])

            # Launching a Lead via tool_call wrapper suppresses future nudges.
            launch = {"session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "mcp_t3-code_tool_call", "tool_input": {"name": "t3_thread_launch"}}
            self._run_guard("claude", launch, sd)
            p3 = {**p1, "tool_use_id": "c3"}
            p4 = {**p1, "tool_use_id": "c4"}
            self.assertEqual(self._run_guard("claude", p3, sd).stdout.strip(), "")
            self.assertEqual(self._run_guard("claude", p4, sd).stdout.strip(), "")

    def test_non_master_board_nudges_at_3_dispatches_and_queues_for_antigravity(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td) / "guard"
            sd.mkdir()
            guard = load_module("coord_guard_ag", ROOT / "hooks" / "coord_guard.py")
            lock = Path(guard.state_path("ag1", state_dir=str(sd)))
            lock.write_text("locked", encoding="utf-8")

            for i in (1, 2, 3):
                pre = {"conversationId": "ag1", "rootConversationId": "ag1", "hookEventName": "PreToolUse", "toolCall": {"name": "delegate_task", "id": f"id{i}"}}
                res = json.loads(self._run_guard("antigravity", pre, sd).stdout)
                self.assertEqual(res["decision"], "allow")

            inv = {"conversationId": "ag1", "rootConversationId": "ag1", "hookEventName": "PreInvocation"}
            msg = json.loads(self._run_guard("antigravity", inv, sd).stdout)
            self.assertIn("Lead-thread check: 3 direct worker dispatches", msg["injectSteps"][0]["systemMessage"]["systemMessage"])


class RotationGateTests(unittest.TestCase):
    def _run_guard(self, harness, payload, state_dir):
        env = {**os.environ, "COORD_GUARD_DIR": str(state_dir)}
        return run_script("hooks/coord_guard.py", harness, payload=payload, env=env)

    def test_codex_warns_at_110k_and_blocks_dispatch_at_140k_but_allows_launch(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td) / "guard"
            sd.mkdir()
            guard = load_module("coord_guard_rot", ROOT / "hooks" / "coord_guard.py")
            lock = Path(guard.state_path("cx1", state_dir=str(sd)))
            lock.write_text("locked", encoding="utf-8")
            tp = Path(td) / "codex.jsonl"
            tp.write_text(json.dumps({"payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 115000}}}}) + "\n", encoding="utf-8")

            disp = {"session_id": "cx1", "hook_event_name": "PreToolUse", "tool_name": "mcp__t3__delegate_task", "tool_use_id": "r1", "transcript_path": str(tp), "tool_input": {}}
            warn_out = json.loads(self._run_guard("codex", disp, sd).stdout)
            self.assertIn("115,000 tokens", warn_out["hookSpecificOutput"]["additionalContext"])

            tp.write_text(json.dumps({"payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 145000}}}}) + "\n", encoding="utf-8")
            disp2 = {**disp, "tool_use_id": "r2"}
            deny_out = json.loads(self._run_guard("codex", disp2, sd).stdout)
            self.assertEqual(deny_out["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertIn("145,000 tokens", deny_out["hookSpecificOutput"]["permissionDecisionReason"])

            # Launching a replacement coordinator thread stays allowed.
            launch = {"session_id": "cx1", "hook_event_name": "PreToolUse", "tool_name": "mcp_t3-code_tool_call", "transcript_path": str(tp), "tool_input": {"name": "t3_thread_launch"}}
            self.assertEqual(self._run_guard("codex", launch, sd).stdout.strip(), "")

            # Hard-lock blocks arbitrary shell commands and non-record edits at 140k.
            shell = {"session_id": "cx1", "hook_event_name": "PreToolUse", "tool_name": "Bash", "transcript_path": str(tp), "tool_input": {"command": "ls"}}
            shell_out = json.loads(self._run_guard("codex", shell, sd).stdout)
            self.assertEqual(shell_out["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertIn("hard-locked for rotation", shell_out["hookSpecificOutput"]["permissionDecisionReason"])

            # Snapshot and BOARD.md edits remain allowed to complete rotation cleanly.
            snap = {"session_id": "cx1", "hook_event_name": "PreToolUse", "tool_name": "Bash", "transcript_path": str(tp), "tool_input": {"command": "python3 bin/snapshot.py --archive-done"}}
            self.assertEqual(self._run_guard("codex", snap, sd).stdout.strip(), "")
            board_edit = {"session_id": "cx1", "hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": td, "transcript_path": str(tp), "tool_input": {"file_path": str(Path(td) / "BOARD.md")}}
            self.assertEqual(self._run_guard("codex", board_edit, sd).stdout.strip(), "")

            # UserPromptSubmit also surfaces the rotation notice at 140k.
            prompt_ev = {"session_id": "cx1", "hook_event_name": "UserPromptSubmit", "prompt": "status?", "transcript_path": str(tp)}
            prompt_out = json.loads(self._run_guard("codex", prompt_ev, sd).stdout)
            self.assertIn("hard-locked for rotation", prompt_out["hookSpecificOutput"]["additionalContext"])

    def test_missing_transcript_logs_once(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td) / "guard"
            sd.mkdir()
            guard = load_module("coord_guard_mtp", ROOT / "hooks" / "coord_guard.py")
            lock = Path(guard.state_path("cl_tp", state_dir=str(sd)))
            lock.write_text("locked", encoding="utf-8")
            ev = {"session_id": "cl_tp", "hook_event_name": "UserPromptSubmit", "prompt": "check"}
            self._run_guard("claude", ev, sd)
            self._run_guard("claude", ev, sd)
            log_text = (sd / "guard_errors.log").read_text(encoding="utf-8")
            self.assertEqual(log_text.count("missing transcript_path"), 1)

    def test_stale_counts_at_low_context_are_ignored_and_kept(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td) / "guard"
            sd.mkdir()
            guard = load_module("coord_guard_stale", ROOT / "hooks" / "coord_guard.py")
            tp = Path(td) / "claude.jsonl"
            tp.write_text(json.dumps({"message": {"usage": {"input_tokens": 5000}}}) + "\n", encoding="utf-8")
            for harness in ("claude", "codex"):
                sid = "stale-" + harness
                lock = Path(guard.state_path(sid, state_dir=str(sd)))
                lock.write_text("locked", encoding="utf-8")
                stale = {".wakes": "99", ".dispatches": "99", ".nudged_dispatch": "96", ".has_leads": "1"}
                for suffix, value in stale.items():
                    Path(str(lock) + suffix).write_text(value, encoding="utf-8")
                base = {"session_id": sid, "transcript_path": str(tp) if harness == "claude" else str(Path(td) / "none")}
                disp = {**base, "hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_use_id": "d1", "tool_input": {}}
                self.assertEqual(self._run_guard(harness, disp, sd).stdout.strip(), "")
                prompt = {**base, "hook_event_name": "UserPromptSubmit", "prompt": "carry on"}
                self.assertEqual(self._run_guard(harness, prompt, sd).stdout.strip(), "")
                edit = {**base, "hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": td,
                        "tool_input": {"file_path": str(Path(td) / "app.py")}}
                out = json.loads(self._run_guard(harness, edit, sd).stdout)
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertIn("do not do worker jobs", out["hookSpecificOutput"]["permissionDecisionReason"])
                self.assertEqual(Path(str(lock) + ".wakes").read_text(), "99")
            # Genuine context limit still locks the same recovered session.
            tp.write_text(json.dumps({"message": {"usage": {"input_tokens": 141000}}}) + "\n", encoding="utf-8")
            disp = {"session_id": "stale-claude", "transcript_path": str(tp), "hook_event_name": "PreToolUse",
                    "tool_name": "Agent", "tool_use_id": "d2", "tool_input": {}}
            out = json.loads(self._run_guard("claude", disp, sd).stdout)
            self.assertIn("141,000 tokens", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_check_codex_trust_flags_untrusted_and_disabled(self):
        with tempfile.TemporaryDirectory() as td:
            hooks_file = Path(td) / "hooks.json"
            cfg_file = Path(td) / "config.toml"
            hooks_data = {"hooks": {
                "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "python3 /repo/hooks/coord_guard.py codex"}]}],
                "PreToolUse": [{"hooks": [{"type": "command", "command": "python3 /repo/hooks/coord_guard.py codex"}]}],
                "Stop": [{"hooks": [{"type": "command", "command": "python3 /repo/hooks/auto_snapshot.py codex"}]}],
            }}
            hooks_file.write_text(json.dumps(hooks_data), encoding="utf-8")
            cfg_file.write_text(
                f'[hooks.state."{hooks_file}:user_prompt_submit:0:0"]\n'
                'trusted_hash = "sha256:abc"\nenabled = false\n'
                f'[hooks.state."{hooks_file}:stop:0:0"]\n'
                'trusted_hash = "sha256:def"\n',
                encoding="utf-8",
            )
            install = load_module("install_trust", ROOT / "bin" / "install.py")
            issues = install.check_codex_trust(hooks_file, config_path=cfg_file)
            self.assertIn("disabled: UserPromptSubmit[0][0]", issues)
            self.assertIn("untrusted: PreToolUse[0][0]", issues)
            self.assertFalse(any("Stop[0][0]" in i for i in issues))


if __name__ == "__main__":
    unittest.main()
