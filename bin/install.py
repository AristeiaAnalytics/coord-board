#!/usr/bin/env python3
"""Print or install coord-hybrid hooks for Claude Code or Codex.

Dry-run by default: prints the JSON snippet without touching any file.
Pass --apply to write idempotently (creates a backup first).
"""

import argparse
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUARD = ROOT / "hooks" / "coord_guard.py"
AUTO_SNAP = ROOT / "hooks" / "auto_snapshot.py"


def build_entries(harness):
    py = "python3"
    guard_cmd = f'f="{GUARD}"; [ -f "$f" ] && {py} "$f" {harness}; exit 0'
    snap_cmd = f'f="{AUTO_SNAP}"; [ -f "$f" ] && {py} "$f" {harness}; exit 0'

    if harness == "claude":
        pre_matcher = "Bash|Write|Edit|MultiEdit|NotebookEdit|Skill|mcp__t3.*"
        post_matcher = "Bash|Write|Edit|MultiEdit|NotebookEdit|mcp__t3-code__delegate_task"
    else:
        pre_matcher = "Bash|apply_patch|mcp__t3.*"
        post_matcher = "Bash|apply_patch|mcp__t3-code__delegate_task"

    return {
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": guard_cmd, "timeout": 10}]}],
        "PreToolUse": [{"matcher": pre_matcher, "hooks": [{"type": "command", "command": guard_cmd, "timeout": 10}]}],
        "PostToolUse": [{"matcher": post_matcher, "hooks": [{"type": "command", "command": snap_cmd, "timeout": 10}]}],
        "Stop": [{"hooks": [{"type": "command", "command": snap_cmd, "timeout": 10}]}],
    }


def merge_hooks(target_path, new_hooks):
    data = json.loads(target_path.read_text(encoding="utf-8")) if target_path.exists() else {}
    hooks = data.setdefault("hooks", {})
    added = 0
    for event, entries in new_hooks.items():
        bucket = hooks.setdefault(event, [])
        for entry in entries:
            marker = "coord_guard.py" if "coord_guard.py" in json.dumps(entry) else "auto_snapshot.py"
            if not any(marker in json.dumps(existing) for existing in bucket):
                bucket.append(entry)
                added += 1
    return data, added


def atomic_write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", choices=("claude", "codex"), required=True)
    parser.add_argument("--target", help="Override target settings/hooks JSON path")
    parser.add_argument("--apply", action="store_true", help="Write changes (creates backup)")
    args = parser.parse_args()

    default_target = Path.home() / (".claude/settings.json" if args.harness == "claude" else ".codex/hooks.json")
    target = Path(args.target).expanduser() if args.target else default_target
    entries = build_entries(args.harness)

    if not args.apply:
        print(f"# Dry run for {args.harness} -> {target}")
        print(json.dumps({"hooks": entries}, indent=2))
        print("\nRe-run with --apply to write these entries (backup created automatically).")
        return 0

    if target.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = target.with_name(f"{target.name}.bak-{stamp}")
        shutil.copy2(target, backup)
        print(f"backup: {backup}")

    merged, added = merge_hooks(target, entries)
    atomic_write_json(target, merged)
    print(f"updated: {target} ({added} hook entries added)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
