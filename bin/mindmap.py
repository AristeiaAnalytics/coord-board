#!/usr/bin/env python3
"""Generate an interactive MINDMAP.html from a coord BOARD.md. Zero tokens, stdlib only.

Usage:
  mindmap.py --board <path/to/BOARD.md> [--rollup] [--out <path/to/MINDMAP.html>] [--stdout]

The map is a landscape radial: the goal in the middle, one numbered branch per Lead
board with its jobs as cards, and the board's own jobs grouped into a branch per
status. Cards show short text; tapping anything opens its full text. A List view
shows the same nodes as an outline. BOARD.md is only ever read. The page is self-contained: no network
calls, and board text only reaches the DOM through textContent.

Lead boards listed in a Groups or Lead boards table are included automatically.
--rollup also discovers sibling boards with a matching Parent umbrella header.

Exit codes: 0 ok (parse warnings go to stderr and onto the map), 2 board unreadable
or output unwritable.
"""

import argparse
import json
import math
import re
import stat
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import snapshot  # noqa: E402

CHART_COLOURS = 6
LEAD_COLOURS = {"Blocked": 5, "Failed": 5, "Doing": 1, "Review": 4, "Todo": 3, "Done": 2, "Other": 3}
LEAD_STATUS_PRIORITY = ("Blocked", "Failed", "Doing", "Review", "Todo", "Done")
# Own jobs hang off one branch per status: key, title, tone, trunk style, badge.
GROUPS = (
    ("Blocked", "Blocked", "bad", "main", "!"),
    ("Failed", "Failed", "bad", "main", "✕"),
    ("Review", "Being checked", "warn", "main", "?"),
    ("Doing", "In progress", "active", "main", "•"),
    ("Todo", "Up next", "idle", "dashed", "…"),
    ("Parked", "Parked", "idle", "dashed", "||"),
    ("Other", "Other status", "warn", "muted", "?"),
    ("Done", "Done", "good", "muted", "✓"),
)
LEAD_STATES = {
    "Blocked": ("Blocked", "bad", "main"),
    "Failed": ("Failed", "bad", "main"),
    "Doing": ("In progress", "active", "main"),
    "Review": ("Checking", "warn", "main"),
    "Todo": ("Up next", "idle", "dashed"),
    "Done": ("Done", "good", "muted"),
    "Other": ("Check status", "warn", "muted"),
}
CHIPS = {
    "Doing": ("Doing", "active", "•"),
    "Review": ("Review", "warn", "?"),
    "Blocked": ("Blocked", "bad", "!"),
    "Todo": ("", "idle", "•"),
    "Done": ("Done", "good", "✓"),
    "Failed": ("Failed", "bad", "✕"),
    "Parked": ("Parked", "idle", "–"),
}
FAILED_RE = re.compile(r"\b(?:fail(?:ed|s|ure)?|rejected)\b", re.I)
PARKED_RE = re.compile(r"\b(?:parked|paused|on hold|deferred|cancell?ed|dropped|withdrawn)\b", re.I)
MIXED_RE = re.compile(r"\b(?:fail\w*|inconclusive|not ready|unverified|not verified"
                      r"|(?:not|never|no|without|cannot|\w+n['’]t)(?:\s+\w+){0,3}?\s+pass(?:e[sd]|ing)?)\b", re.I)

# Layout, in map pixels. Every box has a fixed size, so geometry is settled here
# (and unit tested) and the page only places what it is given.
HERO_W, HERO_H = 272, 172
PILL_H, PILL_MIN, PILL_MAX = 42, 190, 290
CARD_W, CARD_H, CARD_CHARS = 146, 58, 60
CARD_GAP_X, CARD_GAP_Y = 14, 23
PILL_GAP, BRANCH_GAP = 24, 26  # pill to first card row, and branch to branch
SPINE_X, CARD_INDENT, DROP_X = 9, 22, 34
BUS_RISE, BEND = 14, 6
CHANNEL, BULGE, MARGIN = 70, 40, 20
NOTE_H = 64
FIT_W, FIT_H, MAX_COLUMNS = 1440, 860, 8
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


def job_state(job):
    """Known status, or the closest reading of a free-text one."""
    status = clean(job["status"])
    if status in snapshot.STATUSES:
        return status
    return "Failed" if FAILED_RE.search(status) else "Parked" if PARKED_RE.search(status) else "Other"


def job_chip(job):
    state = job_state(job)
    evidence = job["evidence"]
    # Only claim a pass when the evidence records a check and no mixed result.
    if state == "Done" and snapshot.has_review_evidence(evidence) and not MIXED_RE.search(evidence):
        return ["Passed", "good", "✓"]
    return list(CHIPS.get(state) or (shorten(clean(job["status"]), 14) or "No status", "warn", "?"))


def job_nodes(jobs, prefix="job"):
    nodes = [job_node(i, job, prefix) for i, job in enumerate(jobs)]
    titles = [node["title"] for node in nodes]
    for node, job in zip(nodes, jobs):
        text, title = clean(job["job"]), node["title"]
        # Use the lead-in alone only when it says enough and no sibling shares it.
        if len(text) > CARD_CHARS and len(title) >= 20 and titles.count(title) == 1:
            text = title
        node["card"] = shorten(text, CARD_CHARS) or "Untitled job"
    return nodes


def job_node(index, job, prefix="job"):
    status = job["status"]
    finished = status in ("Done", "Review")
    outcome, value = ("Evidence", job["evidence"]) if finished else ("Next", job["next"])

    def leaf(name, title, text, details):
        return {
            "id": f"{prefix}-{index}-{name}",
            "title": title,
            "sub": "Not set" if snapshot.is_empty(text) else shorten(text, 78),
            "heading": f"{clean(job['id'])} · {title}",
            "fields": details,
        }

    return {
        "id": f"{prefix}-{index}",
        "colour": index % CHART_COLOURS + 1,
        "status": status if status in snapshot.STATUSES else "Other",
        "kicker": f"{clean(job['id'])} · {clean(status).upper()}",
        "state": job_state(job),
        "chip": job_chip(job),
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
    states = [job_state(j) for j in jobs]
    if "Failed" in states:
        count_labels.append(f"{states.count('Failed')} Failed")
    updated = meta(text, "Updated") or meta(text, "Last updated") or "Not recorded"
    if read_warning:
        title = path.parent.name if path.name == "BOARD.md" else path.name
        status, sub, pills = "Other", "Board unavailable", ["Warning"]
        warnings = [read_warning]
    else:
        title = board_title(text)
        status = next((s for s in LEAD_STATUS_PRIORITY if s in states), "Other" if jobs else "Todo")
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
        "cards": job_nodes(jobs, f"lead-{index}-job"),
        "leaves": [{
            "id": f"lead-{index}-detail",
            "title": label,
            "sub": shorten(clean(value), 78) or "Not set",
            "heading": f"{title} · {label}",
            "fields": fields((label, value)),
        }],
    }, warnings


def goal_line(goal, title):
    """First sentence of the goal, short enough for the centre card."""
    first = next((line for line in goal.splitlines() if clean(line)), "")
    return shorten(re.split(r"(?<=[.!?])\s+", clean(first))[0], 112) or shorten(title, 112)


def progress_line(nodes, leads):
    items = leads or nodes
    if not items:
        return "No jobs yet"
    noun = "stream" if leads else "job"
    done = [b for b in items if (b["ratio"] == 1 if leads else b["state"] == "Done")]
    blocked = [b for b in items if (b["state"] == "Blocked")]
    count, word = (len(blocked), "blocked") if blocked else (len(done), "complete" if leads else "done")
    return f"{count} of {plural(len(items), noun)} {word}"


def lead_branch(number, lead):
    cards = lead["cards"]
    done = sum(c["state"] == "Done" for c in cards)
    state, tone, trunk = LEAD_STATES[lead["status"]]
    badge, progress = str(number), f"{done} of {len(cards)} done"
    if lead["sub"] == "Board unavailable":
        state, trunk, badge, progress = "Board unavailable", "dashed", "!", ""
    elif not cards:
        state, tone, trunk, progress = "Not started", "idle", "dashed", "No jobs yet"
    elif lead["status"] == "Todo" and not done:
        state = "Not started"
    elif lead["status"] == "Done" and done < len(cards):
        state, tone = "Part done", "warn"
    return {
        "id": lead["id"], "title": re.sub(r"\s*\([^()]*\)$", "", lead["title"]) or lead["title"],
        "state": state, "progress": progress, "tone": tone, "trunk": trunk, "badge": badge,
        "ratio": done / len(cards) if cards else 0, "cards": [c["id"] for c in cards],
    }


def group_branches(nodes, named):
    for key, title, tone, trunk, badge in GROUPS:
        members = [n for n in nodes if n["state"] == key]
        if members:
            yield {
                "id": f"group-{key.lower()}", "title": title, "state": "This board" if named else "",
                "progress": plural(len(members), "job"), "tone": tone, "trunk": trunk, "badge": badge,
                "ratio": 1 if key == "Done" else 0, "cards": [n["id"] for n in members],
                "heading": title, "fields": fields(("Jobs on this board", plural(len(members), "job"))),
            }


def pill_width(title):
    return min(PILL_MAX, max(PILL_MIN, 66 + 7 * len(title)))


def branch_size(branch, columns):
    """Outer width and height of a pill with its cards, plus cards per row."""
    count, pill = len(branch["cards"]), pill_width(branch["title"])
    if not count:
        return pill, PILL_H, 0
    rows = math.ceil(count / columns)
    per_row = math.ceil(count / rows)
    width = CARD_INDENT + per_row * (CARD_W + CARD_GAP_X) - CARD_GAP_X
    return max(pill, width), PILL_H + PILL_GAP + rows * (CARD_H + CARD_GAP_Y) - CARD_GAP_Y, per_row


def side_height(sizes):
    return sum(size[1] for size in sizes) + BRANCH_GAP * max(0, len(sizes) - 1)


def trunk_path(cx, cy, sign, x, y, vertical):
    """Far branches leave the top or bottom of the goal, the rest leave its side."""
    if vertical:
        x0 = cx + sign * 26
        y0 = cy + math.copysign(HERO_H / 2, y - cy)
        points = (x0, y0, x0, y + 0.3 * (y0 - y), x0 + 0.3 * (x - x0), y, x, y)
    else:
        x0 = cx + sign * HERO_W / 2
        points = (x0, cy, x0 + 0.6 * (x - x0), cy, x - 0.6 * (x - x0), y, x, y)
    return "M {:.1f} {:.1f} C {:.1f} {:.1f} {:.1f} {:.1f} {:.1f} {:.1f}".format(*points)


def row_paths(spine, pill_y, row_y, drops, sign):
    """A rounded elbow from the pill to the last card of a row, and a drop to each other card."""
    bus, last, turn = row_y - BUS_RISE, drops[-1], sign * BEND
    yield (f"M {spine:.1f} {pill_y:.1f} V {bus - BEND:.1f} Q {spine:.1f} {bus:.1f} {spine + turn:.1f} {bus:.1f} "
           f"H {last - turn:.1f} Q {last:.1f} {bus:.1f} {last:.1f} {bus + BEND:.1f} V {row_y:.1f}")
    for drop in drops[:-1]:
        yield f"M {drop:.1f} {bus:.1f} V {row_y:.1f}"


def arrange(branches, columns, split):
    """Place branches[:split] down the right and the rest down the left."""
    sides = [(1, branches[:split]), (-1, branches[split:])]
    sized = [(sign, side, [branch_size(b, columns) for b in side]) for sign, side in sides]
    height = max([HERO_H] + [side_height(sizes) for _, _, sizes in sized])
    cy = MARGIN + height / 2
    boxes, edges = {"goal": [-HERO_W / 2, cy - HERO_H / 2, HERO_W, HERO_H]}, []

    def put(key, x, y, w, h, sign):
        boxes[key] = [x if sign > 0 else x - w, y, w, h]

    for sign, side, sizes in sized:
        y = cy - side_height(sizes) / 2
        for i, (branch, (_, block_h, per_row)) in enumerate(zip(side, sizes)):
            pill_y = y + PILL_H / 2
            lean = 1 - min(1, abs(pill_y - cy) / (height / 2)) ** 2
            x = sign * (HERO_W / 2 + CHANNEL + BULGE * lean)
            put(branch["id"], x, y, pill_width(branch["title"]), PILL_H, sign)
            clear = abs(pill_y - cy) > HERO_H / 2 + 40
            vertical = clear and (i == 0 if pill_y < cy else i == len(side) - 1)
            edges.append({"kind": branch["trunk"], "d": trunk_path(0, cy, sign, x, pill_y, vertical)})
            for row in range(math.ceil(len(branch["cards"]) / per_row) if per_row else 0):
                row_y = y + PILL_H + PILL_GAP + row * (CARD_H + CARD_GAP_Y)
                drops = []
                for column, card in enumerate(branch["cards"][row * per_row:(row + 1) * per_row]):
                    put(card, x + sign * (CARD_INDENT + column * (CARD_W + CARD_GAP_X)), row_y, CARD_W, CARD_H, sign)
                    # Drop near the left of the card, clear of the chip on its top right edge.
                    drops.append(boxes[card][0] + DROP_X)
                edges += [{"kind": "twig", "d": d}
                          for d in row_paths(x + sign * SPINE_X, pill_y, row_y, drops, sign)]
            y += block_h + BRANCH_GAP
    left = min(box[0] for box in boxes.values()) - MARGIN
    right = max(box[0] + box[2] for box in boxes.values()) + MARGIN
    return boxes, edges, left, right - left, height + 2 * MARGIN


def shift_path(d, dx):
    """Move an absolute M/C/Q/H/V path sideways."""
    out, command, i = [], "", 0
    for token in d.split():
        if token.isalpha():
            command, i = token, 0
        else:
            if command == "H" or (command != "V" and i % 2 == 0):
                token = f"{float(token) + dx:.1f}"
            i += 1
        out.append(token)
    return " ".join(out)


def plan_layout(branches):
    """Pick the column count and left/right split that read largest on a landscape screen."""
    if not branches:
        w, h = HERO_W + 2 * MARGIN, HERO_H + NOTE_H + 3 * MARGIN
        return {"w": w, "h": h, "edges": [], "boxes": {
            "goal": [MARGIN, MARGIN, HERO_W, HERO_H], "empty": [MARGIN, HERO_H + 2 * MARGIN, HERO_W, NOTE_H]}}
    count = len(branches)
    splits = range(1, count) if count > 1 else (1,)
    widest = max(1, min(MAX_COLUMNS, max(len(b["cards"]) for b in branches)))
    best = None
    for columns in range(1, widest + 1):
        sizes = [branch_size(b, columns) for b in branches]
        for split in splits:
            plan = arrange(branches, columns, split)
            lean = abs(side_height(sizes[:split]) - side_height(sizes[split:]))
            cost = (round(max(plan[3] / FIT_W, plan[4] / FIT_H), 2), lean, columns)
            if best is None or cost < best[0]:
                best = (cost, plan)
    boxes, edges, left, width, height = best[1]
    return {
        "w": round(width, 1), "h": round(height, 1),
        "boxes": {key: [round(x - left, 1), round(y, 1), w, h] for key, (x, y, w, h) in boxes.items()},
        "edges": [{"kind": e["kind"], "d": shift_path(e["d"], -left)} for e in edges],
    }


def build_map(text, leads=None):
    """Turn board text into the plain-data tree the page draws."""
    text = COMMENT_RE.sub("", text)
    sections, jobs, warnings = snapshot.parse_board(text)
    if "Jobs" not in sections:
        warnings.append("missing section: ## Jobs")
    branches = job_nodes(jobs)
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
    own, lead_nodes = branches[:len(jobs)], branches[len(jobs):]
    lead_rows = [lead_branch(i, lead) for i, lead in enumerate(lead_nodes, 1)]
    tree = lead_rows + list(group_branches(own, bool(lead_rows)))
    return {
        "title": title,
        "warnings": warnings,
        "branches": tree,
        "layout": plan_layout(tree),
        "root": {
            "id": "goal",
            "card": goal_line(goal, title),
            "progress": progress_line(own, lead_rows),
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
    slots = {"@@DATA@@": safe_json(data)}
    # One pass, so board text that looks like a slot is never expanded.
    return re.sub(r"@@(?:TITLE|DATA)@@", lambda m: slots[m.group(0)], TEMPLATE), data


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Mind Map</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; }
  /* Host theme variables win. The --f fallbacks cover opening the file directly,
     and flip when the host only supplies a dark --background. */
  .app {
    --f-bg: #f5f5f5; --f-card: #ffffff; --f-fg: #17181c; --f-muted: #62666f; --f-border: #c9cbd1;
    --f-good: #1f7a4a; --f-bad: #bf362c; --f-warn: #8f6512;
    --m-bg: var(--background, var(--f-bg));
    --m-card: var(--card, var(--f-card));
    --m-fg: var(--foreground, var(--f-fg));
    --m-muted: var(--muted-foreground, var(--f-muted));
    --m-border: var(--border, var(--f-border));
    --m-good: var(--success, var(--f-good));
    --m-bad: var(--destructive, var(--f-bad));
    --m-warn: var(--warning, var(--f-warn));
    --m-line: color-mix(in srgb, var(--m-fg) 42%, var(--m-bg));
    --hero-bg: #141518; --hero-fg: #ffffff; --hero-border: #141518;
    position: relative;
    overflow: hidden;
    background: var(--m-bg);
    color: var(--m-fg);
    border-radius: var(--radius, 10px);
    font-family: var(--font-sans, Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
  }
  .app.dark {
    --f-bg: #131417; --f-card: #1e2025; --f-fg: #f1f2f4; --f-muted: #a3a7b1; --f-border: #43464f;
    --f-good: #4ec98a; --f-bad: #f27a70; --f-warn: #e0b04f;
    --hero-bg: #050506; --hero-border: #6d717c;
  }
  .t-good { --tone: var(--m-good); }
  .t-bad { --tone: var(--m-bad); }
  .t-warn { --tone: var(--m-warn); }
  .t-active { --tone: var(--m-fg); }
  .t-idle { --tone: var(--m-muted); }

  button { font: inherit; color: inherit; }
  .bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 14px 4px; }
  .bar-title { min-width: 0; font-size: 12px; font-weight: 600; color: var(--m-muted); overflow-wrap: anywhere; }
  .tools { display: flex; gap: 5px; margin-left: auto; }
  .tool {
    min-width: 30px;
    padding: 4px 10px;
    border: 1px solid var(--m-border);
    border-radius: 999px;
    background: var(--m-card);
    font-size: 11px;
    font-weight: 600;
    line-height: 16px;
    cursor: pointer;
  }
  .tool[aria-pressed="true"] { background: var(--m-fg); border-color: var(--m-fg); color: var(--m-bg); }
  .tool:disabled { opacity: 0.4; cursor: default; }

  .canvas { display: flex; overflow: auto; cursor: grab; overscroll-behavior-x: contain; }
  .canvas.panning { cursor: grabbing; user-select: none; }
  .sizer { position: relative; flex: none; margin: auto; }
  .stage { position: absolute; left: 0; top: 0; transform-origin: 0 0; }
  .edges { position: absolute; left: 0; top: 0; pointer-events: none; }
  .edges path { fill: none; stroke-linecap: round; }
  .e-main { stroke: var(--m-fg); stroke-width: 2.4; }
  .e-muted { stroke: var(--m-line); stroke-width: 1.8; }
  .e-dashed { stroke: var(--m-line); stroke-width: 1.9; stroke-dasharray: 0.1 6; }
  .e-twig { stroke: var(--m-line); stroke-width: 1.1; }

  .node { position: absolute; margin: 0; border: 1.3px solid; cursor: pointer; text-align: left; }
  .node:focus-visible, .tool:focus-visible, .row:focus-visible { outline: 2px solid var(--ring, var(--m-fg)); outline-offset: 2px; }
  .node:hover { z-index: 2; box-shadow: 0 4px 14px rgba(0,0,0,0.16); }
  .node.selected { z-index: 3; outline: 2px solid var(--ring, var(--m-fg)); outline-offset: 2px; }
  .clamp { display: -webkit-box; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; }

  .hero {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 9px;
    padding: 12px 20px;
    border-color: var(--hero-border);
    border-radius: 14px;
    background: var(--hero-bg);
    color: var(--hero-fg);
    text-align: center;
    box-shadow: 0 8px 24px rgba(0,0,0,0.16);
  }
  .hero-kicker { font-size: 11px; font-weight: 500; opacity: 0.85; }
  .hero-text { text-wrap: balance; -webkit-line-clamp: 5; font-size: 15px; font-weight: 700; line-height: 1.27; }
  .hero-pill { flex: none; padding: 3px 10px; border-radius: 999px; background: rgba(255,255,255,0.17); font-size: 10.5px; font-weight: 600; }

  .pill {
    display: flex;
    align-items: center;
    gap: 9px;
    padding: 0 16px 0 6px;
    border-color: color-mix(in srgb, var(--tone) 75%, var(--m-card));
    border-radius: 21px;
    background: var(--m-card);
    box-shadow: 0 1px 4px rgba(0,0,0,0.07);
  }
  .pill.t-active, .pill.t-idle { border-color: var(--m-line); }
  .pill.k-dashed { border-style: dashed; background: color-mix(in srgb, var(--m-card) 55%, var(--m-bg)); }
  .badge { position: relative; flex: none; width: 28px; height: 28px; font-size: 12px; font-weight: 700; line-height: 28px; text-align: center; }
  .badge svg { position: absolute; inset: 0; }
  .badge circle { fill: none; stroke-width: 2; stroke: color-mix(in srgb, var(--m-fg) 13%, var(--m-card)); }
  .badge .ring { stroke: color-mix(in srgb, var(--m-fg) 72%, var(--m-card)); }
  .pill-text { min-width: 0; }
  .pill-title, .pill-sub { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .pill-title { font-size: 13px; font-weight: 700; line-height: 17px; }
  .pill-sub { font-size: 10.5px; line-height: 14px; color: var(--m-muted); }
  .pill-state { font-weight: 650; color: var(--tone); }

  .card {
    display: flex;
    align-items: center;
    padding: 8px 9px 3px;
    border-color: color-mix(in srgb, var(--tone) 48%, var(--m-card));
    border-radius: 8px;
    background: color-mix(in srgb, var(--tone) 9%, var(--m-card));
  }
  .card.t-idle { border-color: var(--m-border); background: var(--m-card); }
  .card.t-idle .card-text { color: var(--m-muted); }
  .card-text { -webkit-line-clamp: 3; font-size: 11px; font-weight: 600; line-height: 1.28; }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    height: 16px;
    padding: 0 6px;
    border: 1.2px solid var(--tone);
    border-radius: 999px;
    background: var(--m-card);
    color: var(--tone);
    font-size: 9.5px;
    font-weight: 700;
    line-height: 1;
    white-space: nowrap;
  }
  .chip.bare { justify-content: center; width: 14px; height: 14px; padding: 0; border-color: var(--m-border); }
  .chip-label { overflow: hidden; text-overflow: ellipsis; line-height: 14px; }
  .card > .chip { max-width: 104px; position: absolute; top: -9px; right: 7px; }
  .card > .chip.bare { top: -8px; }
  .note { position: absolute; display: flex; align-items: center; justify-content: center; padding: 8px 14px; border: 1.3px dashed var(--m-border); border-radius: 10px; font-size: 11.5px; color: var(--m-muted); text-align: center; }

  .list { padding: 6px 14px 18px; }
  .list-head { margin: 14px 0 4px; }
  .row { display: block; width: 100%; padding: 7px 10px; border: 0; border-radius: 8px; background: none; text-align: left; cursor: pointer; overflow-wrap: anywhere; }
  .row:hover, .row.selected { background: color-mix(in srgb, var(--m-fg) 7%, transparent); }
  .row-title { font-size: 12px; font-weight: 600; }
  .list-head .row-title { font-size: 13.5px; font-weight: 700; }
  .row-sub { display: block; margin-top: 2px; font-size: 11px; line-height: 1.4; color: var(--m-muted); }
  .row .chip { margin-left: 7px; vertical-align: 1px; }

  /* Slides over the side away from the picked node; a bottom sheet when narrow. */
  .inspector {
    position: absolute;
    right: 10px;
    z-index: 10;
    width: 340px;
    overflow-y: auto;
    padding: 13px 15px 15px;
    border: 1px solid var(--m-border);
    border-radius: 12px;
    background: var(--m-card);
    box-shadow: 0 12px 34px rgba(0,0,0,0.2);
    font-size: 12px;
    line-height: 1.45;
    overflow-wrap: anywhere;
    animation: slide 0.16s ease-out;
  }
  .inspector.on-left { right: auto; left: 10px; }
  .inspector[hidden], .canvas[hidden], .list[hidden] { display: none; }
  @keyframes slide { from { opacity: 0; transform: translateY(8px); } }
  @media (prefers-reduced-motion: reduce) { .inspector { animation: none; } }
  .ins-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
  .ins-title { font-size: 14px; font-weight: 700; line-height: 1.3; }
  .ins-close { flex: none; width: 24px; height: 24px; border: 0; border-radius: 999px; background: color-mix(in srgb, var(--m-fg) 9%, transparent); line-height: 1; cursor: pointer; }
  .ins-label { margin-top: 10px; color: var(--m-muted); font-size: 10.5px; font-weight: 650; }
  .ins-text { white-space: pre-wrap; }
  .inspector .row { padding: 4px 6px; margin: 0 -6px; width: calc(100% + 12px); }
  code { font-family: var(--font-mono, ui-monospace, monospace); font-size: 0.93em; }
  @media (max-width: 640px) {
    .app { overflow: visible; }
    .inspector, .inspector.on-left { position: sticky; left: 0; right: 0; bottom: 0; top: auto !important; width: auto; max-height: 300px !important; border-radius: 12px 12px 0 0; }
  }
</style>
</head>
<body>
<div class="app" id="app">
  <div class="bar">
    <div class="bar-title" id="board-title"></div>
    <div class="tools">
      <button type="button" class="tool" id="btn-radial">Radial</button>
      <button type="button" class="tool" id="btn-list">List</button>
      <button type="button" class="tool" id="btn-fit" title="Fit the whole map">Fit</button>
      <button type="button" class="tool" id="btn-out" aria-label="Zoom out">−</button>
      <button type="button" class="tool" id="btn-in" aria-label="Zoom in">+</button>
    </div>
  </div>
  <div class="canvas" id="canvas"><div class="sizer" id="sizer"><div class="stage" id="stage"></div></div></div>
  <div class="list" id="list" hidden></div>
  <div class="inspector" id="inspector" role="region" aria-label="Details" aria-live="polite" hidden></div>
</div>

<script type="application/json" id="board-data">@@DATA@@</script>
<script>
(() => {
  const SVG = 'http://www.w3.org/2000/svg';
  const $ = id => document.getElementById(id);
  const BOARD = JSON.parse($('board-data').textContent);
  const { w: mapW, h: mapH, boxes, edges } = BOARD.layout;
  const app = $('app'), canvas = $('canvas'), sizer = $('sizer'), stage = $('stage'), list = $('list'), inspector = $('inspector');
  // Opened as its own page the map fills the window; embedded, it sizes to its content.
  const standalone = window.parent === window;
  const READABLE = 0.72, MIN_ZOOM = 0.25, MAX_ZOOM = 2.5;
  let scale = 1, selected = null, opener = null, touched = false;

  const nodes = new Map([['goal', BOARD.root]]);
  for (const job of BOARD.jobs) {
    nodes.set(job.id, job);
    for (const card of job.cards || []) nodes.set(card.id, card);
  }
  for (const branch of BOARD.branches) nodes.set(branch.id, { ...nodes.get(branch.id), ...branch });

  // Board text only ever enters the page here, as text nodes.
  function add(parent, tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    parent.appendChild(el);
    return el;
  }

  function addSvg(parent, tag, attributes) {
    const el = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attributes)) el.setAttribute(key, value);
    parent.appendChild(el);
    return el;
  }

  function addRich(parent, text) {
    for (const part of text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/)) {
      if (/^`[^`]+`$/.test(part)) add(parent, 'code', '', part.slice(1, -1));
      else if (/^\*\*[^*]+\*\*$/.test(part)) add(parent, 'strong', '', part.slice(2, -2));
      else if (part) add(parent, 'span', '', part);
    }
  }

  function addChip(parent, [label, tone, icon]) {
    const chip = add(parent, 'span', `chip t-${tone}` + (label ? '' : ' bare'));
    add(chip, 'span', '', icon).setAttribute('aria-hidden', 'true');
    if (label) add(chip, 'span', 'chip-label', label);
  }

  const heading = node => node.heading || (node.kicker ? node.kicker + ' · ' : '') + node.title;
  const branchState = branch => [branch.state, branch.progress].filter(Boolean).join(' · ');

  function pickable(el, node) {
    el.type = 'button';
    el.dataset.node = node.id;
    el.addEventListener('click', () => select(node, el));
    return el;
  }

  function addRow(parent, node) {
    const row = pickable(add(parent, 'button', 'row'), node);
    add(row, 'span', 'row-title', node.title);
    if (node.chip) addChip(row, node.chip[0] ? node.chip : ['To do', node.chip[1], node.chip[2]]);
    return row;
  }

  function markSelected() {
    for (const el of app.querySelectorAll('[data-node]')) el.classList.toggle('selected', el.dataset.node === selected);
  }

  function closeInspector() {
    if (inspector.hidden) return;
    inspector.hidden = true;
    selected = null;
    markSelected();
    if (opener && opener.isConnected) opener.focus({ preventScroll: true });
  }

  function select(node, el) {
    selected = node.id;
    if (!inspector.contains(el)) opener = el;
    inspector.replaceChildren();
    const top = add(inspector, 'div', 'ins-top');
    add(top, 'div', 'ins-title', heading(node));
    const close = add(top, 'button', 'ins-close', '×');
    close.type = 'button';
    close.setAttribute('aria-label', 'Close details');
    close.addEventListener('click', closeInspector);
    if (node.progress) add(inspector, 'div', 'row-sub', node.id === 'goal' ? node.progress : branchState(node));
    // A job's leaves repeat its own fields; a Lead's leaf adds its finish line or warning.
    const extra = node.chip ? [] : (node.leaves || []).flatMap(leaf => leaf.fields);
    for (const [label, text] of [...node.fields, ...extra]) {
      add(inspector, 'div', 'ins-label', label);
      addRich(add(inspector, 'div', 'ins-text'), text);
    }
    if (Array.isArray(node.cards) && node.cards.length) {
      add(inspector, 'div', 'ins-label', 'Jobs');
      for (const id of node.cards) addRow(inspector, nodes.get(id));
    }
    inspector.hidden = false;
    inspector.scrollTop = 0;
    placeInspector();
    markSelected();
    if (!el.isConnected) close.focus({ preventScroll: true });
  }

  function placeInspector() {
    if (inspector.hidden || !opener || !opener.isConnected) return;
    const frame = app.getBoundingClientRect(), node = opener.getBoundingClientRect();
    inspector.style.maxHeight = Math.max(200, Math.min(app.clientHeight - 20, window.innerHeight - 20)) + 'px';
    inspector.classList.toggle('on-left', list.hidden && node.left + node.width / 2 > frame.left + frame.width / 2 + 2);
    const wanted = node.top - frame.top - 40;
    inspector.style.top = Math.max(10, Math.min(wanted, app.clientHeight - inspector.offsetHeight - 10)) + 'px';
  }

  function makeNode(node, className) {
    const el = pickable(add(stage, 'button', 'node ' + className), node);
    const [x, y, w, h] = boxes[node.id];
    Object.assign(el.style, { left: x + 'px', top: y + 'px', width: w + 'px', height: h + 'px' });
    return el;
  }

  function drawHero() {
    const root = BOARD.root;
    const el = makeNode(root, 'hero');
    add(el, 'span', 'hero-kicker', 'The goal');
    add(el, 'span', 'hero-text clamp', root.card);
    add(el, 'span', 'hero-pill', root.progress);
  }

  function drawBranch(branch) {
    const node = nodes.get(branch.id);
    const el = makeNode(node, `pill t-${branch.tone} k-${branch.trunk}`);
    const badge = add(el, 'span', 'badge', branch.badge);
    const svg = addSvg(badge, 'svg', { viewBox: '0 0 28 28', 'aria-hidden': 'true' });
    addSvg(svg, 'circle', { cx: 14, cy: 14, r: 12.5 });
    if (branch.ratio) {
      addSvg(svg, 'circle', {
        class: 'ring', cx: 14, cy: 14, r: 12.5, pathLength: 100,
        'stroke-dasharray': `${branch.ratio * 100} 100`, transform: 'rotate(-90 14 14)',
      });
    }
    const text = add(el, 'span', 'pill-text');
    add(text, 'span', 'pill-title', branch.title);
    const sub = add(text, 'span', 'pill-sub');
    if (branch.state) add(sub, 'span', 'pill-state', branch.state);
    if (branch.progress) add(sub, 'span', '', (branch.state ? ' · ' : '') + branch.progress);
    for (const id of branch.cards) drawCard(nodes.get(id));
  }

  function drawCard(node) {
    const el = makeNode(node, `card t-${node.chip[1]}`);
    add(el, 'span', 'card-text clamp', node.card);
    addChip(el, node.chip);
  }

  function drawMap() {
    stage.style.width = mapW + 'px';
    stage.style.height = mapH + 'px';
    const svg = addSvg(stage, 'svg', { class: 'edges', width: mapW, height: mapH, viewBox: `0 0 ${mapW} ${mapH}`, 'aria-hidden': 'true' });
    for (const kind of ['twig', 'dashed', 'muted', 'main']) {
      for (const edge of edges) if (edge.kind === kind) addSvg(svg, 'path', { class: 'e-' + kind, d: edge.d });
    }
    drawHero();
    BOARD.branches.forEach(drawBranch);
    if (boxes.empty) {
      const [x, y, w, h] = boxes.empty;
      const note = add(stage, 'div', 'note', BOARD.warnings.length
        ? 'No readable jobs on this board. Tap the goal to see the board warnings.'
        : 'No jobs on this board yet. Add rows to the Jobs table and regenerate.');
      Object.assign(note.style, { left: x + 'px', top: y + 'px', width: w + 'px', height: h + 'px' });
    }
  }

  function drawList() {
    addRow(add(list, 'div', 'list-head'), BOARD.root);
    for (const branch of BOARD.branches) {
      const head = addRow(add(list, 'div', 'list-head'), nodes.get(branch.id));
      add(head, 'span', 'row-sub', branchState(branch));
      for (const id of branch.cards) {
        const node = nodes.get(id);
        const row = addRow(list, node);
        for (const leaf of node.leaves) add(row, 'span', 'row-sub', `${leaf.title}: ${leaf.sub}`);
      }
    }
  }

  // Zoom keeps the point at (px, py) inside the canvas still.
  function zoomTo(next, px = canvas.clientWidth / 2, py = canvas.clientHeight / 2) {
    const before = sizer.getBoundingClientRect(), frame = canvas.getBoundingClientRect();
    const mapX = (px + frame.left - before.left) / scale, mapY = (py + frame.top - before.top) / scale;
    scale = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, next));
    sizer.style.width = mapW * scale + 'px';
    sizer.style.height = mapH * scale + 'px';
    stage.style.transform = `scale(${scale})`;
    const after = sizer.getBoundingClientRect();
    canvas.scrollLeft += after.left + mapX * scale - frame.left - px;
    canvas.scrollTop += after.top + mapY * scale - frame.top - py;
  }

  // Desktop widths open on the whole map. Narrow frames open at a readable size, centred on
  // the goal, and scroll sideways; Fit always shows everything.
  function fit() {
    const floor = touched || canvas.clientWidth >= 1000 ? 0 : READABLE;
    const room = standalone ? Math.max(420, window.innerHeight - canvas.offsetTop) : 420;
    const byHeight = standalone ? room / mapH : Infinity;
    const next = Math.max(floor, Math.min(1.1, canvas.clientWidth / mapW, byHeight));
    canvas.style.height = Math.max(room, Math.ceil(mapH * next) + (canvas.clientWidth < mapW * next ? 16 : 0)) + 'px';
    zoomTo(next);
    const [x, y, w, h] = boxes.goal;
    canvas.scrollLeft = (x + w / 2) * scale - canvas.clientWidth / 2;
    canvas.scrollTop = (y + h / 2) * scale - canvas.clientHeight / 2;
    placeInspector();
  }

  function setView(view) {
    closeInspector();
    canvas.hidden = view !== 'radial';
    list.hidden = view !== 'list';
    for (const name of ['radial', 'list']) $('btn-' + name).setAttribute('aria-pressed', String(name === view));
    for (const name of ['fit', 'in', 'out']) $('btn-' + name).disabled = view !== 'radial';
    if (view === 'radial') fit();
  }

  // A 1px canvas resolves any CSS colour syntax the host theme uses.
  function matchTheme() {
    app.classList.remove('dark');
    const pen = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
    if (!pen) return;
    pen.fillStyle = getComputedStyle(app).backgroundColor;
    pen.fillRect(0, 0, 1, 1);
    const [r, g, b, alpha] = pen.getImageData(0, 0, 1, 1).data;
    app.classList.toggle('dark', alpha > 127 && 0.299 * r + 0.587 * g + 0.114 * b < 110);
    if (standalone) document.documentElement.style.background = getComputedStyle(app).backgroundColor;
  }

  let pan = null;
  canvas.addEventListener('pointerdown', event => {
    if (event.pointerType === 'mouse' && event.button === 0) {
      pan = { x: event.clientX, y: event.clientY, left: canvas.scrollLeft, top: canvas.scrollTop, moved: false };
    }
  });
  window.addEventListener('pointermove', event => {
    if (!pan) return;
    const dx = event.clientX - pan.x, dy = event.clientY - pan.y;
    if (!pan.moved && Math.hypot(dx, dy) < 5) return;
    pan.moved = true;
    canvas.classList.add('panning');
    canvas.scrollLeft = pan.left - dx;
    canvas.scrollTop = pan.top - dy;
  });
  function endPan() {
    canvas.classList.remove('panning');
    // The click that ends a drag still has to see that it was a drag.
    const finished = pan;
    setTimeout(() => { if (pan === finished) pan = null; });
  }
  window.addEventListener('pointerup', endPan);
  window.addEventListener('pointercancel', endPan);
  canvas.addEventListener('click', event => {
    if (pan && pan.moved) event.stopPropagation();
    else if (!event.target.closest('.node')) closeInspector();
  }, true);
  canvas.addEventListener('wheel', event => {
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    touched = true;
    const frame = canvas.getBoundingClientRect();
    zoomTo(scale * Math.exp(-event.deltaY * 0.004), event.clientX - frame.left, event.clientY - frame.top);
  }, { passive: false });
  document.addEventListener('keydown', event => { if (event.key === 'Escape') closeInspector(); });

  $('board-title').textContent = BOARD.title;
  document.querySelector('title').textContent = 'Mind Map · ' + BOARD.title;
  $('btn-radial').addEventListener('click', () => setView('radial'));
  $('btn-list').addEventListener('click', () => setView('list'));
  $('btn-fit').addEventListener('click', () => { touched = true; fit(); });
  $('btn-in').addEventListener('click', () => { touched = true; zoomTo(scale * 1.25); });
  $('btn-out').addEventListener('click', () => { touched = true; zoomTo(scale / 1.25); });

  matchTheme();
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', matchTheme);
  drawMap();
  drawList();
  setView('radial');
  // Also covers a preview frame that starts hidden at zero width.
  let width = canvas.clientWidth;
  new ResizeObserver(() => {
    if (canvas.hidden || canvas.clientWidth === width) return;
    width = canvas.clientWidth;
    matchTheme();
    fit();
  }).observe(app);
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
