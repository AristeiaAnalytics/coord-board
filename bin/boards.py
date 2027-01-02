#!/usr/bin/env python3
"""Resolve or list Hybrid Coord boards under ~/.local/share/coord/boards/.

Stdlib only. Read-only.
Usage:
  boards.py --cwd .            # match project root or board Repo(s)
  boards.py --name <slug>      # match board by exact or substring slug
  boards.py --list             # list visible boards with job counts
  boards.py --projects         # summarise registered projects
  boards.py --project SLUG     # limit discovery to one project
  boards.py --include-inactive # include parked and history boards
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
import classification  # noqa: E402

PICKER_LINE_RE = re.compile(r"^- \*\*Picker boards:\*\*[ \t]*(.*)$", re.MULTILINE)


def boards_dir():
    return Path(os.environ.get("COORD_BOARDS_DIR") or Path.home() / ".local/share/coord/boards")


def load_board_info(board_path, automatic=False):
    try:
        text = board_path.read_text(encoding="utf-8")
    except OSError:
        return None
    sections = snapshot.parse_sections(text)
    jobs, warnings = snapshot.parse_jobs(sections.get("Jobs", ""))
    counts = {s: 0 for s in snapshot.STATUSES}
    for job in jobs:
        if job["status"] in counts:
            counts[job["status"]] += 1
    repos = [str(Path(r).resolve()) for r in snapshot.parse_repos_from_board(text)]
    picker = PICKER_LINE_RE.search(text)
    info = {
        "slug": board_path.parent.name,
        "board": str(board_path),
        "handoff": str(board_path.parent / "HANDOFF.md"),
        "repos": repos,
        "picker": [s.strip().strip("`").lower() for s in picker.group(1).split(",") if s.strip()] if picker else [],
        "counts": counts,
    }
    if automatic:
        info["_metadata"] = classification.metadata(board_path, text, jobs, warnings)
    return info


def list_boards(root=None, automatic=False):
    base = Path(root) if root is not None else boards_dir()
    if not base.is_dir():
        return []
    items = []
    for bp in sorted(base.glob("*/BOARD.md")):
        info = load_board_info(bp, automatic)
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


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def valid_text(value):
    return isinstance(value, str) and value.strip() and "\0" not in value


def load_projects(path):
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    data = json.loads(raw, object_pairs_hook=unique_keys)
    if not isinstance(data, dict) or not isinstance(data.get("projects"), dict):
        raise ValueError("expected a projects object")
    roots, assigned = set(), set()
    for slug, project in data["projects"].items():
        if not valid_text(slug) or not isinstance(project, dict):
            raise ValueError(f"invalid project {slug!r}")
        root = project.get("root")
        if not valid_text(root) or not Path(root).is_absolute():
            raise ValueError(f"{slug}: expected absolute root")
        project["root"] = str(Path(root).resolve())
        if project["root"] in roots:
            raise ValueError(f"{slug}: duplicate project root {root}")
        roots.add(project["root"])
        if not valid_text(project.get("title")) or not isinstance(project.get("boards"), dict):
            raise ValueError(f"{slug}: expected title and boards object")
        for name, entry in project["boards"].items():
            if not valid_text(name) or "/" in name or not isinstance(entry, dict):
                raise ValueError(f"{slug}: invalid board {name!r}")
            if name.casefold() in assigned:
                raise ValueError(f"{slug}: duplicate board {name!r}")
            assigned.add(name.casefold())
            if entry.get("state") not in ("current", "parked", "history"):
                raise ValueError(f"{name}: expected state current, parked or history")
            if not valid_text(entry.get("purpose")):
                raise ValueError(f"{name}: expected purpose")
    return data["projects"]


def project_for(path, projects):
    """Compare project roots in the target checkout, including monorepo subfolders."""
    target = Path(path).resolve()
    common = git_common_dir(target)
    top = snapshot.git(target, "rev-parse", "--show-toplevel") if common else None
    best, depth = None, -1
    for slug, project in projects.items():
        root = Path(project["root"])
        if top and root != target and root not in target.parents and git_common_dir(root) == common:
            source = snapshot.git(root, "rev-parse", "--show-toplevel")
            if source:
                root = Path(top).resolve() / root.relative_to(Path(source).resolve())
        if (root == target or root in target.parents) and len(root.parts) > depth:
            best, depth = slug, len(root.parts)
    return best


def classify(boards, projects, automatic=False):
    entries = {name.casefold(): (slug, entry) for slug, project in projects.items()
               for name, entry in project["boards"].items()}
    inferred = {}
    for board in boards:
        key = board["slug"].casefold()
        if key in entries:
            slug, entry = entries[key]
            board.update(project=slug, state=entry["state"], purpose=entry["purpose"])
        elif automatic:
            board.update(project=None, state="unclassified", purpose="")
        else:
            for repo in board["repos"]:
                if repo not in inferred:
                    inferred[repo] = project_for(repo, projects)
            owners = {inferred[r] for r in board["repos"]} - {None}
            board.update(project=owners.pop() if len(owners) == 1 else None,
                         state="unclassified", purpose="")
    if automatic:
        classification.resolve(boards, projects, project_for)


def show_projects(projects, boards, as_json):
    rows = [{"slug": slug, "title": p["title"], "root": p["root"],
             "boards": [b["slug"] for b in boards if b["project"] == slug]}
            for slug, p in sorted(projects.items())]
    if as_json:
        print(json.dumps({"projects": rows}, indent=2))
    elif not rows:
        print("No registered projects.")
    else:
        for row in rows:
            print(f"{row['slug']} ({row['title']}) {row['root']} [{len(row['boards'])} boards]")


def format_summary(b):
    c = b["counts"]
    label = b["slug"]
    if b.get("review"):
        label += " (" + ", ".join(b["review"]) + ")"
    if "state" in b:
        label += f" [{b['project'] or 'unassigned'} / {b['state']}]"
        if b["purpose"]:
            label += f" {b['purpose']}"
    return (
        f"{label} (Doing {c['Doing']}, Review {c['Review']}, "
        f"Blocked {c['Blocked']}, Todo {c['Todo']}, Done {c['Done']})"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cwd", help="Directory to match against project roots or Repo(s)")
    parser.add_argument("--name", help="Board slug or substring to match")
    parser.add_argument("--review", action="store_true", help="List classification and lifecycle flags")
    parser.add_argument("--list", action="store_true", help="List visible boards")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--project", help="Restrict results to a project slug")
    group.add_argument("--projects", action="store_true", help="Summarise all registered projects")
    parser.add_argument("--include-inactive", action="store_true", help="Include parked and history boards")
    args = parser.parse_args(argv)
    path = boards_dir().parent / "projects.json"
    try:
        projects = load_projects(path)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(f"{path}: {exc}")
    if args.project is not None and args.project not in (projects or {}):
        parser.error(f"unknown project {args.project!r} in {path}")

    automatic = projects is not None and (path.parent / "auto-classify").is_file()
    boards = list_boards(automatic=automatic)
    hidden = set()
    if projects is not None:
        classify(boards, projects, automatic)
        if not args.include_inactive:
            hidden = {name.casefold() for p in projects.values() for name, entry in p["boards"].items()
                      if entry["state"] in ("parked", "history")}
            boards = [b for b in boards if b["slug"].casefold() not in hidden]
        if args.project:
            boards = [b for b in boards if b["project"] == args.project]
    if args.review:
        boards = [b for b in boards if b.get("review")]
    if args.projects:
        show_projects(projects or {}, boards, args.json)
        return 0

    if args.name:
        needle = args.name.strip().lower()
        matches = [] if needle.casefold() in hidden else match_by_name(needle, boards)
        if len(matches) == 1 and matches[0]["slug"].lower() != needle and (projects is None or not args.json):
            print(f"No exact match for {args.name!r}. Closest match:")
            print(f"  1. {format_summary(matches[0])}")
            print(f"BOARD: {matches[0]['board']}")
            print(f"HANDOFF: {matches[0]['handoff']}")
            return 1
    elif args.cwd:
        owner = project_for(args.cwd, projects) if projects else None
        if owner:
            matches = [b for b in boards if b["project"] == owner]
        else:
            matches = match_by_cwd(args.cwd, boards)
    else:
        matches = boards

    if args.json:
        print(json.dumps({"matches": matches, "all": boards}, indent=2))
        return 0

    if not matches:
        if args.review and not args.name:
            print("No boards flagged for review.")
            return 0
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
