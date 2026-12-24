#!/usr/bin/env python3
"""Auto-snapshot hook and CLI for Hybrid Coord boards (side-by-side pilot).

Usage:
  auto_snapshot.py claude|codex|gemini|antigravity   # hook mode (reads JSON on stdin)
  auto_snapshot.py --scan                            # one-shot scan (for launchd WatchPaths)

What it does:
  1. In hook mode, exits immediately (~1 ms) unless the session has a coord guard lock file.
     Normal solo chats never touch the boards directory.
  2. When a worker dispatch/completion tool runs (`delegate_task` or `task_status`), records
     `<guard_dir>/<session_id>.last_dispatch`.
  3. Scans `<boards_dir>/*/BOARD.md`. Only for boards where `BOARD.md` is newer than
     `HANDOFF.md` (or `HANDOFF.md` is missing), runs `snapshot.py` atomically and collects
     any validation warnings.
  4. On `Stop` (or `PostToolUse` after a dispatch), if `.last_dispatch` is newer than every
     `BOARD.md` mtime, returns a 1-line reminder to update `BOARD.md`.

Never blocks a tool call; always exits 0 in hook mode.
"""

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN_DIR = HERE.parent / "bin"
sys.path.insert(0, str(BIN_DIR if BIN_DIR.is_dir() else HERE))
import snapshot  # noqa: E402

HOME = Path.home()
DEFAULT_DISPATCH_PATTERNS = ("delegate_task", "invoke_subagent", "task_create", "spawn_agent")


def is_dispatch_tool(tool_name):
    if not tool_name:
        return False
    extra = os.environ.get("COORD_DISPATCH_TOOLS", "")
    patterns = list(DEFAULT_DISPATCH_PATTERNS) + [p.strip() for p in extra.split(",") if p.strip()]
    low = tool_name.lower()
    return any(p.lower() in low for p in patterns)


def state_dir():
    return Path(os.environ.get("COORD_GUARD_DIR") or HOME / ".local/share/coord/guard")


def boards_dir():
    return Path(os.environ.get("COORD_BOARDS_DIR") or HOME / ".local/share/coord/boards")


def session_file(sid, suffix="", harness=""):
    key = f"{harness}:{sid}" if harness else sid
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", sid)[:40] + "_" + digest + suffix
    return state_dir() / safe


def is_coord_session(sid, harness=""):
    if not sid:
        return False
    for p in (
        session_file(sid, harness=""),
        session_file(sid, harness=harness),
        state_dir() / (re.sub(r"[^A-Za-z0-9_-]", "_", sid)[:120]),
    ):
        try:
            val = p.read_text(encoding="utf-8").strip()
            if val:
                return True
        except (OSError, UnicodeError):
            continue
    return False


def read_ts(path):
    try:
        return float(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError, UnicodeError):
        return 0.0


def write_ts(path, ts):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_suffix(f".tmp{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"{ts:.3f}")
    os.replace(tmp, path)


PARENT_LINE_RE = re.compile(r"^\s*-\s*\*\*Parent umbrella:\*\*\s*(.+?)\s*$", re.M)


def parse_parent_umbrella(text):
    m = PARENT_LINE_RE.search(text)
    if not m:
        return None
    raw = m.group(1).strip().strip("`")
    if raw.lower() in ("", "none", "n/a", "—", "-"):
        return None
    return Path(os.path.expanduser(raw))


MANIFEST_RE = re.compile(r"^\s*-\s*Manifest:\s*(sha256:[0-9a-f]{64})\s*$", re.M)


def rollup_manifest(children):
    payload = "\n".join(f"{c['slug']}:{c['source_hash']}" for c in sorted(children, key=lambda x: x["slug"]))
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def read_rollup_manifest(rollup_path):
    try:
        text = Path(rollup_path).read_text(encoding="utf-8")
    except OSError:
        return None
    m = MANIFEST_RE.search(text)
    return m.group(1) if m else None


def render_rollup(parent_board, children):
    now = time.strftime("%Y-%m-%d %H:%M %Z")
    manifest = rollup_manifest(children)
    lines = [
        "# ROLLUP",
        "",
        f"- Generated: {now}",
        f"- Umbrella board: `{parent_board}`",
        f"- Manifest: {manifest}",
        "- Auto-generated from child boards' `BOARD.md` / `HANDOFF.md` (read-only view).",
        "",
        "| Group | Doing | Review | Blocked | Todo | Done | Warnings | Board modified | Handoff |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    if not children:
        lines.append("| (no child boards) | 0 | 0 | 0 | 0 | 0 | 0 | — | — |")
    for c in sorted(children, key=lambda x: x["slug"]):
        counts = c["counts"]
        lines.append(
            f"| {c['slug']} | {counts['Doing']} | {counts['Review']} | {counts['Blocked']} | "
            f"{counts['Todo']} | {counts['Done']} | {c['warning_count']} | {c['board_modified']} | `{c['handoff_path']}` |"
        )
    lines.append("")
    return "\n".join(lines)


def scan_boards(bdir=None, reason="auto-snapshot", bound_board=None):
    """Regenerate stale HANDOFF.md and umbrella ROLLUP.md files using content hashes.

    Returns (updated_paths, warnings, newest_board_mtime).
    """
    root = Path(bdir) if bdir is not None else boards_dir()
    if not root.is_dir():
        return [], [], 0.0

    updated = []
    all_warnings = []
    newest_mtime = 0.0
    bound_resolved = Path(bound_board).resolve() if bound_board else None
    children_by_parent = {}
    all_board_dirs = []

    for board_path in sorted(root.glob("*/BOARD.md")):
        all_board_dirs.append(board_path.resolve())
        try:
            bm = board_path.stat().st_mtime
        except OSError:
            continue
        if bound_resolved is None or board_path.resolve() == bound_resolved:
            if bm > newest_mtime:
                newest_mtime = bm

        try:
            text = board_path.read_text(encoding="utf-8")
        except OSError as exc:
            all_warnings.append(f"{board_path.parent.name}: cannot read BOARD.md ({exc})")
            continue

        board_hash = snapshot.content_hash(text)
        handoff_path = board_path.parent / "HANDOFF.md"
        existing_hash = snapshot.read_handoff_source_hash(handoff_path)

        sections = snapshot.parse_sections(text)
        jobs, parse_warnings = snapshot.parse_jobs(sections.get("Jobs", ""))
        warnings = snapshot.validate(sections, jobs, parse_warnings)

        if existing_hash != board_hash:
            repos = snapshot.parse_repos_from_board(text)
            content = snapshot.render(
                board_path, sections, jobs, warnings, repos, reason, 15, board_mtime=bm, source_hash=board_hash
            )
            try:
                latest_text = board_path.read_text(encoding="utf-8")
                if snapshot.content_hash(latest_text) != board_hash:
                    all_warnings.append(f"{board_path.parent.name}: BOARD.md changed during snapshot; will refresh next scan")
                else:
                    snapshot.atomic_write(handoff_path, content)
                    updated.append(str(handoff_path))
                    for w in warnings:
                        all_warnings.append(f"{board_path.parent.name}: {w}")
            except OSError as exc:
                all_warnings.append(f"{board_path.parent.name}: cannot write HANDOFF.md ({exc})")

        parent = parse_parent_umbrella(text)
        if parent is not None and parent.parent.is_dir():
            counts = {s: 0 for s in snapshot.STATUSES}
            for job in jobs:
                if job["status"] in counts:
                    counts[job["status"]] += 1
            bm_str = time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(bm))
            children_by_parent.setdefault(parent.resolve(), []).append(
                {
                    "slug": board_path.parent.name,
                    "counts": counts,
                    "warning_count": len(warnings),
                    "board_modified": bm_str,
                    "handoff_path": handoff_path,
                    "source_hash": board_hash,
                }
            )

    # Also refresh any existing ROLLUP.md whose child boards were all removed
    for board_path in all_board_dirs:
        if (board_path.parent / "ROLLUP.md").exists() and board_path not in children_by_parent:
            children_by_parent[board_path] = []

    for parent_board, children in sorted(children_by_parent.items(), key=lambda item: str(item[0])):
        rollup_path = parent_board.parent / "ROLLUP.md"
        manifest = rollup_manifest(children)
        if read_rollup_manifest(rollup_path) == manifest:
            continue
        try:
            snapshot.atomic_write(rollup_path, render_rollup(parent_board, children))
            updated.append(str(rollup_path))
        except OSError as exc:
            all_warnings.append(f"{parent_board.parent.name}: cannot write ROLLUP.md ({exc})")

    return updated, all_warnings, newest_mtime


def build_messages(updated, warnings, dispatch_stale):
    parts = []
    if warnings:
        sample = "; ".join(warnings[:3])
        extra = f" (+{len(warnings) - 3} more)" if len(warnings) > 3 else ""
        parts.append(f"Auto-snapshot warning: {sample}{extra}")
    if dispatch_stale:
        parts.append("Reminder: a worker was dispatched since BOARD.md was last updated. Update BOARD.md before finishing.")
    return " | ".join(parts)


def handle_hook(harness, payload, now=None):
    if harness == "antigravity":
        sid = str(payload.get("conversationId") or "")
        root = payload.get("rootConversationId")
        if not sid or (root and root != sid):
            return None
        event = "PostToolUse" if isinstance(payload.get("toolCall"), dict) else "Stop"
        call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        tool = str(call.get("name") or "")
    else:
        sid = str(payload.get("session_id") or "")
        if not sid or payload.get("agent_id"):
            return None
        event = str(payload.get("hook_event_name") or "")
        tool = str(payload.get("tool_name") or "")

    if not is_coord_session(sid, harness=harness):
        return None

    now_ts = time.time() if now is None else float(now)
    dispatch_file = session_file(sid, ".last_dispatch", harness=harness)
    bound_file = session_file(sid, ".board", harness=harness)
    bound_board = ""
    try:
        bound_board = bound_file.read_text(encoding="utf-8").strip()
    except OSError:
        bound_board = ""

    if event in ("PostToolUse", "AfterTool") and is_dispatch_tool(tool):
        write_ts(dispatch_file, now_ts)

    reason = f"auto-snapshot ({event.lower() or 'hook'})"
    updated, warnings, newest_mtime = scan_boards(reason=reason, bound_board=bound_board or None)

    dispatch_ts = read_ts(dispatch_file)
    dispatch_stale = event in ("Stop", "AfterAgent") and dispatch_ts > newest_mtime > 0

    msg = build_messages(updated, warnings, dispatch_stale)
    if not msg:
        return None

    if harness == "gemini":
        return {"hookSpecificOutput": {"hookEventName": event or "AfterTool", "additionalContext": msg}}
    if harness == "antigravity":
        return {"additionalContext": msg}
    if event == "Stop":
        return {"systemMessage": msg}
    return {"hookSpecificOutput": {"hookEventName": event or "PostToolUse", "additionalContext": msg}}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if "--scan" in args:
        updated, warnings, _ = scan_boards(reason="auto-snapshot (scan)")
        print(f"auto_snapshot: updated {len(updated)} handoff(s), {len(warnings)} warning(s)")
        for w in warnings:
            print(f"warning: {w}")
        return 1 if warnings else 0

    harness = args[0] if args else "claude"
    try:
        raw = sys.stdin.read()
        out = handle_hook(harness, json.loads(raw))
        if out is not None:
            print(json.dumps(out))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
