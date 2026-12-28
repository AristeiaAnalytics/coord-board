#!/usr/bin/env python3
"""Generate HANDOFF.md from a Hybrid Coord BOARD.md plus optional git worktree state.

Stdlib only. BOARD.md is read-only unless --archive-done is requested.
Fixes over naive markdown table snapshotters:
  1. Safe markdown pipe splitting (respects backticks and escaped pipes) and WARNS on
     malformed job rows instead of silently dropping them.
  2. Reports every worktree from `git worktree list --porcelain` (branch, HEAD, dirty count),
     not just a single checkout.
  3. Git is optional (--repo omitted or not a repo produces a clean note, never an error).
  4. PID-safe atomic temp file writes in the destination directory.

Exit codes: 0 ok, 1 validation warnings, 2 board unreadable or output unwritable.
"""

import argparse
import hashlib
import os
import re
import stat
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

STATUSES = ("Doing", "Review", "Blocked", "Todo", "Done")
REQUIRED_SECTIONS = ("Goal", "Finish line", "Jobs", "Log")
SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
SOURCE_HASH_RE = re.compile(r"^\s*-\s*Source hash:\s*(sha256:[0-9a-f]{64})\s*$", re.M)
REVISION_REF_RE = re.compile(r"(\b[0-9a-f]{7,40}\b|sha256:[0-9a-f]{8,}|\.log\b|\.md\b|\.json\b)", re.I)
REVIEW_REF_RE = re.compile(r"\b(verif|verified|verifier|review|reviewed|reviewer|checked|independent|pass(?:ed)?)\b", re.I)
JOB_HEADER = "| ID | Job | Owner thread | Status | Paths / worktree | Finish test | Evidence | Next |"


def content_hash(text):
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_handoff_source_hash(handoff_path):
    try:
        text = Path(handoff_path).read_text(encoding="utf-8")
    except OSError:
        return None
    # Refresh old handoffs once even if their source board is unchanged.
    if "\n## Next wave\n" not in text:
        return None
    m = SOURCE_HASH_RE.search(text)
    return m.group(1) if m else None


REPO_LINE_RE = re.compile(r"^\s*-\s*\*\*Repo\(s\):\*\*\s*(.+?)\s*$", re.M)


def parse_repos_from_board(text):
    """Extract existing directory paths from `- **Repo(s):** ...` header in BOARD.md."""
    m = REPO_LINE_RE.search(text)
    if not m:
        return []
    raw = re.sub(r"\([^)]*\)", "", m.group(1)).strip()
    if raw.lower() in ("", "none", "n/a", "—", "-"):
        return []
    repos = []
    for part in re.split(r"[,;]", raw):
        candidate = part.strip().strip("`")
        if not candidate:
            continue
        expanded = Path(os.path.expanduser(candidate))
        if expanded.is_dir():
            repos.append(str(expanded))
    return repos


def parse_sections(text):
    sections = {}
    current = None
    for line in text.splitlines():
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if match:
            current = match.group(1).strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in sections.items()}


def split_markdown_row(line):
    """Split a markdown table row on unescaped '|' outside backtick spans."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith(r"\|"):
        s = s[:-1]

    cells = []
    buf = []
    in_code = False
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "`":
            in_code = not in_code
            buf.append(ch)
            i += 1
            continue
        if ch == "|" and not in_code:
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def is_separator_row(cells):
    return bool(cells) and all(SEPARATOR_CELL_RE.match(c.replace(" ", "")) for c in cells)


def parse_jobs(jobs_section):
    """Return (jobs, parse_warnings). Never silently drops a malformed data row."""
    jobs = []
    parse_warnings = []
    header_seen = False

    for lineno, raw in enumerate(jobs_section.splitlines(), start=1):
        line = raw.strip()
        if not line.startswith("|"):
            continue
        cells = split_markdown_row(line)
        if is_separator_row(cells):
            continue
        if not header_seen and cells and cells[0].lower() == "id":
            header_seen = True
            if len(cells) != 8:
                parse_warnings.append(
                    f"jobs header row (line {lineno}) has {len(cells)} columns, expected 8"
                )
            continue
        if len(cells) != 8:
            parse_warnings.append(
                f"malformed job row (line {lineno}, {len(cells)} cols, expected 8): {line[:120]}"
            )
            continue
        jobs.append(
            {
                "id": cells[0],
                "job": cells[1],
                "owner": cells[2],
                "status": cells[3],
                "paths": cells[4],
                "finish_test": cells[5],
                "evidence": cells[6],
                "next": cells[7],
            }
        )
    return jobs, parse_warnings


def parse_board(text):
    """Parse board text without reading or writing any files."""
    sections = parse_sections(text)
    jobs, warnings = parse_jobs(sections.get("Jobs", ""))
    return sections, jobs, warnings


def is_empty(value):
    return value.strip() in ("", "—", "-", "none", "None")


def has_review_evidence(value):
    return REVISION_REF_RE.search(value) and REVIEW_REF_RE.search(value)


def has_nonstandard_table(sections):
    for section in sections.values():
        for line in section.splitlines():
            if "|" in line:
                cells = split_markdown_row(line)
                if len(cells) != 8 and (line.lstrip().startswith("|") or is_separator_row(cells)):
                    return True
    return False


def validate(sections, jobs, parse_warnings):
    warnings = list(parse_warnings)
    for name in REQUIRED_SECTIONS:
        if name not in sections:
            warnings.append(f"missing section: ## {name}")
    if not jobs:
        warnings.append("no job rows parsed from ## Jobs table")
    alternate = next((name for name in sections if name.lower() in ("rows", "tasks")), None)
    if "Jobs" not in sections or (not jobs and (alternate or parse_warnings or has_nonstandard_table(sections))):
        hint = f" (found ## {alternate})" if alternate else ""
        warnings.append(f"Schema drift{hint}: restore the standard 8-column ## Jobs table: {JOB_HEADER}")
    seen = set()
    for job in jobs:
        if job["id"] in seen:
            warnings.append(f"duplicate job id: {job['id']}")
        seen.add(job["id"])
        if job["status"] not in STATUSES:
            warnings.append(f"{job['id']}: invalid status {job['status']!r}")
        if job["status"] == "Doing" and is_empty(job["owner"]):
            warnings.append(f"{job['id']}: Doing with no owner thread")
        if job["status"] in ("Doing", "Blocked", "Todo") and is_empty(job["next"]):
            warnings.append(f"{job['id']}: {job['status']} with no next action")
        if job["status"] in ("Review", "Done") and is_empty(job["evidence"]):
            warnings.append(f"{job['id']}: {job['status']} with no evidence")
        elif job["status"] == "Done":
            ev = job["evidence"]
            if not has_review_evidence(ev):
                warnings.append(
                    f"{job['id']}: completeness lint — Done evidence lacks revision/artifact ref and review marker"
                )
        if is_empty(job["finish_test"]):
            warnings.append(f"{job['id']}: no finish test")
    return warnings


def git(repo, *args):
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def parse_worktrees(porcelain):
    trees = []
    current = {}
    for line in porcelain.splitlines():
        if not line.strip():
            if current:
                trees.append(current)
                current = {}
            continue
        key, _, val = line.partition(" ")
        if key == "worktree":
            current["path"] = val
        elif key == "HEAD":
            current["head"] = val[:7]
        elif key == "branch":
            current["branch"] = val.removeprefix("refs/heads/")
        elif key == "detached":
            current["branch"] = "(detached)"
        elif key == "bare":
            current["bare"] = True
    if current:
        trees.append(current)
    return trees


def single_checkout_state(repo_path, label=None):
    branch = git(repo_path, "branch", "--show-current")
    head = git(repo_path, "rev-parse", "--short", "HEAD")
    if branch is None and head is None:
        return [f"- {label or repo_path}: not accessible or not a git checkout."]
    status = git(repo_path, "status", "--porcelain")
    prefix = f"**{label or repo_path}**"
    if status is None:
        return [
            f"- {prefix}: branch `{branch or '(detached)'}`, HEAD `{head or '(unknown)'}`, dirty files: unknown (git status failed)"
        ]
    dirty_lines = [l for l in status.splitlines() if l.strip()]
    lines = [
        f"- {prefix}: branch `{branch or '(detached)'}`, HEAD `{head or '(unknown)'}`, dirty files: {len(dirty_lines)}"
    ]
    if dirty_lines:
        lines += [f"  - `{entry}`" for entry in dirty_lines[:15]]
        if len(dirty_lines) > 15:
            lines.append(f"  - ... and {len(dirty_lines) - 15} more")
    return lines


def git_state(repos):
    if not repos:
        return ["- Git: omitted (non-code board)."]
    lines = []
    for repo in repos:
        repo_path = Path(repo)
        wt_out = git(repo_path, "worktree", "list", "--porcelain")
        if wt_out is None:
            lines.append(f"- `{repo_path}`: not a git repository or git unavailable.")
            continue
        trees = parse_worktrees(wt_out)
        if not trees:
            lines += single_checkout_state(repo_path, str(repo_path))
            continue
        lines.append(f"- Repo `{repo_path}` ({len(trees)} worktree(s)):")
        for wt in trees:
            if wt.get("bare"):
                lines.append(f"  - `{wt['path']}` (bare)")
                continue
            wp = Path(wt["path"])
            wt_status = git(wp, "status", "--porcelain")
            branch = wt.get("branch", "(detached)")
            head = wt.get("head", "(unknown)")
            if wt_status is None:
                lines.append(
                    f"  - `{wp}`: branch `{branch}`, HEAD `{head}`, dirty: unknown (git status failed)"
                )
                continue
            dirty = [l for l in wt_status.splitlines() if l.strip()]
            lines.append(
                f"  - `{wp}`: branch `{branch}`, HEAD `{head}`, dirty: {len(dirty)}"
            )
            for entry in dirty[:10]:
                lines.append(f"    - `{entry}`")
            if len(dirty) > 10:
                lines.append(f"    - ... and {len(dirty) - 10} more")
    return lines


def render(board_path, sections, jobs, warnings, repos, reason, max_log, board_mtime=None, source_hash=None):
    now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    if board_mtime is not None:
        bm = datetime.fromtimestamp(board_mtime).astimezone().strftime("%Y-%m-%d %H:%M %Z")
    else:
        try:
            bm = datetime.fromtimestamp(board_path.stat().st_mtime).astimezone().strftime("%Y-%m-%d %H:%M %Z")
        except OSError:
            bm = "(unknown)"
    out = [
        "# HANDOFF",
        "",
        f"- Generated: {now}",
        f"- Board modified: {bm}",
        f"- Reason: {reason}",
        f"- Source board: `{board_path}` (board wins on job status; git wins on code state)",
        *([f"- Source hash: {source_hash}"] if source_hash else []),
        "",
        "## Git & worktree state",
        "",
        *git_state(repos),
        "",
        "## Goal",
        "",
        sections.get("Goal", "(missing)"),
        "",
        "## Finish line",
        "",
        sections.get("Finish line", "(missing)"),
        "",
    ]
    if "Constraints and real gates" in sections:
        out += ["## Constraints and real gates", "", sections["Constraints and real gates"], ""]
    if "External / non-git state" in sections:
        out += ["## External / non-git state", "", sections["External / non-git state"], ""]
    out += ["## Next wave", "", " / ".join(
        f"{status}: {sum(j['status'] == status for j in jobs)}" for status in STATUSES
    ), ""]
    for job in jobs:
        if job["status"] in ("Todo", "Review"):
            action = job["next"]
            if is_empty(action):
                action = "Assign independent verifier" if job["status"] == "Review" else "Set next action"
            out.append(f"- {job['status']} {job['id']}: {action}")
    out += ["", "## Jobs by status", ""]
    for status in STATUSES:
        group = [j for j in jobs if j["status"] == status]
        if not group:
            continue
        out.append(f"### {status}")
        for job in group:
            out.append(
                f"- {job['id']}: {job['job']} | owner: {job['owner']} | "
                f"paths: {job['paths']} | finish: {job['finish_test']} | "
                f"evidence: {job['evidence']} | next: {job['next']}"
            )
        out.append("")
    if "Blocked / decisions needed" in sections:
        out += ["## Blocked / decisions needed", "", sections["Blocked / decisions needed"], ""]
    out += ["## Warnings", ""]
    out += [f"- {w}" for w in warnings] or ["- None."]
    log_lines = [l for l in sections.get("Log", "").splitlines() if l.strip().startswith("-")]
    out += ["", f"## Board log (last {max_log})", ""]
    out += log_lines[:max_log] or ["- (empty)"]
    out += [
        "",
        "## Incoming coordinator: first steps",
        "",
        "1. Read `BOARD.md` and confirm live worktrees/HEADs above match reality.",
        "2. Confirm which `Doing` workers are still alive before dispatching anything.",
        "3. Move finished work to `Review` and assign an independent verifier. Do not mark builder output `Done`.",
        "4. Update the board's coordinator thread, desks, checkpoint, and log before your first dispatch.",
        "",
    ]
    return "\n".join(out)


def atomic_write(out_path, content, mode=None):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{out_path.name}.{os.getpid()}.",
        suffix=".tmp",
        dir=str(out_path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            if mode is not None:
                os.chmod(tmp_name, mode)
            os.fsync(fh.fileno())
        os.replace(tmp_name, out_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def table_range(lines, heading):
    """Locate the job table, allowing blank lines between rows, without touching examples or other sections."""
    start = None
    for i, line in enumerate(lines):
        if re.match(r"^##\s+" + re.escape(heading) + r"\s*$", line):
            if start is not None:
                raise ValueError(f"duplicate ## {heading}")
            start = i + 1
    if start is None:
        raise ValueError(f"missing ## {heading}")
    for i in range(start, len(lines) - 1):
        if lines[i].startswith("#"):
            break
        if not lines[i].lstrip().startswith("|"):
            continue
        header = [c.lower() for c in split_markdown_row(lines[i])]
        separator = split_markdown_row(lines[i + 1])
        if (len(header) != 8 or header[0] != "id" or header[3] != "status"
                or header[6] != "evidence" or len(separator) != 8 or not is_separator_row(separator)):
            break
        end = i + 2
        for row in range(end, len(lines)):
            if lines[row].lstrip().startswith("|"):
                end = row + 1
            elif lines[row].strip():
                break
        return range(i + 2, end)
    raise ValueError(f"restore the standard 8-column ## {heading} table before archiving")


def archive_done(board, keep):
    """Archive first, so an interrupted pair of atomic replacements is safe to retry."""
    original = board.read_bytes()
    lines = original.decode("utf-8").splitlines(keepends=True)
    rows = table_range(lines, "Jobs")
    done = []
    for i in rows:
        cells = split_markdown_row(lines[i])
        if len(cells) == 8 and cells[3] == "Done":
            done.append((i, cells[6]))
    older = done[:-keep] if keep else done
    move = [i for i, evidence in older if has_review_evidence(evidence)]
    if not move:
        return

    archive = board.with_name("ARCHIVE.md")
    if archive.resolve() == board.resolve():
        raise ValueError("board and archive paths must differ")
    old = archive.read_bytes() if archive.exists() else b""
    content = old.decode("utf-8")
    if not re.search(r"^##\s+Done jobs\s*$", content, re.M):
        content = (content.rstrip("\r\n") + "\n\n" if content.strip() else "# ARCHIVE\n\n")
        content += "## Done jobs\n\n" + JOB_HEADER + "\n|" + "---|" * 8 + "\n"
    archived = content.splitlines(keepends=True)
    existing = table_range(archived, "Done jobs")
    seen = {archived[i].rstrip("\r\n") for i in existing}
    insert = existing.stop
    if not archived[insert - 1].endswith("\n"):
        archived[insert - 1] += "\n"
    additions = [lines[i].rstrip("\r\n") + "\n" for i in move if lines[i].rstrip("\r\n") not in seen]
    if additions:
        archived[insert:insert] = additions
        if (archive.read_bytes() if archive.exists() else b"") != old:
            raise ValueError("ARCHIVE.md changed during archive, retry")
        atomic_write(archive, "".join(archived))
    if board.read_bytes() != original:
        raise ValueError("BOARD.md changed during archive, retry")
    for i in move:
        lines[i] = ""
    atomic_write(board, "".join(lines), mode=stat.S_IMODE(board.stat().st_mode))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--board", required=True, help="Path to BOARD.md")
    parser.add_argument(
        "--repo",
        action="append",
        default=[],
        help="Git repo path to inspect (repeatable). Omit for non-code boards.",
    )
    parser.add_argument("--out", help="Output HANDOFF.md path (default: sibling of BOARD.md)")
    parser.add_argument("--reason", default="manual snapshot")
    parser.add_argument("--max-log", type=int, default=15)
    parser.add_argument("--check", action="store_true", help="Validate only; write nothing")
    parser.add_argument("--archive-done", action="store_true", help="Move older Done rows with review evidence to ARCHIVE.md")
    parser.add_argument("--keep-done", type=int, default=3, help="Keep the last N Done rows in board order (default 3)")
    parser.add_argument("--stdout", action="store_true", help="Print handoff instead of writing")
    args = parser.parse_args(argv)
    if args.keep_done < 0:
        parser.error("--keep-done must be non-negative")

    board_path = Path(args.board)
    if args.archive_done and not args.check:
        if args.out and Path(args.out).resolve() in (board_path.resolve(), board_path.with_name("ARCHIVE.md").resolve()):
            parser.error("--out must differ from the board and archive")
        try:
            archive_done(board_path, args.keep_done)
        except (OSError, ValueError) as exc:
            print(f"snapshot: cannot archive: {exc}", file=sys.stderr)
            return 2
    try:
        text = board_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"snapshot: cannot read board {board_path}: {exc}", file=sys.stderr)
        return 2

    sections, jobs, parse_warnings = parse_board(text)
    warnings = validate(sections, jobs, parse_warnings)
    repos = args.repo if args.repo else parse_repos_from_board(text)

    if args.check:
        for warning in warnings:
            print(f"warning: {warning}")
        print(f"snapshot check: {len(jobs)} jobs, {len(warnings)} warnings")
        return 1 if warnings else 0

    source_hash = content_hash(text)
    handoff = render(board_path, sections, jobs, warnings, repos, args.reason, args.max_log, source_hash=source_hash)
    if args.stdout:
        print(handoff)
        return 1 if warnings else 0

    out_path = Path(args.out) if args.out else board_path.parent / "HANDOFF.md"
    try:
        latest_text = board_path.read_text(encoding="utf-8")
        if content_hash(latest_text) != source_hash:
            text = latest_text
            source_hash = content_hash(text)
            sections, jobs, parse_warnings = parse_board(text)
            warnings = validate(sections, jobs, parse_warnings)
            repos = args.repo if args.repo else parse_repos_from_board(text)
            handoff = render(board_path, sections, jobs, warnings, repos, args.reason, args.max_log, source_hash=source_hash)
        atomic_write(out_path, handoff)
    except OSError as exc:
        print(f"snapshot: cannot write {out_path}: {exc}", file=sys.stderr)
        return 2
    print(f"snapshot: wrote {out_path} ({len(jobs)} jobs, {len(warnings)} warnings)")
    return 1 if warnings else 0


if __name__ == "__main__":
    raise SystemExit(main())
