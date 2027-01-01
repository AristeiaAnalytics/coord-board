#!/usr/bin/env python3
"""Resolve or list Hybrid Coord boards under ~/.local/share/coord/boards/.

Stdlib only. Read-only.
Usage:
  boards.py --cwd .            # match boards whose Repo(s) header covers cwd
  boards.py --name <slug>      # match board by exact or substring slug
  boards.py --list             # list all boards with job counts
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import snapshot  # noqa: E402

PICKER_LINE_RE = re.compile(r"^- \*\*Picker boards:\*\*[ \t]*(.*)$", re.MULTILINE)


def boards_dir():
    return Path(os.environ.get("COORD_BOARDS_DIR") or Path.home() / ".local/share/coord/boards")


def load_board_info(board_path):
    try:
        text = board_path.read_text(encoding="utf-8")
    except OSError:
        return None
    sections = snapshot.parse_sections(text)
    jobs, _ = snapshot.parse_jobs(sections.get("Jobs", ""))
    counts = {s: 0 for s in snapshot.STATUSES}
    for job in jobs:
        if job["status"] in counts:
            counts[job["status"]] += 1
    repos = [str(Path(r).resolve()) for r in snapshot.parse_repos_from_board(text)]
    picker = PICKER_LINE_RE.search(text)
    return {
        "slug": board_path.parent.name,
        "board": str(board_path),
        "handoff": str(board_path.parent / "HANDOFF.md"),
        "repos": repos,
        "picker": [s.strip().strip("`").lower() for s in picker.group(1).split(",") if s.strip()] if picker else [],
        "counts": counts,
    }


def list_boards(root=None):
    base = Path(root) if root is not None else boards_dir()
    if not base.is_dir():
        return []
    items = []
    for bp in sorted(base.glob("*/BOARD.md")):
        info = load_board_info(bp)
        if info is not None:
            items.append(info)
    return items


def git_common_dir(path):
    """Return resolved git common-dir for any checkout or linked worktree, or None."""
    out = snapshot.git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if out:
        return str(Path(out).resolve())
    return None


def match_by_cwd(cwd, boards):
    target = Path(cwd).resolve()
    target_common = git_common_dir(target)
    matches = []
    for b in boards:
        for repo in b["repos"]:
            rpath = Path(repo)
            if target == rpath or rpath in target.parents:
                matches.append(b)
                break
            if target_common is not None and git_common_dir(rpath) == target_common:
                matches.append(b)
                break
    # A "Picker boards" header on any matching board narrows the whole project,
    # nested repos included.
    allowed = {slug for b in matches for slug in b["picker"]}
    return [b for b in matches if b["slug"].lower() in allowed] or matches


def match_by_name(name, boards):
    needle = name.strip().lower()
    exact = [b for b in boards if b["slug"].lower() == needle]
    if exact:
        return exact
    return [b for b in boards if needle in b["slug"].lower()]


def format_summary(b):
    c = b["counts"]
    return (
        f"{b['slug']} (Doing {c['Doing']}, Review {c['Review']}, "
        f"Blocked {c['Blocked']}, Todo {c['Todo']}, Done {c['Done']})"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", help="Directory to match against board Repo(s) headers")
    parser.add_argument("--name", help="Board slug or substring to match")
    parser.add_argument("--list", action="store_true", help="List all boards")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    boards = list_boards()
    if args.name:
        needle = args.name.strip().lower()
        exact = [b for b in boards if b["slug"].lower() == needle]
        matches = exact if exact else [b for b in boards if needle in b["slug"].lower()]
        if not exact and len(matches) == 1 and matches[0]["slug"].lower() != needle:
            print(f"No exact match for {args.name!r}. Closest match:")
            print(f"  1. {format_summary(matches[0])}")
            print(f"BOARD: {matches[0]['board']}")
            print(f"HANDOFF: {matches[0]['handoff']}")
            return 1
    elif args.cwd:
        matches = match_by_cwd(args.cwd, boards)
    else:
        matches = boards

    if args.json:
        print(json.dumps({"matches": matches, "all": boards}, indent=2))
        return 0

    if not matches:
        if boards:
            print("No direct match. Available boards:")
            for i, b in enumerate(boards, 1):
                print(f"  {i}. {format_summary(b)}")
        else:
            print("No boards found.")
        return 1

    if len(matches) == 1:
        b = matches[0]
        print(format_summary(b))
        print(f"BOARD: {b['board']}")
        print(f"HANDOFF: {b['handoff']}")
        return 0

    for i, b in enumerate(matches, 1):
        print(f"{i}. {format_summary(b)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
