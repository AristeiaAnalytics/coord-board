"""Compute the automatic part of the registry without editing manual decisions."""
import os
import re
import time
from pathlib import Path

import snapshot


def metadata(path, text, jobs, warnings):
    header = text.split("\n## ", 1)[0]
    parents = re.findall(r"(?im)^[ \t-]*\**Parent umbrella:\**[ \t]*(.*)$", header)
    repos = re.findall(r"(?im)^[ \t-]*\**Repo\(s\):\**[ \t]*(.*)$", header)
    paths = [item.strip().strip("`") for line in repos for item in re.split("[,;]", line)]
    paths = [p for p in paths if p.lower() not in ("", "none", "none (non-code)", "n/a", "—", "-")]
    flags = []
    if jobs and not warnings and all(j["status"] == "Done" for j in jobs) and text.count("\n## Jobs") == 1:
        flags.append("all jobs done")
    if time.time() - path.stat().st_mtime >= 30 * 86400:
        flags.append("idle 30 days")
    return parents, paths, flags


def resolve(boards, projects, project_for):
    """Explicit registrations win. Resolve parent chains in any directory order."""
    lookup = {}
    for board in boards:
        lookup.setdefault(board["slug"].casefold(), []).append(board)
    cache = {}
    pending = []
    for b in boards:
        parents, paths, flags = b.pop("_metadata")
        b["review"] = flags if b["state"] == "current" else []
        if b["state"] != "unclassified":
            continue
        b.update(project=None, review=["confirm project"])
        if len(lookup[b["slug"].casefold()]) != 1 or len(parents) > 1:
            continue
        owners = set()
        for raw in paths:
            path = Path(os.path.expanduser(raw))
            if not path.is_absolute() or not path.is_dir():
                owners.add(None)
                break
            if path not in cache:
                cache[path] = project_for(path, projects)
            owners.add(cache[path])
        if None in owners or len(owners) > 1:
            continue
        parent = None
        if parents:
            value = parents[0].strip().strip("`")
            if not value:
                continue
            ref = Path(os.path.expanduser(value))
            here = Path(b["board"]).resolve().parent
            target = here.parent / ref if len(ref.parts) == 1 else here / ref
            if target.name != "BOARD.md":
                target = target / "BOARD.md"
            options = lookup.get(target.parent.name.casefold(), [])
            if len(options) != 1 or target.resolve() != Path(options[0]["board"]).resolve():
                continue
            parent = options[0]
        pending.append((b, owners, parent, flags))

    while pending:
        waiting = []
        for b, owners, parent, flags in pending:
            if parent and parent["state"] != "current":
                waiting.append((b, owners, parent, flags))
                continue
            if parent:
                owners.add(parent["project"])
            if len(owners) == 1:
                b.update(project=next(iter(owners)), state="current", purpose="Auto-registered",
                         review=flags, automatic=True)
        if len(waiting) == len(pending):
            break
        pending = waiting


def reconcile():
    import json
    import boards
    base = boards.boards_dir()
    projects = boards.load_projects(base.parent / "projects.json")
    if projects is None or not (base.parent / "auto-classify").is_file():
        raise SystemExit("Automatic classification is disabled or the registry is missing")
    if not base.is_dir():
        raise SystemExit("Board directory is missing")
    items = boards.list_boards(automatic=True)
    boards.classify(items, projects, automatic=True)
    report = {"generated": int(time.time()),
              "automatic": {b["slug"]: b["project"] for b in items if b.get("automatic")},
              "review": {b["slug"]: b["review"] for b in items if b["review"]}}
    snapshot.atomic_write(base.parent / "classification.json", json.dumps(report, indent=2) + "\n", 0o600)
    print(f"{len(items)} boards, {len(report['automatic'])} automatic, {len(report['review'])} for review")


if __name__ == "__main__":
    reconcile()
