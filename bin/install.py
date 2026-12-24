#!/usr/bin/env python3
"""Print, install, verify, or uninstall coord-board hooks for Claude Code or Codex.

Dry-run by default: prints the JSON snippet without touching any file.
Pass --apply to write idempotently (creates a backup first).
Pass --uninstall to remove coord-board hook entries (creates a backup first).
Pass --doctor to inspect live configuration and error log status.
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
SKILL_SRC = ROOT / "SKILL.md"


def build_entries(harness):
    py = "python3"
    guard_cmd = f'f="{GUARD}"; [ -f "$f" ] && {py} "$f" {harness}; exit 0'
    snap_cmd = f'f="{AUTO_SNAP}"; [ -f "$f" ] && {py} "$f" {harness}; exit 0'

    if harness == "claude":
        pre_matcher = "Bash|Write|Edit|MultiEdit|NotebookEdit|Skill|mcp__.*"
        post_matcher = "Bash|Write|Edit|MultiEdit|NotebookEdit|.*delegate_task.*|.*invoke_subagent.*|.*task_create.*"
    else:
        pre_matcher = "Bash|apply_patch|mcp__.*"
        post_matcher = "Bash|apply_patch|.*delegate_task.*|.*invoke_subagent.*|.*task_create.*"

    return {
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": guard_cmd, "timeout": 10}]}],
        "PreToolUse": [{"matcher": pre_matcher, "hooks": [{"type": "command", "command": guard_cmd, "timeout": 10}]}],
        "PostToolUse": [{"matcher": post_matcher, "hooks": [{"type": "command", "command": snap_cmd, "timeout": 10}]}],
        "Stop": [{"hooks": [{"type": "command", "command": snap_cmd, "timeout": 10}]}],
    }


def merge_hooks(target_path, new_hooks):
    data = json.loads(target_path.read_text(encoding="utf-8")) if target_path.exists() else {}
    hooks = data.setdefault("hooks", {})
    changed = 0
    for event, entries in new_hooks.items():
        bucket = hooks.setdefault(event, [])
        for entry in entries:
            marker = "coord_guard.py" if "coord_guard.py" in json.dumps(entry) else "auto_snapshot.py"
            idx = next((i for i, existing in enumerate(bucket) if marker in json.dumps(existing)), None)
            if idx is None:
                bucket.append(entry)
                changed += 1
            elif bucket[idx] != entry:
                bucket[idx] = entry
                changed += 1
    return data, changed


def atomic_write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def render_skill_text():
    text = SKILL_SRC.read_text(encoding="utf-8")
    return text.replace("<coord-hybrid>", str(ROOT))


def uninstall_hooks(target_path):
    if not target_path.exists():
        return None, 0
    data = json.loads(target_path.read_text(encoding="utf-8"))
    hooks = data.get("hooks", {})
    removed = 0
    for event in list(hooks.keys()):
        bucket = hooks[event]
        kept = [e for e in bucket if "coord_guard.py" not in json.dumps(e) and "auto_snapshot.py" not in json.dumps(e)]
        removed += len(bucket) - len(kept)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    return data, removed


def run_doctor(harness, target):
    print(f"coord-board doctor ({harness})")
    print(f"  repo root:   {ROOT}")
    print(f"  python:      {os.sys.version.split()[0]}")
    boards_root = Path(os.environ.get("COORD_BOARDS_DIR") or Path.home() / ".local/share/coord/boards").expanduser()
    guard_dir = Path(os.environ.get("COORD_GUARD_DIR") or Path.home() / ".local/share/coord/guard").expanduser()
    print(f"  boards dir:  {boards_root} ({'exists' if boards_root.is_dir() else 'missing'})")
    print(f"  guard dir:   {guard_dir} ({'exists' if guard_dir.is_dir() else 'missing'})")
    err_log = guard_dir / "guard_errors.log"
    if err_log.exists() and err_log.stat().st_size > 0:
        print(f"  guard errs:  PRESENT ({err_log}, {err_log.stat().st_size} bytes)")
    else:
        print("  guard errs:  none")
    if not target.exists():
        print(f"  hooks file:  MISSING ({target})")
        return 1
    raw = target.read_text(encoding="utf-8")
    has_guard = "coord_guard.py" in raw
    has_snap = "auto_snapshot.py" in raw
    print(f"  hooks file:  {target}")
    print(f"  guard hook:  {'present' if has_guard else 'MISSING'}")
    print(f"  snap hook:   {'present' if has_snap else 'MISSING'}")
    if harness == "codex":
        print("  codex note:  confirm [hooks.state] trusted_hash entries in ~/.codex/config.toml.")
    return 0 if (has_guard and has_snap) else 1


def install_skill(harness, skills_dir=None, apply=False):
    default_dir = Path.home() / (".claude/skills/coord-board" if harness == "claude" else ".codex/skills/coord-board")
    dest_dir = Path(skills_dir).expanduser() if skills_dir else default_dir
    dest = dest_dir / "SKILL.md"
    if not apply:
        print(f"# Dry run skill -> {dest} (from {SKILL_SRC}, with <coord-hybrid> resolved to {ROOT})")
        return dest
    dest_dir.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = dest.with_name(f"{dest.name}.bak-{stamp}")
        shutil.copy2(dest, backup)
        print(f"backup: {backup}")
    dest.write_text(render_skill_text(), encoding="utf-8")
    print(f"installed skill: {dest}")
    return dest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", choices=("claude", "codex"), required=True)
    parser.add_argument("--target", help="Override target settings/hooks JSON path")
    parser.add_argument("--install-skill", action="store_true", help="Also install SKILL.md for this harness")
    parser.add_argument("--skills-dir", help="Override destination directory for SKILL.md")
    parser.add_argument("--apply", action="store_true", help="Write changes (creates backup)")
    parser.add_argument("--uninstall", action="store_true", help="Remove coord-board hooks (creates backup)")
    parser.add_argument("--doctor", action="store_true", help="Check live install state and error log")
    args = parser.parse_args(argv)

    default_target = Path.home() / (".claude/settings.json" if args.harness == "claude" else ".codex/hooks.json")
    target = Path(args.target).expanduser() if args.target else default_target

    if args.doctor:
        return run_doctor(args.harness, target)

    if args.uninstall:
        if not target.exists():
            print(f"nothing to uninstall: {target} does not exist")
            return 0
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = target.with_name(f"{target.name}.bak-{stamp}")
        shutil.copy2(target, backup)
        print(f"backup: {backup}")
        cleaned, removed = uninstall_hooks(target)
        atomic_write_json(target, cleaned)
        print(f"uninstalled: {target} ({removed} hook entries removed)")
        return 0

    entries = build_entries(args.harness)

    if not args.apply:
        print(f"# Dry run for {args.harness} -> {target}")
        print(json.dumps({"hooks": entries}, indent=2))
        if args.install_skill:
            install_skill(args.harness, skills_dir=args.skills_dir, apply=False)
        if args.harness == "codex":
            print(
                "\n# Note: Codex requires trusted_hash approval entries in ~/.codex/config.toml\n"
                "# under [hooks.state] before newly added hooks in ~/.codex/hooks.json will run."
            )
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
    if args.install_skill:
        install_skill(args.harness, skills_dir=args.skills_dir, apply=True)
    if args.harness == "codex":
        print("note: approve the new hook entries in ~/.codex/config.toml [hooks.state] (trusted_hash) before relying on Codex guard locking.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
