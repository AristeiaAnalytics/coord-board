#!/usr/bin/env python3
"""Generate an interactive MINDMAP.html from a coord BOARD.md. Zero tokens, stdlib only.

Usage:
  mindmap.py --board <path/to/BOARD.md> [--rollup] [--out <path/to/MINDMAP.html>] [--stdout]

The map is the goal, one colour-coded branch per job, and three leaves per job
(scope, finish test, evidence or next). Cards show short text; tapping a node shows
the full text. BOARD.md is only ever read. The page is self-contained: no network
calls, and board text only reaches the DOM through textContent.

Lead boards listed in a Groups or Lead boards table are included automatically.
--rollup also discovers sibling boards with a matching Parent umbrella header.

Exit codes: 0 ok (parse warnings go to stderr and onto the map), 2 board unreadable
or output unwritable.
"""

import argparse
import html
import json
import re
import stat
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import snapshot  # noqa: E402

CHART_COLOURS = 6
LEAD_COLOURS = {"Blocked": 5, "Doing": 1, "Review": 4, "Todo": 3, "Done": 2, "Other": 3}
LEAD_STATUS_PRIORITY = ("Blocked", "Doing", "Review", "Todo", "Done")
BOARD_COLUMNS = {"board", "lead board", "board path", "board slug", "board path/slug"}
TITLE_RE = re.compile(r"^#\s+(.+?)\s*$", re.M)
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
BULLET_RE = re.compile(r"^\s*[-*]\s+(.+?)\s*$")
GATE_RE = re.compile(r"^(?:\*\*)?real gates?\b[^:]*:(?:\*\*)?\s*(.+)$", re.I)
VERIFY_RE = re.compile(r"^(?:independently\s+)?(?:verif(?:y|ied|ier)|review(?:ed|er)?)\b(?:\s+by\b)?[\s:]*", re.I)


def clean(text):
    """Flatten inline markdown to one plain line for a card."""
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return " ".join(text.replace("**", "").replace("`", "").split())


def full(text):
    """Untruncated text for the inspector; inline markdown is styled in the page."""
    return re.sub(r"<br\s*/?>", "\n", text, flags=re.I).strip()


def shorten(text, limit):
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:.(+/-") + "…"


def short_title(text):
    """Prefer the lead-in of `Lead-in: long detail` job cells."""
    text = clean(text)
    head, colon, _ = text.partition(": ")
    if colon and 12 <= len(head) <= 70:
        return head
    return shorten(text, 72)


def short_path(text):
    return clean(text).replace(str(Path.home()), "~")


def meta(text, key):
    """Read a `- **Key:** value` header line."""
    m = re.search(r"^\s*-\s*\*\*" + re.escape(key) + r":\*\*[ \t]*(.*?)[ \t]*$", text, re.M)
    return m.group(1) if m else ""


def bullets(section):
    found = [m.group(1) for m in map(BULLET_RE.match, section.splitlines()) if m]
    return [b for b in found if not snapshot.is_empty(b.rstrip("."))]


def split_gates(text):
    """Split a comma or semicolon list, ignoring separators inside backticks or brackets."""
    parts = re.findall(r"(?:`[^`]*`|\([^)]*\)|[^,;])+", text)
    parts = [re.sub(r"^(?:and|or)\s+", "", clean(p)).rstrip(". ") for p in parts]
    return [p for p in parts if p]


def owner_badges(owner):
    """`builder (thread); verified other (thread)` -> `Build: builder`, `Verify: other`."""
    if snapshot.is_empty(owner):
        return ["Unassigned"]
    badges = []
    has_verifier = False
    for part in owner.split(";"):
        plain = clean(part)
        name = " ".join(re.sub(r"\([^)]*\)", " ", plain).split()) or plain
        if not name:
            continue
        verifier = VERIFY_RE.sub("", name)
        if verifier != name and verifier:
            has_verifier = True
            badges.append("Verify: " + verifier)
        else:
            badges.append(name)
    if has_verifier and len(badges) > 1 and not badges[0].startswith("Verify: "):
        badges[0] = "Build: " + badges[0]
    return [shorten(b, 40) for b in badges] or ["Unassigned"]


def plural(count, noun):
    return f"{count} {noun}" + ("" if count == 1 else "s")


def status_counts(jobs):
    return {s: sum(j["status"] == s for j in jobs) for s in snapshot.STATUSES}


def status_summary(jobs):
    counts = status_counts(jobs)
    parts = [f"{counts[s]} {s}" for s in ("Done", "Doing", "Review", "Blocked", "Todo")
             if counts[s] or s in ("Done", "Doing", "Todo")]
    other = len(jobs) - sum(counts.values())
    if other:
        parts.append(f"{other} Other")
    return " · ".join(parts)


def fields(*pairs):
    return [[label, full(value) or "—"] for label, value in pairs]


def job_node(index, job):
    status = job["status"]
    finished = status in ("Done", "Review")
    outcome, value = ("Evidence", job["evidence"]) if finished else ("Next", job["next"])

    def leaf(name, title, text, details):
        return {
            "id": f"job-{index}-{name}",
            "title": title,
            "sub": "Not set" if snapshot.is_empty(text) else shorten(text, 78),
            "heading": f"{clean(job['id'])} · {title}",
            "fields": details,
        }

    return {
        "id": f"job-{index}",
        "colour": index % CHART_COLOURS + 1,
        "status": status if status in snapshot.STATUSES else "Other",
        "kicker": f"{clean(job['id'])} · {clean(status).upper()}",
        "title": short_title(job["job"]),
        "pills": owner_badges(job["owner"]),
        "fields": fields(
            ("Job", job["job"]), ("Owner", job["owner"]), ("Scope", job["paths"]),
            ("Finish test", job["finish_test"]), ("Evidence", job["evidence"]), ("Next", job["next"]),
        ),
        "leaves": [
            leaf("scope", "Scope", short_path(job["paths"]), fields(("Paths / worktree", job["paths"]))),
            leaf("finish", "Finish Test", clean(job["finish_test"]), fields(("Finish test", job["finish_test"]))),
            leaf("outcome", outcome, clean(value),
                 fields(("Evidence", job["evidence"]), ("Next", job["next"])) if finished
                 else fields(("Next", job["next"]), ("Evidence", job["evidence"]))),
        ],
    }


def board_title(text):
    m = TITLE_RE.search(text)
    title = re.sub(r"^BOARD\s*[—–:-]\s*", "", clean(m.group(1)), flags=re.I) if m else ""
    return title or "Untitled board"


def lead_references(text):
    for heading, section in snapshot.parse_sections(COMMENT_RE.sub("", text)).items():
        if heading.casefold() not in ("groups", "lead boards"):
            continue
        header_seen = False
        column = None
        for line in section.splitlines():
            if not line.lstrip().startswith("|"):
                header_seen = False
                column = None
                continue
            cells = snapshot.split_markdown_row(line)
            if not header_seen:
                header_seen = True
                labels = [re.sub(r"\s*/\s*", "/", clean(cell).casefold()) for cell in cells]
                column = next((i for i, label in enumerate(labels) if label in BOARD_COLUMNS), None)
            elif column is not None and column < len(cells) and not snapshot.is_separator_row(cells):
                cell = cells[column].strip()
                link = re.fullmatch(r"\[[^\]]+\]\((.+)\)", cell)
                reference = (link.group(1) if link else cell).strip().strip("<>`")
                if not snapshot.is_empty(reference):
                    yield reference


def read_lead_board(path):
    if not stat.S_ISREG(path.stat().st_mode):
        raise OSError("expected a regular board file")
    return path.read_text(encoding="utf-8")


def lead_sources(board_path, text, rollup):
    """Read declared Lead boards and optionally discover existing parent links."""
    sources = {}
    for reference in lead_references(text):
        path = Path(reference)
        try:
            path = path.expanduser()
            board_file = not reference.endswith("/") and path.suffix.lower() == ".md"
            relative = reference.rstrip("/")
            explicit_path = "/" in relative or "\\" in reference or relative in (".", "..") or board_file
            if not explicit_path and not path.is_absolute():
                path = board_path.parent.parent / path / "BOARD.md"
            else:
                path = board_path.parent / path
                if not board_file:
                    path /= "BOARD.md"
            path = path.resolve()
            if path not in sources:
                sources[path] = (read_lead_board(path), "")
        except (OSError, RuntimeError, ValueError) as exc:
            sources[path] = ("", f"Cannot read Lead board {short_path(str(path))}: {exc}")

    if rollup:
        for candidate in sorted(board_path.parent.parent.glob("*/BOARD.md")):
            try:
                path = candidate.resolve()
                if path == board_path or path in sources:
                    continue
                child_text = read_lead_board(path)
                parent = meta(child_text, "Parent umbrella").strip("`")
                if parent and Path(parent).expanduser().resolve() == board_path:
                    sources[path] = (child_text, "")
            except (OSError, RuntimeError, ValueError):
                # A sibling with no readable backlink cannot be identified as a Lead.
                continue
    return sources


def lead_node(index, path, text, read_warning):
    text = COMMENT_RE.sub("", text)
    sections, jobs, warnings = snapshot.parse_board(text)
    counts = status_counts(jobs)
    count_labels = [f"{count} {name}" for name, count in counts.items()]
    updated = meta(text, "Updated") or meta(text, "Last updated") or "Not recorded"
    if read_warning:
        title = path.parent.name if path.name == "BOARD.md" else path.name
        status, sub, pills = "Other", "Board unavailable", ["Warning"]
        warnings = [read_warning]
    else:
        title = board_title(text)
        status = next((s for s in LEAD_STATUS_PRIORITY if counts[s]), "Other" if jobs else "Todo")
        sub = "Last updated: " + shorten(clean(updated), 72)
        if "Jobs" not in sections:
            warnings.append("missing section: ## Jobs")
        pills = count_labels + ([plural(len(warnings), "board warning")] if warnings else [])

    details = fields(("Board", short_path(str(path))), ("Status", status))
    if not read_warning:
        details += fields(("Last updated", updated), ("Job counts", " · ".join(count_labels)))
    if warnings:
        details += fields(("Board warnings", "\n".join(warnings)))

    label = "Warning" if read_warning else "Finish Line"
    value = read_warning or sections.get("Finish line", "")
    return {
        "id": f"lead-{index}",
        "colour": LEAD_COLOURS[status],
        "status": status,
        "kicker": f"Lead · {'WARNING' if read_warning else status.upper()}",
        "title": shorten(title, 80),
        "heading": title,
        "sub": sub,
        "pills": pills,
        "fields": details,
        "leaves": [{
            "id": f"lead-{index}-detail",
            "title": label,
            "sub": shorten(clean(value), 78) or "Not set",
            "heading": f"{title} · {label}",
            "fields": fields((label, value)),
        }],
    }, warnings


def build_map(text, leads=None):
    """Turn board text into the plain-data tree the page draws."""
    text = COMMENT_RE.sub("", text)
    sections, jobs, warnings = snapshot.parse_board(text)
    if "Jobs" not in sections:
        warnings.append("missing section: ## Jobs")
    branches = [job_node(i, job) for i, job in enumerate(jobs)]
    for i, (path, (child_text, read_warning)) in enumerate((leads or {}).items()):
        branch, child_warnings = lead_node(i, path, child_text, read_warning)
        branches.append(branch)
        warnings.extend(w if read_warning else f"{branch['heading']}: {w}" for w in child_warnings)

    title = board_title(text)
    goal = sections.get("Goal", "")
    constraints = sections.get("Constraints and real gates", "")
    blocked = sections.get("Blocked / decisions needed", "")
    coordinator = meta(text, "Coordinator thread")
    mode = meta(text, "Mode")

    gates = [g for b in bullets(constraints) for hit in [GATE_RE.match(b)] if hit for g in split_gates(hit.group(1))]
    decisions = bullets(blocked)
    pills = ["Coord: " + (shorten(clean(coordinator), 40) or "not set"), status_summary(jobs)]
    pills.append(shorten(f"{plural(len(gates), 'real gate')}: {', '.join(gates)}", 40) if gates else "No real gates listed")
    if decisions:
        pills.append(f"{len(decisions)} blocked / to decide")
    if warnings:
        pills.append(plural(len(warnings), "board warning"))

    details = fields(
        ("Goal", goal), ("Finish line", sections.get("Finish line", "")), ("Coordinator", coordinator),
        ("Mode", mode), ("Constraints and real gates", constraints), ("Blocked / decisions needed", blocked),
    )
    if warnings:
        details += fields(("Board warnings", "\n".join(warnings)))
    return {
        "title": title,
        "warnings": warnings,
        "root": {
            "id": "goal",
            "kicker": "Goal",
            "title": shorten(title, 80),
            "sub": shorten(clean(goal), 150) or "No goal set",
            "pills": pills,
            "heading": title,
            "fields": details,
        },
        "jobs": branches,
    }


def safe_json(data):
    """JSON that cannot close its <script> element or break a JavaScript parser."""
    out = json.dumps(data, ensure_ascii=False)
    for ch in "<>&\u2028\u2029":
        out = out.replace(ch, f"\\u{ord(ch):04x}")
    return out


def render(text, leads=None):
    data = build_map(text, leads)
    slots = {"@@TITLE@@": html.escape(data["title"]), "@@DATA@@": safe_json(data)}
    # One pass, so board text that looks like a slot is never expanded.
    return re.sub(r"@@(?:TITLE|DATA)@@", lambda m: slots[m.group(0)], TEMPLATE), data


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Mind Map · @@TITLE@@</title>
<style>
  * { box-sizing: border-box; }
  /* Host theme variables win; the fallbacks cover opening the file directly. */
  body {
    --m-card: var(--card, #ffffff);
    --m-soft: var(--secondary, #f4f4f6);
    --m-border: var(--border, #d9dae0);
    --m-fg: var(--foreground, #1c1d22);
    --m-muted: var(--muted-foreground, #666a75);
    --m-primary: var(--primary, #4f46e5);
    --m-radius: var(--radius, 10px);
    --m-1: var(--chart-1, #60a5fa);
    --m-2: var(--chart-2, #34d399);
    --m-3: var(--chart-3, #fbbf24);
    --m-4: var(--chart-4, #c084fc);
    --m-5: var(--chart-5, #fb7185);
    --m-6: var(--chart-6, #22d3ee);
    margin: 0;
    padding: 0;
    font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
    color: var(--m-fg);
  }
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 12px;
    background: var(--m-card);
    border: 1px solid var(--m-border);
    border-bottom: none;
    border-radius: var(--m-radius) var(--m-radius) 0 0;
    font-size: 11.5px;
  }
  .tb-left { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
  .tb-title { font-weight: 700; font-size: 12.5px; overflow-wrap: anywhere; }
  .legend { display: flex; flex-wrap: wrap; gap: 4px 10px; color: var(--m-muted); font-size: 11px; }
  .lg { display: inline-flex; align-items: center; gap: 4px; }
  .tb-btns { display: flex; gap: 5px; }
  .tbtn {
    appearance: none;
    border: 1px solid var(--m-border);
    background: var(--m-soft);
    color: var(--m-fg);
    font-family: inherit;
    font-size: 11px;
    font-weight: 600;
    padding: 4px 9px;
    border-radius: 7px;
    cursor: pointer;
  }
  .tbtn.active {
    background: var(--m-primary);
    color: var(--primary-foreground, #ffffff);
    border-color: var(--m-primary);
  }
  .canvas-viewport {
    overflow-x: auto;
    overflow-y: hidden;
    background-color: var(--m-card);
    background-image: radial-gradient(color-mix(in srgb, var(--m-border) 85%, transparent) 1.15px, transparent 1.15px);
    background-size: 18px 18px;
    border: 1px solid var(--m-border);
    border-radius: 0 0 var(--m-radius) var(--m-radius);
    padding: 16px 14px 18px;
    -webkit-overflow-scrolling: touch;
  }
  .stage { position: relative; margin: 0 auto; }
  .edges { position: absolute; left: 0; top: 0; pointer-events: none; overflow: visible; }

  .node {
    position: absolute;
    border-radius: 10px;
    padding: 8px 11px;
    border: 1.5px solid var(--n-border, var(--m-border));
    background: var(--n-bg, var(--m-soft));
    color: var(--m-fg);
    cursor: pointer;
    overflow-wrap: anywhere;
    transition: transform 0.12s ease, box-shadow 0.12s ease;
    box-shadow: 0 2px 8px rgba(0,0,0,0.14);
  }
  .node:hover, .node:focus-visible, .node.selected {
    outline: none;
    transform: translateY(-1px);
    box-shadow: 0 0 0 2px var(--ring, var(--m-primary)), 0 6px 18px rgba(0,0,0,0.22);
    z-index: 5;
  }
  .node.root {
    text-align: center;
    padding: 11px 14px;
    border-width: 2px;
    border-color: var(--m-primary);
    background: color-mix(in srgb, var(--m-primary) 14%, var(--m-card));
  }
  .node.root:not(:hover):not(.selected):not(:focus-visible) {
    box-shadow: 0 0 22px color-mix(in srgb, var(--m-primary) 26%, transparent);
  }
  .n-kicker {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    margin-bottom: 2px;
    font-size: 9.5px;
    font-weight: 700;
    letter-spacing: 0.07em;
    text-transform: uppercase;
    color: color-mix(in srgb, var(--n-accent, var(--m-primary)) 72%, var(--m-fg));
  }
  .n-title { font-size: 12px; font-weight: 700; line-height: 1.25; }
  .n-sub { font-size: 10.5px; color: var(--m-muted); line-height: 1.28; margin-top: 2px; }
  .n-pills { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 5px; }
  .root .n-kicker, .root .n-pills { justify-content: center; }
  .root .n-title { font-size: 14px; }
  .root .pill { white-space: normal; border-radius: 10px; }
  .pill {
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 9.5px;
    font-weight: 650;
    padding: 2px 6px;
    border-radius: 999px;
    background: var(--m-card);
    border: 1px solid var(--m-border);
  }
  .node.leaf { padding: 6px 9px; border-radius: 8px; border-width: 1px; box-shadow: 0 1px 4px rgba(0,0,0,0.1); }
  .node.leaf.selected, .node.leaf:hover, .node.leaf:focus-visible {
    box-shadow: 0 0 0 2px var(--ring, var(--m-primary)), 0 4px 12px rgba(0,0,0,0.18);
  }
  .leaf .n-title { font-size: 11px; font-weight: 650; }
  .leaf .n-sub { font-size: 10px; }
  .sdot { width: 8px; height: 8px; border-radius: 999px; display: inline-block; flex-shrink: 0; }
  .s-Done { background: var(--success, #22c55e); }
  .s-Doing { background: var(--info, #3b82f6); }
  .s-Review { background: #818cf8; }
  .s-Blocked { background: var(--destructive, #ef4444); }
  .s-Todo { background: var(--m-muted); opacity: 0.55; }
  .s-Other { background: var(--warning, #f59e0b); }
  .empty {
    position: absolute;
    padding: 14px 16px;
    border: 1.5px dashed var(--m-border);
    border-radius: 10px;
    background: var(--m-card);
    color: var(--m-muted);
    font-size: 12px;
    text-align: center;
  }

  /* Once a node is picked, stay in view on maps taller than the window. */
  .inspector.active { position: sticky; bottom: 0; z-index: 10; }
  .inspector {
    max-height: 280px;
    overflow-y: auto;
    margin-top: 8px;
    padding: 10px 13px;
    background: var(--m-card);
    border: 1px solid var(--m-border);
    border-radius: var(--m-radius);
    font-size: 11.5px;
    line-height: 1.4;
    overflow-wrap: anywhere;
  }
  .ins-title { font-size: 12.5px; font-weight: 700; }
  .ins-row { display: grid; grid-template-columns: 108px minmax(0, 1fr); gap: 10px; margin-top: 5px; }
  .ins-label { color: var(--m-muted); font-size: 10.5px; font-weight: 600; }
  .ins-text { white-space: pre-wrap; }
  code { font-family: var(--font-mono, ui-monospace, monospace); font-size: 0.94em; }
</style>
</head>
<body>
<div class="toolbar">
  <div class="tb-left">
    <span class="tb-title" id="board-title"></span>
    <div class="legend" id="legend"></div>
  </div>
  <div class="tb-btns">
    <button type="button" class="tbtn" id="btn-lr">Branch Map</button>
    <button type="button" class="tbtn" id="btn-td">Goal-on-Top</button>
  </div>
</div>
<div class="canvas-viewport" id="viewport"><div class="stage" id="stage"></div></div>
<div class="inspector" id="inspector" aria-live="polite"></div>

<script type="application/json" id="board-data">@@DATA@@</script>
<script>
(() => {
  const SVG = 'http://www.w3.org/2000/svg';
  const $ = id => document.getElementById(id);
  const BOARD = JSON.parse($('board-data').textContent);
  const stage = $('stage'), viewport = $('viewport'), inspector = $('inspector');
  let layout = 'lr';
  let selected = null;

  // Board text only ever enters the page here, as text nodes.
  function add(parent, tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    parent.appendChild(el);
    return el;
  }

  function addRich(parent, text) {
    for (const part of text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/)) {
      if (/^`[^`]+`$/.test(part)) add(parent, 'code', '', part.slice(1, -1));
      else if (/^\*\*[^*]+\*\*$/.test(part)) add(parent, 'strong', '', part.slice(2, -2));
      else if (part) parent.appendChild(document.createTextNode(part));
    }
  }

  function inspect(heading, rows) {
    inspector.replaceChildren();
    inspector.scrollTop = 0;
    add(inspector, 'div', 'ins-title', heading);
    for (const [label, text] of rows) {
      const row = add(inspector, 'div', 'ins-row');
      add(row, 'span', 'ins-label', label);
      addRich(add(row, 'span', 'ins-text'), text);
    }
  }

  function select(node, el) {
    selected = node.id;
    for (const other of stage.querySelectorAll('.node.selected')) other.classList.remove('selected');
    el.classList.add('selected');
    inspector.classList.add('active');
    inspect(node.heading || node.kicker + ' · ' + node.title, node.fields);
  }

  function makeNode(node, kind, width, colour) {
    const el = add(stage, 'div', 'node ' + kind);
    el.tabIndex = 0;
    el.setAttribute('role', 'button');
    el.style.width = width + 'px';
    if (colour) {
      el.style.setProperty('--n-accent', colour);
      el.style.setProperty('--n-border', `color-mix(in srgb, ${colour} 68%, var(--m-border))`);
      el.style.setProperty('--n-bg', `color-mix(in srgb, ${colour} ${kind === 'leaf' ? 8 : 15}%, var(--m-card))`);
    }
    if (node.kicker) {
      const kicker = add(el, 'div', 'n-kicker');
      add(kicker, 'span', '', node.kicker);
      if (node.status) add(kicker, 'i', 'sdot s-' + node.status);
    }
    add(el, 'div', 'n-title', node.title);
    if (node.sub) add(el, 'div', 'n-sub', node.sub);
    if (node.pills) {
      const pills = add(el, 'div', 'n-pills');
      for (const text of node.pills) add(pills, 'span', 'pill', text).title = text;
    }
    if (node.id === selected) el.classList.add('selected');
    el.addEventListener('click', () => select(node, el));
    el.addEventListener('keydown', event => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      event.preventDefault();
      select(node, el);
    });
    return { el, w: width, h: el.offsetHeight, x: 0, y: 0 };
  }

  function place(box, x, y) {
    box.x = x;
    box.y = y;
    box.el.style.left = x + 'px';
    box.el.style.top = y + 'px';
  }

  function drawPath(svg, d, colour) {
    const path = document.createElementNS(SVG, 'path');
    for (const [key, value] of Object.entries({ d, fill: 'none', 'stroke-width': '2.1', 'stroke-opacity': '0.88' })) {
      path.setAttribute(key, value);
    }
    path.style.stroke = colour;
    svg.appendChild(path);
  }

  function drawEdge(svg, x1, y1, x2, y2, colour, vertical) {
    const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
    drawPath(svg, vertical
      ? `M ${x1} ${y1} C ${x1} ${my}, ${x2} ${my}, ${x2} ${y2}`
      : `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`, colour);
    const dot = document.createElementNS(SVG, 'circle');
    dot.setAttribute('cx', x2);
    dot.setAttribute('cy', y2);
    dot.setAttribute('r', '3.2');
    dot.style.fill = colour;
    svg.appendChild(dot);
  }

  function resizeStage(svg, w, h) {
    stage.style.width = w + 'px';
    stage.style.height = h + 'px';
    svg.setAttribute('width', w);
    svg.setAttribute('height', h);
  }

  const sumHeights = (boxes, gap) => boxes.reduce((sum, box) => sum + box.h, 0) + gap * (boxes.length - 1);

  function makeBranch(job, branchW, leafW) {
    const colour = `var(--m-${job.colour})`;
    return {
      colour,
      box: makeNode(job, 'branch', branchW, colour),
      leaves: job.leaves.map(leaf => makeNode(leaf, 'leaf', leafW, colour)),
    };
  }

  function renderEmpty(svg) {
    const root = makeNode(BOARD.root, 'root', 320);
    place(root, 4, 6);
    const note = add(stage, 'div', 'empty', BOARD.warnings.length
      ? 'No readable jobs on this board. Tap the goal to see the board warnings.'
      : 'No jobs on this board yet. Add rows to the Jobs table and regenerate.');
    note.style.width = '320px';
    note.style.left = '4px';
    note.style.top = (root.h + 28) + 'px';
    resizeStage(svg, 328, root.h + 28 + note.offsetHeight + 6);
  }

  function renderLR(svg) {
    const rootW = 180, branchW = 196, leafW = 212, leafGap = 8, branchGap = 20;
    const x1 = 4 + rootW + 36, x2 = x1 + branchW + 32;
    const root = makeNode(BOARD.root, 'root', rootW);
    const branches = BOARD.jobs.map(job => makeBranch(job, branchW, leafW));
    const blocks = branches.map(b => Math.max(b.box.h, sumHeights(b.leaves, leafGap)));
    const mapH = blocks.reduce((sum, h) => sum + h, 0) + branchGap * (blocks.length - 1);
    const innerH = Math.max(mapH, root.h);

    let y = 8 + (innerH - mapH) / 2;
    branches.forEach((b, i) => {
      place(b.box, x1, y + (blocks[i] - b.box.h) / 2);
      let ly = y + (blocks[i] - sumHeights(b.leaves, leafGap)) / 2;
      for (const leaf of b.leaves) {
        place(leaf, x2, ly);
        ly += leaf.h + leafGap;
      }
      y += blocks[i] + branchGap;
    });
    // On long boards keep the goal near the top instead of far down the page.
    const centred = 8 + (innerH - root.h) / 2;
    place(root, 4, branches.length > 6 ? Math.min(centred, 240) : centred);

    for (const b of branches) {
      const mid = b.box.y + b.box.h / 2;
      drawEdge(svg, root.x + root.w, root.y + root.h / 2, b.box.x, mid, b.colour, false);
      for (const leaf of b.leaves) {
        drawEdge(svg, b.box.x + b.box.w, mid, leaf.x, leaf.y + leaf.h / 2, b.colour, false);
      }
    }
    resizeStage(svg, x2 + leafW + 8, innerH + 18);
  }

  function renderTD(svg) {
    const rootW = 320, colW = 176, colGap = 16, indent = 14;
    const cols = BOARD.jobs.length;
    const mapW = cols * colW + (cols - 1) * colGap;
    const innerW = Math.max(mapW, rootW);
    const root = makeNode(BOARD.root, 'root', rootW);
    place(root, 4 + (innerW - rootW) / 2, 6);
    const rowY = root.y + root.h + 48;
    let bottom = rowY;

    BOARD.jobs.forEach((job, i) => {
      const b = makeBranch(job, colW, colW - indent);
      const x = 4 + (innerW - mapW) / 2 + i * (colW + colGap);
      place(b.box, x, rowY);
      const midX = x + colW / 2, trunkX = x + 4, trunkTop = rowY + b.box.h;
      drawEdge(svg, root.x + rootW / 2, root.y + root.h, midX, rowY, b.colour, true);
      let y = trunkTop + 28;
      for (const leaf of b.leaves) {
        place(leaf, x + indent, y);
        y += leaf.h + 10;
      }
      const last = b.leaves[b.leaves.length - 1];
      drawPath(svg, `M ${midX} ${trunkTop} C ${midX} ${trunkTop + 16}, ${trunkX} ${trunkTop + 8}, ${trunkX} ${trunkTop + 24} L ${trunkX} ${last.y + last.h / 2}`, b.colour);
      for (const leaf of b.leaves) {
        const mid = leaf.y + leaf.h / 2;
        drawEdge(svg, trunkX, mid, leaf.x, mid, b.colour, false);
      }
      bottom = Math.max(bottom, y);
    });
    resizeStage(svg, innerW + 8, bottom);
  }

  function render() {
    stage.replaceChildren();
    const svg = document.createElementNS(SVG, 'svg');
    svg.setAttribute('class', 'edges');
    stage.appendChild(svg);
    if (!BOARD.jobs.length) renderEmpty(svg);
    else if (layout === 'lr') renderLR(svg);
    else renderTD(svg);
  }

  function setLayout(mode) {
    layout = mode;
    for (const name of ['lr', 'td']) {
      $('btn-' + name).classList.toggle('active', name === mode);
      $('btn-' + name).setAttribute('aria-pressed', String(name === mode));
    }
    render();
    viewport.scrollLeft = mode === 'td' ? (viewport.scrollWidth - viewport.clientWidth) / 2 : 0;
  }

  $('board-title').textContent = BOARD.title + ' · Mind Map';
  for (const status of ['Done', 'Doing', 'Review', 'Blocked', 'Todo']) {
    const item = add($('legend'), 'span', 'lg');
    add(item, 'i', 'sdot s-' + status);
    item.appendChild(document.createTextNode(status));
  }
  $('btn-lr').addEventListener('click', () => setLayout('lr'));
  $('btn-td').addEventListener('click', () => setLayout('td'));
  inspect('Tap any node to inspect its full details',
    BOARD.root.fields.filter(([label]) => label === 'Coordinator' || label === 'Mode'));
  setLayout('lr');

  // Heights are measured, so draw again once fonts settle or a hidden frame is shown.
  let width = window.innerWidth;
  window.addEventListener('resize', () => {
    if (window.innerWidth === width) return;
    width = window.innerWidth;
    render();
  });
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(render);
})();
</script>
</body>
</html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--board", required=True, help="Path to BOARD.md")
    parser.add_argument("--rollup", action="store_true", help="Also find sibling Lead boards by their Parent umbrella header")
    parser.add_argument("--out", help="Output HTML path (default: MINDMAP.html beside BOARD.md)")
    parser.add_argument("--stdout", action="store_true", help="Print the HTML instead of writing it")
    args = parser.parse_args(argv)

    board_path = Path(args.board)
    out_path = Path(args.out) if args.out else board_path.parent / "MINDMAP.html"
    if not args.stdout and out_path.resolve() == board_path.resolve():
        parser.error("--out must differ from the board")
    try:
        text = board_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        print(f"mindmap: cannot read board {board_path}: {exc}", file=sys.stderr)
        return 2

    leads = lead_sources(board_path.resolve(), text, args.rollup)
    if not args.stdout and out_path.resolve() in leads:
        parser.error("--out must differ from every Lead board")
    page, data = render(text, leads)
    for warning in data["warnings"]:
        print(f"warning: {warning}", file=sys.stderr)
    if args.stdout:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        print(page)
        return 0
    try:
        snapshot.atomic_write(out_path, page)
    except OSError as exc:
        print(f"mindmap: cannot write {out_path}: {exc}", file=sys.stderr)
        return 2
    jobs = len(data["jobs"]) - len(leads)
    rollup = f", {plural(len(leads), 'Lead board')}" if leads else ""
    print(f"mindmap: wrote {out_path} ({jobs} jobs{rollup})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
