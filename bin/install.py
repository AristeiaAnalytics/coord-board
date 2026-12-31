#!/usr/bin/env python3
"""Print, install, verify, or uninstall coord-board hooks for Claude Code, Codex, Antigravity and Gemini.

Dry-run by default: prints the JSON snippet without touching any file.
Pass --apply to write idempotently (creates a backup first).
Pass --uninstall to remove coord-board hook entries (creates a backup first).
Pass --doctor to inspect live configuration and error log status.
"""

import argparse
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUARD = ROOT / "hooks" / "coord_guard.py"
AUTO_SNAP = ROOT / "hooks" / "auto_snapshot.py"
SKILL_SRC = ROOT / "SKILL.md"


TARGETS = {
    "claude": ".claude/settings.json",
    "codex": ".codex/hooks.json",
    "antigravity": ".gemini/config/hooks.json",
    "gemini": ".gemini/settings.json",
}
LABEL = "com.coord-board.watch"
GROUPS = ("coord-guard", "coord-snapshot")


def build_entries(harness):
    def command(script, fallback="{}"):
        if os.name == "nt":
            script_posix = str(script).replace("\\", "/")
            cmd = f'python "{script_posix}" {harness}'
        else:
            cmd = shlex.join([sys.executable, "-B", str(script), harness])
            if harness == "antigravity":
                shell = f"if [ -f {shlex.quote(str(script))} ]; then {cmd}; else echo '{fallback}'; fi; exit 0"
                cmd = shlex.join(["/bin/sh", "-c", shell])
            else:
                cmd = f'[ -f {shlex.quote(str(script))} ] && {cmd}; exit 0'
        return {"type": "command", "command": cmd, "timeout": 10000 if harness == "gemini" else 10}

    guard, snap = command(GUARD), command(AUTO_SNAP)
    if harness == "antigravity":
        return {
            "coord-guard": {
                "PreInvocation": [guard],  # Delivers pending snapshot notices once.
                "PreToolUse": [{"matcher": "*", "hooks": [command(GUARD, '{"decision":"allow"}')]}],
            },
            "coord-snapshot": {
                "PostToolUse": [{"matcher": "*", "hooks": [snap]}],
                "Stop": [snap],
            },
        }

    dispatch = ".*delegate_task.*|.*invoke_subagent.*|.*task_create.*|.*spawn_agent.*"
    if harness == "gemini":
        matcher = f"write_file|replace|run_shell_command|invoke_agent|mcp_t3.*|{dispatch}"
        return {
            "BeforeAgent": [{"hooks": [guard]}],
            "BeforeTool": [{"matcher": matcher, "hooks": [guard]}],
            "AfterTool": [{"matcher": matcher, "hooks": [snap]}],
            "AfterAgent": [{"hooks": [snap]}],
        }

    edits = "Bash|Write|Edit|MultiEdit|NotebookEdit|Agent|Task" if harness == "claude" else "Bash|apply_patch"
    return {
        "UserPromptSubmit": [{"hooks": [guard]}],
        "PreToolUse": [{"matcher": f"{edits}|Skill|mcp__.*|{dispatch}", "hooks": [guard]}],
        "PostToolUse": [{"matcher": f"{edits}|{dispatch}", "hooks": [snap]}],
        "Stop": [{"hooks": [snap]}],
    }


def coord_command(entry):
    if not isinstance(entry, dict):
        return False
    cmd = str(entry.get("command", ""))
    if not re.search(r"(?<![\w.-])(?:coord_guard|auto_snapshot)\.py(?![\w.-])", cmd):
        return False
    return ("coord_guard.py" in cmd or str(AUTO_SNAP) in cmd or "coord-0.1.0" in cmd
            or "/coord-hybrid/" in cmd or "/coord-board/" in cmd
            or bool(re.search(r"\b(?:claude|codex|antigravity|gemini)\b", cmd)))


def remove_entries(events):
    """Remove our commands without discarding siblings in the same matcher."""
    removed = 0
    for event, bucket in list(events.items()):
        if not isinstance(bucket, list):
            continue
        kept = []
        for entry in bucket:
            if not isinstance(entry, dict):
                kept.append(entry)
                continue
            commands = entry.get("hooks", [entry])
            if not isinstance(commands, list):
                kept.append(entry)
                continue
            remaining = [c for c in commands if not coord_command(c)]
            if len(remaining) == len(commands):
                kept.append(entry)
            else:
                removed += len(commands) - len(remaining)
                if remaining:
                    kept.append({**entry, "hooks": remaining})
        if bucket and not kept:
            del events[event]
        else:
            events[event] = kept
    return removed


def strip_hooks(data, grouped):
    if not grouped:
        return remove_entries(data.get("hooks", {}))
    removed = 0
    for group in GROUPS:
        if group in data:
            removed += remove_entries(data[group])
            if not data[group]:
                del data[group]
    return removed


def merge_hooks(target_path, new_hooks):
    data = json.loads(target_path.read_text(encoding="utf-8")) if target_path.exists() else {}
    grouped = "coord-guard" in new_hooks
    before = json.dumps(data, sort_keys=True)
    strip_hooks(data, grouped)
    added = 0
    for key, events in (new_hooks if grouped else {"hooks": new_hooks}).items():
        target = data.setdefault(key, {})
        for event, entries in events.items():
            target.setdefault(event, []).extend(entries)
            added += len(entries)
    return data, 0 if json.dumps(data, sort_keys=True) == before else added


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def atomic_write_json(path, data):
    atomic_write(path, (json.dumps(data, indent=2) + "\n").encode("utf-8"))


def render_skill_text():
    text = SKILL_SRC.read_text(encoding="utf-8")
    return text.replace("<coord-board>", str(ROOT))


def uninstall_hooks(target_path):
    if not target_path.exists():
        return None, 0
    data = json.loads(target_path.read_text(encoding="utf-8"))
    removed = strip_hooks(data, any(group in data for group in GROUPS))
    return data, removed


def plist_target():
    return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def launchd(path, apply, uninstall, no_load):
    root = Path.home() / ".local/share/coord/boards"
    # Watch existing boards explicitly because recursive notifications are not guaranteed.
    config = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-B", str(AUTO_SNAP), "--scan"],
        "WatchPaths": [str(root), *map(str, sorted(root.glob("*/BOARD.md")))],
        "RunAtLoad": True,
    }
    content = plistlib.dumps(config)
    if not apply:
        print(f"# Dry run: {'uninstall' if uninstall else 'install'} {path} (use --apply)")
        if not uninstall:
            print(content.decode())
        return 0
    if path.exists():
        if plistlib.loads(path.read_bytes()).get("Label") != LABEL:
            raise ValueError(f"refusing to replace unrelated plist: {path}")
        if not no_load:
            subprocess.run(["launchctl", "unload", str(path)], check=False)
    if uninstall:
        path.unlink(missing_ok=True)
        print(f"uninstalled: {path}")
    else:
        atomic_write(path, content)
        if not no_load:
            subprocess.run(["launchctl", "load", str(path)], check=True)
        print(f"installed: {path}")
    return 0


def check_codex_trust(hooks_path, config_path=None):
    """Return list of untrusted or disabled coord-board hook keys in ~/.codex/config.toml."""
    import tomllib

    cfg = config_path or (Path.home() / ".codex" / "config.toml")
    if not hooks_path.exists():
        return []
    hooks_data = json.loads(hooks_path.read_text(encoding="utf-8")).get("hooks", {})
    if not cfg.exists():
        state = {}
    else:
        state = (tomllib.loads(cfg.read_text(encoding="utf-8")).get("hooks") or {}).get("state") or {}
    event_map = {
        "UserPromptSubmit": "user_prompt_submit",
        "PreToolUse": "pre_tool_use",
        "PostToolUse": "post_tool_use",
        "Stop": "stop",
    }
    issues = []
    for ev, groups in hooks_data.items():
        snake = event_map.get(ev, ev.lower())
        for gi, group in enumerate(groups if isinstance(groups, list) else []):
            for hi, entry in enumerate(group.get("hooks", []) if isinstance(group, dict) else []):
                if coord_command(entry):
                    key = f"{hooks_path}:{snake}:{gi}:{hi}"
                    st = state.get(key)
                    if not isinstance(st, dict) or not st.get("trusted_hash"):
                        issues.append(f"untrusted: {ev}[{gi}][{hi}]")
                    elif st.get("enabled") is False:
                        issues.append(f"disabled: {ev}[{gi}][{hi}]")
    return issues


def run_doctor(harness, target, plist_path=None, codex_config=None):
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
    plist = plist_path or plist_target()
    print(f"  launchd:     {'present' if plist.is_file() else 'missing'} ({plist})")
    if not target.exists():
        print(f"  hooks file:  MISSING ({target})")
        return 1
    raw = target.read_text(encoding="utf-8")
    data = json.loads(raw)
    grouped = harness == "antigravity"
    hooks = data if grouped else data.get("hooks", {})
    if "coord-0.1.0" in json.dumps(hooks):
        print("  WARNING: retired coord-0.1.0 hook reference; re-run installer with --apply")
    expected = build_entries(harness)
    missing = []
    for key, events in (expected if grouped else {"hooks": expected}).items():
        for event, entries in events.items():
            script = GUARD if GUARD.name in json.dumps(entries) else AUTO_SNAP
            bucket = data.get(key, {}).get(event, [])
            bucket_norm = json.dumps(bucket).replace("\\\\", "/").replace("\\", "/")
            script_norm = str(script).replace("\\", "/")
            if script_norm not in bucket_norm:
                missing.append((event, script))
                print(f"  MISSING or outdated: {event} ({script.name})")
    has_guard = all(script != GUARD for _, script in missing)
    has_snap = all(script != AUTO_SNAP for _, script in missing)
    print(f"  hooks file:  {target}")
    print(f"  guard hook:  {'present' if has_guard else 'MISSING'}")
    print(f"  snap hook:   {'present' if has_snap else 'MISSING'}")
    codex_issues = []
    if harness == "codex":
        codex_issues = check_codex_trust(target, config_path=codex_config)
        if codex_issues:
            print(f"  codex trust: MISSING ({', '.join(codex_issues)})")
            print("  codex note:  approve these hook entries in Codex so [hooks.state] trusted_hash is recorded.")
        else:
            print("  codex trust: ok")
    return 0 if (has_guard and has_snap and not codex_issues) else 1


def backup_file(path):
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns()}"
    backup = path.with_name(f"{path.name}.bak-{stamp}")
    shutil.copy2(path, backup)
    print(f"backup: {backup}")


def install_skill(harness, skills_dir=None, apply=False):
    default_dir = Path.home() / Path(TARGETS[harness]).parent / "skills/coord-board"
    dest_dir = Path(skills_dir).expanduser() if skills_dir else default_dir
    dest = dest_dir / "SKILL.md"
    if not apply:
        print(f"# Dry run skill -> {dest} (from {SKILL_SRC}, with <coord-board> resolved to {ROOT})")
        return dest
    dest_dir.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        backup_file(dest)
    dest.write_text(render_skill_text(), encoding="utf-8")
    print(f"installed skill: {dest}")
    return dest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", choices=tuple(TARGETS))
    parser.add_argument("--target", help="Override target settings/hooks JSON path")
    parser.add_argument("--install-skill", action="store_true", help="Also install SKILL.md for this harness")
    parser.add_argument("--skills-dir", help="Override destination directory for SKILL.md")
    parser.add_argument("--apply", action="store_true", help="Write changes (creates backup)")
    parser.add_argument("--uninstall", action="store_true", help="Remove coord-board hooks (creates backup)")
    parser.add_argument("--doctor", action="store_true", help="Check live install state and error log")
    watcher = parser.add_mutually_exclusive_group()
    watcher.add_argument("--install-launchd", action="store_true", help="Preview watcher; --apply to install")
    watcher.add_argument("--uninstall-launchd", action="store_true", help="Preview removal; --apply to uninstall")
    parser.add_argument("--plist-path", help="Override launch agent path")
    parser.add_argument("--no-load", action="store_true", help="Skip launchctl unload/load")
    args = parser.parse_args(argv)

    plist = Path(args.plist_path).expanduser() if args.plist_path else plist_target()
    if args.doctor:
        if args.harness:
            target = Path(args.target).expanduser() if args.target else Path.home() / TARGETS[args.harness]
            return run_doctor(args.harness, target, plist)
        if args.target:
            parser.error("--target requires --harness")
        return max(run_doctor(name, Path.home() / file, plist) for name, file in TARGETS.items())
    if args.install_launchd or args.uninstall_launchd:
        try:
            return launchd(plist, args.apply, args.uninstall_launchd, args.no_load)
        except (OSError, ValueError, plistlib.InvalidFileException, subprocess.CalledProcessError) as exc:
            print(f"launchd: {exc}", file=sys.stderr)
            return 1
    if not args.harness:
        parser.error("--harness is required for hook installation or removal")
    target = Path(args.target).expanduser() if args.target else Path.home() / TARGETS[args.harness]

    if args.uninstall:
        if not target.exists():
            print(f"nothing to uninstall: {target} does not exist")
            return 0
        cleaned, removed = uninstall_hooks(target)
        if removed:
            backup_file(target)
            atomic_write_json(target, cleaned)
        print(f"uninstalled: {target} ({removed} hook entries removed)")
        return 0

    entries = build_entries(args.harness)

    if not args.apply:
        print(f"# Dry run for {args.harness} -> {target}")
        print(json.dumps(entries if args.harness == "antigravity" else {"hooks": entries}, indent=2))
        if args.install_skill:
            install_skill(args.harness, skills_dir=args.skills_dir, apply=False)
        if args.harness == "codex":
            print(
                "\n# Note: Codex requires trusted_hash approval entries in ~/.codex/config.toml\n"
                "# under [hooks.state] before newly added hooks in ~/.codex/hooks.json will run."
            )
        print("\nRe-run with --apply to write these entries (backup created automatically).")
        return 0

    merged, added = merge_hooks(target, entries)
    if added:
        if target.exists():
            backup_file(target)
        atomic_write_json(target, merged)
    print(f"updated: {target} ({added} hook entries installed)" if added else f"unchanged: {target}")
    if args.install_skill:
        install_skill(args.harness, skills_dir=args.skills_dir, apply=True)
    if args.harness == "codex":
        print("note: approve the new hook entries in ~/.codex/config.toml [hooks.state] (trusted_hash) before relying on Codex guard locking.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
