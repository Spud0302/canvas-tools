"""
Canvas Assessment Due-Date Puller
---------------------------------
Pulls every assignment (with due dates) from the configured Canvas courses,
prints them sorted, and writes a checklist note into the Obsidian vault.

Tick state is preserved on re-run: any `- [x]` line in the existing note
whose date/course/assessment text still matches stays ticked.

Setup:
    python3 -m pip install requests

Usage:
    python3 canvas_due_dates.py
"""

import sys
import json
import re
from datetime import datetime, timezone
from pathlib import Path

try:
    import requests
except ImportError:
    print("Missing dependency. Run:  python3 -m pip install requests")
    sys.exit(1)


CONFIG_FILE = Path(__file__).parent / "canvas_config.json"
CANVAS_BASE = "https://rmit.instructure.com"
VAULT_NOTE = Path("/home/spud/Documents/Jack/Dip Info Tech (Adv Networking)/_Uni Assessment Calendar.md")

# Shorten the long Canvas course names for display.
COURSE_SHORT = {
    "Apply intermediate object-oriented language skills": "OOP / Java",
    "Design, build and test network servers": "Design/Build Servers",
    "Enterprise Virtualisation": "Enterprise Virtualisation",
    "ICT Projects": "ICT Projects",
    "Manage network security": "Manage Network Security",
    "Network infrastructure": "Network Infrastructure",
    "Plan, implement and test enterprise communication solutions": "Enterprise Comms",
}


def load_config():
    if not CONFIG_FILE.exists():
        print(f"No config at {CONFIG_FILE}")
        sys.exit(1)
    with open(CONFIG_FILE) as f:
        return json.load(f)


def get_all_pages(session, url, params=None):
    items = []
    params = dict(params or {})
    params["per_page"] = 100
    while url:
        r = session.get(url, params=params, timeout=30)
        r.raise_for_status()
        items.extend(r.json())
        url = r.links.get("next", {}).get("url")
        params = None
    return items


def parse_dt(s):
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def rel_days(due, now):
    if not due:
        return "no date"
    d = (due.date() - now.date()).days
    if d == 0:
        return "today"
    if d == 1:
        return "tomorrow"
    if d > 0:
        return f"in {d}d"
    return f"{-d}d ago"


def fmt(dt):
    if not dt:
        return "—"
    return dt.astimezone().strftime("%a %d %b %Y, %I:%M %p").lstrip("0")


def short(cname):
    base = cname.replace(" (2605)", "").strip()
    return COURSE_SHORT.get(base, base)


MY_SECTION = "J5CA"
_SECTION_CODE = re.compile(r"\b[A-Z]\d[A-Z]{1,2}\b")


def other_section(name):
    """True if the assignment name is restricted to a section that isn't J5CA."""
    codes = set(_SECTION_CODE.findall(name.replace("for", "for ")))
    if not codes or MY_SECTION in codes:
        return False
    low = name.lower()
    return any(w in low for w in ("group only", "section", "only-", "only -", "group"))


def task_payload(due, cname, name, pts):
    """The stable text of a checklist line (no status tag, no relative-days, no checkbox)."""
    when = fmt(due) if due else "no due date"
    ptsstr = f" ({pts:g} pts)" if pts else ""
    return f"**{when}** — {short(cname)} — {name}{ptsstr}"


def submission_state(sub):
    """(submitted: bool, tag: str) derived from a Canvas assignment 'submission' object."""
    sub = sub or {}
    ws = sub.get("workflow_state")
    submitted = bool(sub.get("submitted_at")) or ws in ("submitted", "pending_review", "graded")
    if sub.get("excused"):
        return True, "excused"
    if ws == "graded":
        grade = sub.get("grade")
        score = sub.get("score")
        if grade not in (None, ""):
            return True, f"graded: {grade}"
        if score is not None:
            return True, f"graded: {score:g}"
        return True, "graded"
    if submitted:
        return True, "submitted"
    if sub.get("missing"):
        return False, "missing"
    return False, ""


def lock_state(due, lock, now):
    """Window state given due_at and lock_at:
    "on time"   — now <= due
    "late open" — past due, but lock_at is None or in future
    "closed"    — lock_at in the past
    """
    if lock is not None and lock < now:
        return "closed"
    if due is not None and due < now:
        return "late open"
    return "on time"


_REL_SUFFIX = re.compile(r"\s*\*\([^)]*\)\*\s*$")   # trailing "  *(in 5d)*" etc.


def load_checked_payloads(path):
    """Return the set of payload strings that are currently ticked in the note.

    The trailing relative-days suffix (e.g. "  *(in 5d)*") is stripped so the
    payload matches what `task_payload()` produces.
    """
    if not path.exists():
        return set()
    checked = set()
    pat = re.compile(r"^- \[[xX]\] (.*)$")
    for line in path.read_text().splitlines():
        m = pat.match(line.strip())
        if m:
            checked.add(_REL_SUFFIX.sub("", m.group(1)).strip())
    return checked


def main():
    cfg = load_config()
    token = cfg.get("token")
    course_ids = cfg.get("course_ids", [])
    if not token or not course_ids:
        print("Config missing 'token' or 'course_ids'.")
        sys.exit(1)

    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {token}"

    dated = []     # (due_dt, cname, name, pts)
    term_starts = {}

    for cid in course_ids:
        try:
            c = session.get(
                f"{CANVAS_BASE}/api/v1/courses/{cid}",
                params={"include[]": "term"}, timeout=30,
            )
            c.raise_for_status()
            cj = c.json()
        except requests.HTTPError as e:
            print(f"  [course {cid}] error: {e}")
            continue
        cname = cj.get("name", f"course {cid}")
        term = cj.get("term") or {}
        term_starts[cname] = (parse_dt(term.get("start_at")),
                              parse_dt(term.get("end_at")), term.get("name"))

        try:
            assigns = get_all_pages(
                session, f"{CANVAS_BASE}/api/v1/courses/{cid}/assignments",
                params={"include[]": "submission"})
        except requests.HTTPError as e:
            print(f"  [{cname}] assignments error: {e}")
            continue

        for a in assigns:
            due = parse_dt(a.get("due_at"))
            lock = parse_dt(a.get("lock_at"))
            name = a.get("name", "(untitled)")
            pts = a.get("points_possible")
            low = name.lower()
            # Skip: anything without a due date.
            if not due:
                continue
            # Skip: non-assessment learning activities / ICT weekly quizzes.
            if "learning activity" in low:
                continue
            if short(cname) == "ICT Projects" and low.startswith("week "):
                continue
            # Skip: pre-course / pre-requisite "please complete now" quizzes.
            if any(s in low for s in ("please complete now", "pre-course", "pre course",
                                      "precourse", "pre-requisite", "prerequisite")):
                continue
            # Skip: tied to a section other than J5CA.
            if other_section(name):
                continue
            submitted, tag = submission_state(a.get("submission"))
            dated.append((due, cname, name, pts, submitted, tag, lock))

    dated.sort(key=lambda r: r[0])
    now = datetime.now(timezone.utc)
    checked = load_checked_payloads(VAULT_NOTE)

    # An assessment is "done" if Canvas says it's submitted/graded/excused,
    # or it's been ticked manually in the note.
    def is_done(r):
        due, cname, name, pts, submitted, tag, lock = r
        return submitted or task_payload(due, cname, name, pts) in checked

    def closes_suffix(due, lock):
        """Render '· closes <date>' if lock_at differs meaningfully from due_at."""
        if lock is None:
            return ""
        # Don't repeat if lock equals due to the minute.
        if due is not None and abs((lock - due).total_seconds()) < 60:
            return ""
        return f" · closes {fmt(lock)}"

    completed = sorted((r for r in dated if is_done(r)), key=lambda r: r[0], reverse=True)
    pending   = [r for r in dated if not is_done(r)]
    upcoming  = [r for r in pending if lock_state(r[0], r[6], now) == "on time"]
    late_open = [r for r in pending if lock_state(r[0], r[6], now) == "late open"]
    closed    = [r for r in pending if lock_state(r[0], r[6], now) == "closed"]

    # ---- console output ----
    def cprint(rows, title):
        print()
        print("=" * 78)
        print(title)
        print("=" * 78)
        if not rows:
            print("  (none)")
        for due, cname, name, pts, submitted, tag, lock in rows:
            mark = "x" if is_done((due, cname, name, pts, submitted, tag, lock)) else " "
            ptsstr = f" [{pts:g} pts]" if pts else ""
            tagstr = f"  · {tag}" if tag else ""
            closes = closes_suffix(due, lock)
            print(f"  [{mark}] {fmt(due):30}  {rel_days(due, now):9}  "
                  f"{short(cname)[:24]:24}  {name}{ptsstr}{tagstr}{closes}")

    cprint(upcoming, f"UPCOMING / CURRENT  (section {MY_SECTION})")
    cprint(late_open, "PAST DUE — late-submission window still open")
    cprint(completed, "COMPLETED")
    cprint(closed, "CLOSED — submission window has passed")

    # ---- vault note ----
    def task_lines(rows):
        out = []
        for due, cname, name, pts, submitted, tag, lock in rows:
            payload = task_payload(due, cname, name, pts)
            mark = "x" if is_done((due, cname, name, pts, submitted, tag, lock)) else " "
            tagstr = f" · {tag}" if tag else ""
            closes = closes_suffix(due, lock)
            out.append(f"- [{mark}] {payload}{tagstr}  *({rel_days(due, now)}{closes})*")
        return out

    L = []
    L.append("---")
    L.append("tags: [reference, assessments, canvas, due-dates]")
    L.append("topics: [assessment calendar]")
    L.append("---")
    L.append("")
    L.append("# _Uni Assessment Calendar")
    L.append("")
    L.append(f"> [!note] Auto-generated by `Canvas_pull/canvas_due_dates.py` on "
             f"{datetime.now().astimezone().strftime('%a %d %b %Y, %I:%M %p')}. "
             f"Re-run the script to refresh. Each line shows the **due date** (when 'late' tag kicks in) "
             f"and, where it differs, the **closing date** (after which submission is blocked). "
             f"Anything **submitted/graded in Canvas** is auto-ticked and moved to **Completed**; "
             f"you can also tick items manually and those ticks are preserved. Scoped to section "
             f"**{MY_SECTION}**; excludes weekly learning-activity quizzes, pre-course quizzes, "
             f"and items with no due date.")
    L.append("")
    L.append("---")
    L.append("")
    L.append("## Upcoming / current")
    L.append("")
    L.extend(task_lines(upcoming) or ["*(none)*"])
    L.append("")
    L.append("---")
    L.append("")
    L.append("## Past due — late-submission window still open")
    L.append("")
    L.extend(task_lines(late_open) or ["*(none)*"])
    L.append("")
    L.append("---")
    L.append("")
    L.append("## Completed")
    L.append("")
    L.extend(task_lines(completed) or ["*(none yet — tick items above to fill this in)*"])
    L.append("")
    L.append("---")
    L.append("")
    L.append("## Closed — submission window has passed")
    L.append("")
    L.extend(task_lines(closed) or ["*(none)*"])
    L.append("")
    L.append("---")
    L.append("")
    L.append("## Term dates")
    L.append("")
    L.append("| Course | Term | Start | End |")
    L.append("| --- | --- | --- | --- |")
    for cname, (ts, te, tn) in sorted(term_starts.items()):
        L.append(f"| {short(cname)} | {tn or '?'} | {fmt(ts)} | {fmt(te)} |")
    L.append("")

    VAULT_NOTE.write_text("\n".join(L) + "\n")
    print()
    print(f"Wrote vault note: {VAULT_NOTE}  "
          f"({len(upcoming)} upcoming, {len(late_open)} late-open, "
          f"{len(completed)} completed, {len(closed)} closed)")


if __name__ == "__main__":
    main()
