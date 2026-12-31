#!/usr/bin/env python3
"""coord-board accidental role-drift guard (NOT a security sandbox).

Usage: coord_guard.py claude|codex|antigravity|gemini

Use your harness's native permissions/sandbox for real security boundaries.
Features:
  1. Expiring overrides: `coord hands-on 30m: <reason>` (alias: `coord unlock 30m: <reason>`,
     default 30m, clamped 1m..4h) plus immediate `coord delegate-only` (alias: `coord lock`).
     Logs timestamp, session, expiry, and reason to STATE_DIR/unlocks.log (0600).
  2. Prompt-count reminders (`<sid>.wakes`) while locked: gentle snapshot nudge at 12-14
     and compact/hand-off reminder at 15+. (Measures prompt count, not token usage.)
  3. Visible DEGRADED diagnostic logged to STATE_DIR/guard_errors.log (0600) if a locked
     session hits an internal exception.
"""
from datetime import datetime, timezone
import fnmatch
import hashlib
import json
import os
import re
import shlex
import sys
import time
import traceback
from pathlib import Path

try:
    import fcntl
except ImportError:  # Non-POSIX hosts
    fcntl = None

HOME = os.path.expanduser("~")
STATE_DIR = os.environ.get("COORD_GUARD_DIR") or os.path.join(HOME, ".local/share/coord/guard")
UNLOCK_LOG = os.path.join(STATE_DIR, "unlocks.log")
DEFAULT_UNLOCK_SECONDS = 30 * 60
WAKE_WARN = 12
WAKE_STOP = 15
TOKEN_WARN = 110_000
TOKEN_STOP = 140_000
TRANSCRIPT_TAIL_BYTES = 512 * 1024
HARNESSES = ("claude", "codex", "antigravity", "gemini")
DEFAULT_DISPATCH_PATTERNS = ("delegate_task", "invoke_subagent", "task_create", "spawn_agent", "invoke_agent")

MESSAGE = (
    "Coordinator chat: do not do worker jobs here. Dispatch a worker, then read its receipt. "
    "For one tiny direct override, the owner can type: coord unlock 30m: <reason>"
)
ROTATE_MESSAGE = (
    "Coordinator rotation limit reached ({reason}). This thread is hard-locked for rotation: "
    "only BOARD.md/record edits, snapshot.py/mindmap.py, and t3_thread_launch are allowed. "
    "Update BOARD.md, run snapshot.py --archive-done, and launch a fresh replacement coordinator "
    "with t3_thread_launch (/coord <slug>) now."
)
LEAD_NUDGE_MASTER = (
    "Master coordinator check: this board lists multiple Lead boards/groups, and this thread has not "
    "launched a Lead thread (t3_thread_launch). Route ongoing workstreams and ticket-level builds through "
    "persistent Lead threads instead of dispatching disposable workers directly here; keep direct "
    "delegate_task calls only for quick Stage 0 recon or a single-workstream job."
)
LEAD_NUDGE_STREAMS = (
    "Lead-thread check: {n} direct worker dispatches from this coordinator with no Lead thread "
    "(t3_thread_launch). If this has grown beyond Stage 0 recon or a single workstream, launch one "
    "persistent Lead thread per workstream and route builds through those Leads."
)
MASTER_BOARD_HEADING = re.compile(r"^##\s+(?:Lead boards|Groups)\b", re.I | re.M)
LEAD_LAUNCH_PATTERN = "t3_thread_launch"

EDIT_TOOLS = {
    "Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch", "write_file", "edit_file",
    "replace", "write_to_file", "replace_file_content", "multi_replace_file_content",
}
SHELL_TOOLS = {"Bash", "shell", "exec_command", "run_command", "run_shell_command"}
PATH_KEYS = ("file_path", "notebook_path", "path", "Path", "TargetFile", "AbsolutePath", "FilePath", "target_file")

START = re.compile(r"^(?:\[\$coord(?:-hybrid|-board)?\]\([^)]*\)|[/$]coord(?:-hybrid|-board)?(?![\w./-]))", re.I)
RELOCK = re.compile(r"^[/$]?coord[ -](?:lock|delegate-only)$", re.I)
UNLOCK = re.compile(
    r"^[/$]?coord[ -](?:unlock|hands-on)(?:\s+(\d+)\s*([mh]))?(?:\s*:\s*(.*))?$",
    re.I,
)
PASTE_TAG = re.compile(r"^\s*<pasted_content[^>]*>\s*")
ERROR_LOG = os.path.join(STATE_DIR, "guard_errors.log")


# ---------------------------------------------------------------- state

def state_path(sid, suffix="", harness="", state_dir=STATE_DIR):
    key = f"{harness}:{sid}" if harness else sid
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", sid)[:40] + "_" + digest + suffix
    return os.path.join(state_dir, safe)


def find_session_lock(sid, state_dir=STATE_DIR):
    """Resolve only exact session keys, including legacy raw and sanitised names."""
    if not sid or "\x00" in sid:
        return None
    candidates = [Path(state_path(sid, harness=h, state_dir=state_dir)) for h in ("", *HARNESSES)]
    if Path(sid).name == sid and sid not in (".", ".."):
        candidates.append(Path(state_dir) / sid)
    candidates.append(Path(state_dir) / re.sub(r"[^A-Za-z0-9_-]", "_", sid)[:120])
    for path in dict.fromkeys(candidates):
        try:
            if not path.is_file():
                continue
            with path.open(encoding="utf-8") as fh:
                mode = fh.read(128).strip()
            if mode in ("locked", "unlocked") or mode.startswith("unlocked:"):
                return path
        except (OSError, UnicodeError):
            continue
    return None


def is_dispatch_tool(tool_name):
    extra = os.environ.get("COORD_DISPATCH_TOOLS", "").split(",")
    patterns = (*DEFAULT_DISPATCH_PATTERNS, *(p.strip() for p in extra if p.strip()))
    return tool_name in ("Agent", "Task") or any(p.lower() in tool_name.lower() for p in patterns)


def is_lead_launch_tool(tool_name, args=None):
    if LEAD_LAUNCH_PATTERN in tool_name.lower():
        return True
    if "tool_call" in tool_name.lower() and isinstance(args, dict):
        return LEAD_LAUNCH_PATTERN in str(args.get("name") or "").lower()
    return False


def is_master_board(board_path):
    """True if board_path points to a master board with a Lead boards / Groups section."""
    if not board_path:
        return False
    try:
        text = Path(board_path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return bool(MASTER_BOARD_HEADING.search(text))


def latest_tokens(harness, transcript_path):
    """Best-effort latest context token count from the tail of a session transcript."""
    if not transcript_path or not isinstance(transcript_path, str):
        return 0
    try:
        size = os.path.getsize(transcript_path)
        if size <= 0:
            return 0
        with open(transcript_path, "rb") as fh:
            if size > TRANSCRIPT_TAIL_BYTES:
                fh.seek(-TRANSCRIPT_TAIL_BYTES, os.SEEK_END)
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return 0
    for line in reversed(tail.splitlines()):
        if not line or line[0] != "{":
            continue
        if harness == "codex" and '"token_count"' not in line:
            continue
        if harness == "antigravity" and '"PLANNER_RESPONSE"' not in line:
            continue
        if harness == "claude" and '"usage"' not in line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if harness == "codex":
            payload = obj.get("payload") or {}
            if payload.get("type") == "token_count":
                usage = (payload.get("info") or {}).get("last_token_usage") or {}
                tok = int(usage.get("input_tokens") or 0)
                if tok > 0:
                    return tok
        elif harness == "antigravity":
            if obj.get("type") == "PLANNER_RESPONSE":
                tok = int(obj.get("input_tokens") or 0) + int(obj.get("cache_read_tokens") or 0)
                if tok > 0:
                    return tok
        elif harness == "claude":
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
            if usage:
                tok = (
                    int(usage.get("input_tokens") or 0)
                    + int(usage.get("cache_read_input_tokens") or 0)
                    + int(usage.get("cache_creation_input_tokens") or 0)
                )
                if tok > 0:
                    return tok
    return 0


def is_rotation_tool(tool, args, cwd, bound_board=None):
    """True when a tool is allowed while hard-locked for rotation (board update, snapshot, launch)."""
    tl = tool.lower()
    if any(p in tl for p in ("t3_thread_launch", "t3_thread_send", "t3_thread_list", "tool_search")):
        return True
    if "tool_call" in tl and isinstance(args, dict):
        inner = str(args.get("name") or "").lower()
        return inner in ("t3_thread_launch", "t3_thread_send", "t3_thread_list")
    if tool in EDIT_TOOLS:
        return edit_allowed(tool, args, cwd, bound_board=bound_board)
    if tool in SHELL_TOOLS:
        cmd = args.get("command") or args.get("CommandLine") or ""
        cmd = " ".join(map(shlex.quote, map(str, cmd))) if isinstance(cmd, list) else str(cmd)
        if denied_command(cmd, args.get("Cwd") or args.get("workdir") or cwd):
            return False
        return bool(re.search(r"\b(snapshot|mindmap)\.py\b", cmd))
    return False


def _note_missing_transcript(sid, harness):
    """Log once per locked session when a harness omits transcript_path."""
    if not sid or read_state(sid, ".missing_tp"):
        return
    write_state(sid, "1", ".missing_tp")
    append_private_file(
        ERROR_LOG,
        f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} [{harness}] "
        f"missing transcript_path for locked session {sid}; falling back to wake cap ({WAKE_STOP}) only.\n",
    )


def rotation_check(sid, harness, d):
    """Return ('block'|'warn'|'', message) for coordinator rotation limits."""
    tp = d.get("transcript_path") or d.get("transcriptPath") or ""
    if not tp:
        _note_missing_transcript(sid, harness)
    tok = latest_tokens(harness, tp)
    if tok >= TOKEN_STOP:
        return "block", ROTATE_MESSAGE.format(reason=f"~{tok:,} tokens, cap {TOKEN_STOP:,}")
    try:
        wakes = int(read_state(sid, ".wakes") or 0)
    except ValueError:
        wakes = 0
    if wakes >= WAKE_STOP:
        return "block", ROTATE_MESSAGE.format(reason=f"wake {wakes}, cap {WAKE_STOP}")
    if tok >= TOKEN_WARN:
        return "warn", f"Snapshot/rotation soon (~{tok:,} tokens; hard-locks for rotation at {TOKEN_STOP:,})."
    return "", ""


def lead_nudge(sid, bound_board=None):
    """Non-blocking reminder when a locked coordinator fans out direct workers without Leads."""
    if read_state(sid, ".has_leads"):
        return ""
    try:
        count = int(read_state(sid, ".dispatches") or 0)
    except ValueError:
        return ""
    if is_master_board(bound_board):
        return LEAD_NUDGE_MASTER if count >= 2 and count % 2 == 0 else ""
    if count >= 3 and count % 3 == 0:
        return LEAD_NUDGE_STREAMS.format(n=count)
    return ""


def record_turn(sid, call_id=None):
    """Count dispatches independently of prompts. Serialise concurrent hook processes.

    Returns True when the dispatch count was incremented, False if skipped/deduplicated.
    """
    lock = find_session_lock(sid)
    if not lock:
        return False
    with lock.open(encoding="utf-8") as fh:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX)
        if fh.read(128).strip() != "locked":
            return False
        if call_id:
            key = hashlib.sha256(str(call_id).encode()).hexdigest()[:16]
            recent = read_state(sid, ".recent").split()
            if key in recent:
                return False
            write_state(sid, " ".join([key, *recent[:6]]), ".recent")
        count = int(read_state(sid, ".dispatches") or 0)
        write_state(sid, str(count + 1), ".dispatches")
        return True


def ensure_private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def append_private_file(path, text):
    ensure_private_dir(os.path.dirname(path))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(text)


def log_error(harness, exc):
    try:
        append_private_file(
            ERROR_LOG,
            f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} [{harness}] "
            f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}\n",
        )
    except OSError:
        pass


def read_state(sid, suffix=""):
    try:
        base = find_session_lock(sid) or state_path(sid)
        with open(str(base) + suffix, encoding="utf-8") as f:
            return f.read(4096 if suffix == ".board" else 128).strip()
    except (OSError, UnicodeError):
        return ""


def write_state(sid, value, suffix=""):
    ensure_private_dir(STATE_DIR)
    tmp = state_path(sid, f".tmp{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value)
    base = find_session_lock(sid) or state_path(sid)
    os.replace(tmp, str(base) + suffix)


def log_unlock(sid, duration_s, expires_at, reason):
    entry = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "session_id": sid,
        "duration_seconds": duration_s,
        "expires_at": datetime.fromtimestamp(expires_at, tz=timezone.utc).isoformat(timespec="seconds"),
        "reason": (reason or "").strip()[:240],
    }
    append_private_file(UNLOCK_LOG, json.dumps(entry) + "\n")


def effective_mode(sid, now=None):
    """Returns 'locked', 'unlocked', or '' (not a coord session). Auto-relocks expired unlocks."""
    raw = read_state(sid)
    if not raw:
        return ""
    if raw == "locked":
        return "locked"
    if raw.startswith("unlocked:"):
        now_ts = time.time() if now is None else now
        try:
            exp = float(raw.split(":", 1)[1])
        except ValueError:
            write_state(sid, "locked")
            return "locked"
        if now_ts >= exp:
            write_state(sid, "locked")
            return "locked"
        return "unlocked"
    return raw


def parse_unlock(prompt):
    m = UNLOCK.match(prompt.strip())
    if not m:
        return None
    qty, unit, reason = m.group(1), m.group(2), m.group(3)
    if qty and unit:
        seconds = int(qty) * (3600 if unit.lower() == "h" else 60)
    else:
        seconds = DEFAULT_UNLOCK_SECONDS
    seconds = max(60, min(seconds, 4 * 3600))  # clamp 1m..4h
    return seconds, (reason or "unspecified").strip()


def bump_wake(sid):
    n = int(read_state(sid, ".wakes") or 0) + 1
    write_state(sid, str(n), ".wakes")
    return n


def wake_note(n):
    if n >= WAKE_STOP:
        return (
            f"Context heavy (wake {n}): run snapshot.py now. "
            "If workers are still running here, compact after snapshot. "
            "If idle, hand off to a fresh /coord chat from HANDOFF.md."
        )
    if n >= WAKE_WARN:
        return f"Snapshot due (wake {n}): run snapshot.py before your next dispatch batch."
    return ""


def on_prompt(sid, prompt, now=None):
    """Only the owner's prompt reaches this. Returns (status, note)."""
    if not isinstance(prompt, str):
        return "", ""
    if RELOCK.match(prompt.strip()) and effective_mode(sid, now=now):
        write_state(sid, "locked")
        return "locked", "Coordinator guard re-locked immediately."
    parsed = parse_unlock(prompt)
    if parsed and effective_mode(sid, now=now):
        duration_s, reason = parsed
        now_ts = time.time() if now is None else now
        exp = now_ts + duration_s
        write_state(sid, f"unlocked:{exp:.0f}")
        log_unlock(sid, duration_s, exp, reason)
        mins = round(duration_s / 60)
        return "unlocked", f"Coordinator guard lifted for {mins}m (reason: {reason}). Auto-relocks on expiry or next /coord."
    if START.match(PASTE_TAG.sub("", prompt).lstrip()):
        was_locked = effective_mode(sid, now=now) == "locked"
        write_state(sid, "locked")
        if not was_locked:
            write_state(sid, "0", ".wakes")
            return "locked", ""
        n = bump_wake(sid)
        return "locked", wake_note(n)
    if effective_mode(sid, now=now) == "locked":
        n = bump_wake(sid)
        return "locked", wake_note(n)
    return "", ""


# ---------------------------------------------------------------- what a coordinator may write

def resolve(path, cwd):
    return os.path.realpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(path)))


def under(path, root):
    root = os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


def is_record(path, cwd, bound_board=None):
    p = resolve(path, cwd)
    if under(p, STATE_DIR):
        return False
    name = os.path.basename(p)
    if name in ("unlocks.log", "guard_errors.log"):
        return False
    if bound_board:
        bound_dir = os.path.dirname(os.path.realpath(bound_board))
        return under(p, bound_dir)
    parts = p.split(os.sep)
    if ".coord" in parts:
        return True
    if (re.match(r"(COORD[\w.-]*|BOARD|HANDOFF|ROLLUP|CHARTER|DECISIONS?|PROJECT|BRIEFING|KICKOFF|[\w-]*BRIEF)\.md$", name)
            or re.match(r"plan(-[\w-]+)?\.json$", name)):
        return True
    if "assignments" in parts[:-1] and name.endswith(".md"):
        return True
    if name.endswith(".md") and {"handoffs", "memory", "memories", "boards"} & set(parts[:-1]):
        return True
    boards_root = os.environ.get("COORD_BOARDS_DIR") or os.path.join(HOME, ".local/share/coord/boards")
    if under(p, boards_root):
        return True
    if under(p, os.path.join(HOME, ".claude/plans")):
        return True
    if fnmatch.fnmatch(p, os.path.join(os.path.realpath(HOME), ".gemini/antigravity*/brain/*.md")):
        return True
    return bool(re.match(r"/private/tmp/claude-\d+/.*/scratchpad/.*\.(md|txt|json)$", p))


def patch_paths(text):
    return re.findall(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$", text, re.M)


def edit_allowed(tool, args, cwd, bound_board=None):
    if tool == "apply_patch":
        paths = patch_paths(str(args.get("command") or args.get("input") or args.get("patch") or ""))
    else:
        paths = [args[k] for k in PATH_KEYS if isinstance(args.get(k), str)][:1]
    return bool(paths) and all(is_record(p, cwd, bound_board=bound_board) for p in paths)


# ---------------------------------------------------------------- shell commands

def strip_heredocs(cmd):
    out, end = [], None
    for line in cmd.replace("\\\n", " ").split("\n"):
        if end is not None:
            if line.strip() == end:
                end = None
            continue
        if line.lstrip().startswith("#"):
            continue
        out.append(line)
        m = re.search(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_]\w*)\1", line)
        if m:
            end = m.group(2)
    return "\n".join(out)


def tokens(cmd):
    lex = shlex.shlex(strip_heredocs(cmd), posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


def scratch_target(target, cwd):
    if target.isdigit() or target == "-" or "$" in target or target.startswith("/dev/"):
        return True
    p = resolve(target, cwd)
    tmp = os.environ.get("TMPDIR") or "/tmp"
    return under(p, "/tmp") or under(p, tmp) or is_record(target, cwd)


def unwrap(words):
    while words:
        w = os.path.basename(words[0])
        if re.match(r"^[A-Za-z_]\w*=", words[0]) or w in ("then", "do", "else", "if", "while", "!", "{", "$", "command", "exec"):
            words = words[1:]
        elif w in ("sudo", "env", "nohup", "time", "nice", "caffeinate", "timeout", "gtimeout", "xargs", "npx", "bunx", "stdbuf"):
            words = words[1:]
            while words and (words[0].startswith("-") or re.match(r"^(\d+[smh]?|[A-Za-z_]\w*=.*)$", words[0])):
                words = words[1:]
        elif w in ("uv", "poetry", "pipenv", "bundle") and words[1:2] in (["run"], ["exec"]):
            words = words[2:]
        else:
            return words
    return words


RUNNERS = {
    "pytest", "py.test", "tox", "nox", "jest", "vitest", "mocha", "rspec", "phpunit", "ctest", "tsc", "eslint",
    "mypy", "ruff", "make", "gmake", "ninja", "xcodebuild", "gradle", "gradlew", "mvn", "twine",
}
SUBCOMMANDS = {
    "cargo": {"build", "test", "run", "check", "clippy", "publish", "bench"},
    "go": {"build", "test", "run", "vet"},
    "swift": {"build", "test", "run"},
    "docker": {"build", "push", "buildx"},
    "netlify": {"deploy", "build"},
    "wrangler": {"deploy", "publish"},
    "firebase": {"deploy"},
    "fly": {"deploy"},
    "flyctl": {"deploy"},
    "railway": {"up", "deploy"},
    "terraform": {"apply", "destroy"},
    "kubectl": {"apply", "delete"},
    "cmake": {"--build"},
    "vite": {"build"},
    "next": {"build"},
    "playwright": {"test"},
    "node": {"--test"},
}
GIT_WRITES = {"commit", "push", "merge", "rebase", "cherry-pick", "revert", "am", "apply", "reset", "restore", "clean", "rm", "mv"}
CHECK_SCRIPT = re.compile(r"^(test|check|verify|deploy|build|release)([_-][\w-]*)?\.(py|sh|js|mjs|ts)$|_test\.py$|\.test\.(js|ts|mjs)$")


def denied_words(words, cwd, depth):
    words = unwrap(words)
    if not words:
        return False
    name, rest = os.path.basename(words[0]), words[1:]
    plain = [a for a in rest if not a.startswith("-")]
    if name in ("bash", "sh", "zsh", "eval"):
        for i, a in enumerate(rest):
            if name == "eval" or re.match(r"^-[a-z]*c$", a):
                inner = " ".join(rest) if name == "eval" else (rest[i + 1] if i + 1 < len(rest) else "")
                return depth < 3 and denied_command(inner, cwd, depth + 1)
    if name == "git":
        args = list(rest)
        while args and args[0].startswith("-"):
            args = args[2:] if args[0] in ("-C", "-c", "--git-dir", "--work-tree") else args[1:]
        return bool(args) and args[0] in GIT_WRITES
    if name == "gh":
        return plain[:2] in (["pr", "create"], ["pr", "merge"], ["release", "create"], ["workflow", "run"])
    if name in ("npm", "pnpm", "yarn", "bun"):
        args = [a for a in plain if a not in ("run", "run-script")]
        return bool(args) and bool(re.match(r"^(test|t|build|deploy|lint|check|typecheck|publish|release|e2e)([:_-].*)?$", args[0]))
    if re.match(r"^python[\d.]*$", name):
        if "-m" in rest:
            mod = rest[rest.index("-m") + 1:][:1]
            return bool(mod) and mod[0] in ("pytest", "unittest", "tox", "nox", "mypy", "ruff", "build", "twine")
        script = plain[0] if plain else ""
        return bool(CHECK_SCRIPT.search(os.path.basename(script))) or "tests" in script.split("/")[:-1]
    if name in ("sed", "gsed", "perl"):
        return any(re.match(r"^(-i|--in-place|-[a-z]*pi)", a) for a in rest)
    if name == "tee":
        return any(not scratch_target(a, cwd) for a in plain)
    if name in RUNNERS:
        return True
    if name == "vercel":
        return not plain or plain[0] in ("deploy", "build", "promote", "rollback") or "--prod" in rest
    if name == "supabase":
        return plain[:2] in (["db", "push"], ["functions", "deploy"])
    if name == "az":
        return "deploy" in plain or "deployment" in plain
    if name == "func":
        return "publish" in plain
    if name in SUBCOMMANDS:
        return any(a in SUBCOMMANDS[name] for a in rest[:2])
    if name in ("source", "."):
        return False
    return bool(CHECK_SCRIPT.search(name)) and ("/" in words[0])


def denied_command(cmd, cwd, depth=0):
    if "coord/guard" in cmd and re.search(r"\b(rm|mv|cp|tee|truncate)\b|>", cmd):
        return True
    words, redirect = [], False
    for t in tokens(cmd) + [";"]:
        if redirect:
            redirect = False
            if not scratch_target(t, cwd):
                return True
        elif t and set(t) <= set("();<>|&\n"):
            if ">" in t:
                redirect = True
                if words and words[-1].isdigit():
                    words.pop()
            elif "<" not in t:
                if words[:1] == ["cd"] and len(words) > 1:
                    cwd = resolve(words[1], cwd)
                elif denied_words(words, cwd, depth):
                    return True
                words = []
        else:
            words.append(t)
    return False


# ---------------------------------------------------------------- one decision for every harness

def refused(tool, args, cwd, bound_board=None):
    if tool in EDIT_TOOLS:
        return not edit_allowed(tool, args, cwd, bound_board=bound_board)
    if tool in SHELL_TOOLS:
        cmd = args.get("command") or args.get("CommandLine") or ""
        cmd = " ".join(map(shlex.quote, map(str, cmd))) if isinstance(cmd, list) else str(cmd)
        return denied_command(cmd, args.get("Cwd") or args.get("workdir") or cwd)
    if tool.startswith("mcp__t3") or tool.startswith("t3_"):
        return any(isinstance(v, str) and UNLOCK.match(v.strip()) for v in args.values())
    return False


def handle(harness, d, now=None):
    if harness == "antigravity":
        return handle_antigravity(d, now=now)
    sid = str(d.get("session_id") or "")
    if not sid or d.get("agent_id"):
        return None
    event = d.get("hook_event_name") or ""
    tool = str(d.get("tool_name") or "")
    args = d.get("tool_input") if isinstance(d.get("tool_input"), dict) else {}
    if event in ("UserPromptSubmit", "BeforeAgent"):
        status, note = on_prompt(sid, d.get("prompt"), now=now)
        notes = [note] if note else []
        if status == "locked":
            rot_action, rot_msg = rotation_check(sid, harness, d)
            if rot_msg and rot_msg not in notes:
                notes.append(rot_msg)
        if notes:
            return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n".join(notes)}}
        return None
    if harness == "gemini" and tool == "invoke_agent":
        if effective_mode(sid, now=now):
            if event == "BeforeTool":
                record_turn(sid, d.get("tool_use_id") or d.get("tool_call_id"))
            n = int(read_state(sid, ".agents") or 0) + (1 if event == "BeforeTool" else -1)
            write_state(sid, str(max(n, 0)), ".agents")
        return None
    if event not in ("PreToolUse", "BeforeTool"):
        return None
    if tool == "Skill" and str(args.get("skill") or "") in ("coord", "coord-hybrid", "coord-board") and not effective_mode(sid, now=now):
        write_state(sid, "locked")
        write_state(sid, "0", ".wakes")
        return None
    if effective_mode(sid, now=now) != "locked" or (harness == "gemini" and int(read_state(sid, ".agents") or 0) > 0):
        return None
    bound_board = read_state(sid, ".board") or None
    cwd = d.get("cwd")
    rot_action, rot_msg = rotation_check(sid, harness, d)
    if rot_action == "block" and not is_rotation_tool(tool, args, cwd, bound_board=bound_board):
        if harness == "gemini":
            return {"decision": "deny", "reason": rot_msg}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": rot_msg,
            }
        }
    if not refused(tool, args, cwd, bound_board=bound_board):
        if is_lead_launch_tool(tool, args):
            write_state(sid, "1", ".has_leads")
        if is_dispatch_tool(tool):
            notes = []
            if rot_action == "warn" and rot_msg:
                notes.append(rot_msg)
            if record_turn(sid, d.get("tool_use_id") or d.get("tool_call_id")):
                nudge = lead_nudge(sid, bound_board=bound_board)
                if nudge:
                    notes.append(nudge)
            if notes:
                note = "\n".join(notes)
                if harness == "gemini":
                    return {"decision": "allow", "reason": note}
                return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}}
        return None
    if harness == "gemini":
        return {"decision": "deny", "reason": MESSAGE}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": MESSAGE,
        }
    }


def antigravity_event(payload):
    return payload.get("hookEventName") or (
        "PreToolUse" if isinstance(payload.get("toolCall"), dict) else "PreInvocation"
    )


def antigravity_injection(message):
    return {"injectSteps": [{"systemMessage": {"systemMessage": message}}]}


def pending_message(sid, message=None, state_dir=STATE_DIR):
    """Queue snapshot notices, or drain them once before the next model call."""
    lock = find_session_lock(sid, state_dir)
    if not lock:
        return ""
    path = Path(state_path(sid, ".pending_msg", "antigravity", state_dir))
    with lock.open() as fh:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX)
        if message is not None:
            append_private_file(path, message + "\n")
            return ""
        try:
            notices = path.read_text(encoding="utf-8").splitlines()
            path.unlink()
        except FileNotFoundError:
            return ""
        return "\n".join(dict.fromkeys(notices))


def handle_antigravity(d, now=None):
    sid = str(d.get("conversationId") or "")
    root = d.get("rootConversationId")
    if not sid or (root and root != sid):
        return None
    last_input = d.get("lastUserInput")
    if isinstance(last_input, str):
        last_hash = hashlib.sha256(last_input.encode("utf-8")).hexdigest()
        if last_hash != read_state(sid, ".last"):
            write_state(sid, last_hash, ".last")
            on_prompt(sid, last_input, now=now)
    call = d.get("toolCall")
    if antigravity_event(d) == "PreInvocation":
        parts = []
        message = pending_message(sid)
        if message:
            parts.append(message)
        if effective_mode(sid, now=now) == "locked":
            _, rot_msg = rotation_check(sid, "antigravity", d)
            if rot_msg and rot_msg not in parts:
                parts.append(rot_msg)
        return antigravity_injection("\n".join(parts)) if parts else None
    if not isinstance(call, dict) or effective_mode(sid, now=now) != "locked":
        return None
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    workspaces = d.get("workspacePaths") or [None]
    cwd = d.get("cwd") or workspaces[0]
    bound_board = read_state(sid, ".board") or None
    tool = str(call.get("name") or "")
    rot_action, rot_msg = rotation_check(sid, "antigravity", d)
    if rot_action == "block" and not is_rotation_tool(tool, args, cwd, bound_board=bound_board):
        return {"decision": "deny", "reason": rot_msg}
    if not refused(tool, args, cwd, bound_board=bound_board):
        if is_lead_launch_tool(tool, args):
            write_state(sid, "1", ".has_leads")
        if is_dispatch_tool(tool):
            if rot_action == "warn" and rot_msg:
                pending_message(sid, rot_msg)
            if record_turn(sid, call.get("id") or d.get("toolCallId")):
                note = lead_nudge(sid, bound_board=bound_board)
                if note:
                    pending_message(sid, note)
        return None
    return {"decision": "deny", "reason": MESSAGE}


def main():
    harness = sys.argv[1] if len(sys.argv) > 1 else "claude"
    if harness == "--check-session":
        lock = find_session_lock(sys.argv[2]) if len(sys.argv) == 3 else None
        if lock is None:
            return 1
        print(lock)
        return 0
    out = None
    raw = ""
    payload = None
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw)
        out = handle(harness, payload)
    except Exception as exc:
        log_error(harness, exc)
        diag = f"Coordinator guard DEGRADED ({type(exc).__name__}): check {ERROR_LOG}"
        if harness == "gemini":
            out = {"decision": "allow", "reason": diag}
        elif harness == "antigravity":
            if isinstance(payload, dict):
                pre_tool = antigravity_event(payload) == "PreToolUse"
            else:
                pre_tool = '"PreInvocation"' not in raw and ('"toolCall"' in raw or '"PreToolUse"' in raw)
            out = {"decision": "allow", "reason": diag} if pre_tool else antigravity_injection(diag)
        else:
            out = {"systemMessage": diag}
    if out is None and harness == "antigravity":
        out = {"decision": "allow"} if antigravity_event(payload) == "PreToolUse" else {}
    if out is not None:
        print(json.dumps(out))


if __name__ == "__main__":
    raise SystemExit(main())
