"""
Canvas Submissions Puller
-------------------------
Downloads every file submitted across every Canvas course the user has
been enrolled in (active + completed). Used as a corpus of own writing
for matching voice when drafting future submission content.

Two-pass approach:

1. Per-course Submissions API
   /api/v1/courses/:id/students/submissions
   Catches active and completed courses where the endpoint is accessible.

2. User Files fallback
   /api/v1/users/self/folders/by_path/submissions  +  walk the tree
   Canvas auto-files a copy of every uploaded submission under
   My Files → submissions/. This fallback catches older / restricted
   courses whose Submissions API returns empty.

Auto-discovers all enrolled courses, so newly-enrolled subjects and
repeat-enrolment in the same subject (different course_id per attempt)
are both picked up. Filename embeds the term so repeats are distinct.

Setup:
    python3 -m pip install requests

Usage:
    python3 canvas_pull_submissions.py            # full pull
    python3 canvas_pull_submissions.py --dry-run  # list what would download

Re-runs skip files already present locally so it's safe to run repeatedly.

Files land flat in:
    /home/spud/Documents/Submissions_Archive/

Filename patterns:
    <course_code>__<term>__<assignment>__<original>   (per-course API)
    myfiles__<folder_path>__<original>                (User Files fallback)
"""

import sys
import json
import re
import time
from pathlib import Path

try:
    import requests
except ImportError:
    print("Missing dependency. Run:  python3 -m pip install requests")
    sys.exit(1)


CONFIG_FILE = Path(__file__).parent / "canvas_config.json"
CANVAS_BASE = "https://rmit.instructure.com"
TARGET_DIR = Path("/home/spud/Documents/Submissions_Archive")


def load_config():
    if not CONFIG_FILE.exists():
        print(f"No config at {CONFIG_FILE}")
        sys.exit(1)
    with open(CONFIG_FILE) as f:
        return json.load(f)


def sanitize(s, max_len=80):
    """Make a string safe for filenames. Strips path-bad chars, collapses whitespace."""
    if not s:
        return "untitled"
    s = re.sub(r"[\\/:*?\"<>|]", "_", str(s))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:max_len]


def short_term(term):
    """Extract a compact term tag like '2026H1' from Canvas term metadata."""
    if not term:
        return "unknown-term"
    name = term.get("name") or ""
    # Look for things like 'First Half 2026', 'Second Half 2025', 'Half 1 2024', etc.
    year_m = re.search(r"(20\d{2})", name)
    year = year_m.group(1) if year_m else "????"
    if re.search(r"first|h1|half\s*1", name, re.I):
        return f"{year}H1"
    if re.search(r"second|h2|half\s*2", name, re.I):
        return f"{year}H2"
    if year_m:
        return year
    return sanitize(name, 20) or "unknown-term"


def get_all_pages(session, url, params=None):
    """Follow Canvas Link header pagination and return all items."""
    items = []
    params = dict(params or {})
    params["per_page"] = 100
    while url:
        r = session.get(url, params=params, timeout=60)
        r.raise_for_status()
        data = r.json()
        if isinstance(data, list):
            items.extend(data)
        else:
            items.append(data)
        url = r.links.get("next", {}).get("url")
        params = None
    return items


def list_all_courses(session):
    """Every course this user has been enrolled in (active + completed + concluded)."""
    url = f"{CANVAS_BASE}/api/v1/users/self/courses"
    params = {
        "state[]": ["available", "completed"],
        "enrollment_state[]": ["active", "completed"],
        "include[]": ["term"],
    }
    courses = get_all_pages(session, url, params)
    # Filter restricted/hidden entries that lack basic metadata
    return [c for c in courses if c.get("name")]


def list_my_submissions(session, course_id):
    """All of MY submissions for one course, with attachments + history."""
    url = f"{CANVAS_BASE}/api/v1/courses/{course_id}/students/submissions"
    params = {
        "student_ids[]": "self",
        "include[]": ["submission_history", "attachments", "assignment"],
        "workflow_state": "submitted",
    }
    try:
        return get_all_pages(session, url, params)
    except requests.HTTPError as e:
        # Some old courses block this endpoint. Fall back per-assignment.
        if e.response is not None and e.response.status_code in (401, 403, 404):
            return list_my_submissions_per_assignment(session, course_id)
        raise


def list_my_submissions_per_assignment(session, course_id):
    """Fallback: iterate assignments and fetch user's submission individually."""
    asg_url = f"{CANVAS_BASE}/api/v1/courses/{course_id}/assignments"
    try:
        assignments = get_all_pages(session, asg_url)
    except requests.HTTPError:
        return []

    out = []
    for a in assignments:
        sub_url = (
            f"{CANVAS_BASE}/api/v1/courses/{course_id}/assignments/{a['id']}"
            f"/submissions/self"
        )
        try:
            r = session.get(
                sub_url,
                params={"include[]": ["submission_history", "attachments"]},
                timeout=60,
            )
            if r.status_code == 200:
                sub = r.json()
                sub["assignment"] = a
                out.append(sub)
        except requests.RequestException:
            continue
    return out


def collect_attachments(submission):
    """Pull attachments from the latest submission + every historical attempt."""
    seen_ids = set()
    out = []
    for source in [submission] + (submission.get("submission_history") or []):
        for att in source.get("attachments") or []:
            aid = att.get("id")
            if aid is None or aid in seen_ids:
                continue
            seen_ids.add(aid)
            out.append(att)
    return out


def download(session, att, target_path, dry_run=False):
    """Download a single attachment. Skip if already present."""
    if target_path.exists() and target_path.stat().st_size > 0:
        return "skip"
    if dry_run:
        return "would_download"
    url = att.get("url")
    if not url:
        return "no_url"
    r = session.get(url, stream=True, timeout=120)
    r.raise_for_status()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with open(target_path, "wb") as f:
        for chunk in r.iter_content(chunk_size=64 * 1024):
            if chunk:
                f.write(chunk)
    return "downloaded"


# --- User Files API fallback ---------------------------------------------
#
# Canvas auto-creates a "submissions/<assignment-folder>/" tree under the user's
# personal Files. Files there are accessible even when the per-course Submissions
# endpoint is blocked (older courses, concluded enrolments, restricted access).

# Folders to skip when walking the whole Files tree. Lowercased for compare.
SKIP_FOLDERS = {
    "conversation attachments",
    "discussion attachments",
    "profile pictures",
    "quizzes",  # auto-graded quiz answer files, not human-written prose
}

# File extensions that look like submission content. Keep broad.
KEEP_EXTS = {
    ".docx", ".doc", ".pdf", ".odt", ".rtf", ".txt", ".md",
    ".xlsx", ".xls", ".csv", ".ods",
    ".pptx", ".ppt", ".odp", ".key",
    ".png", ".jpg", ".jpeg", ".gif", ".webp",
    ".pkt", ".pka", ".mpp", ".vsd", ".vsdx",
    ".zip", ".7z",
    ".java", ".py", ".js", ".html", ".css", ".sql", ".sh",
    ".xml", ".json", ".yaml", ".yml",
}


def get_user_files_root(session):
    """Resolve the user's root personal-Files folder id."""
    try:
        r = session.get(
            f"{CANVAS_BASE}/api/v1/users/self/folders/root",
            timeout=30,
        )
        r.raise_for_status()
        return r.json()
    except requests.RequestException:
        pass

    # Fallback: list top-level folders and find the one with no parent
    try:
        folders = get_all_pages(
            session, f"{CANVAS_BASE}/api/v1/users/self/folders"
        )
        for f in folders:
            if not f.get("parent_folder_id"):
                return f
    except requests.RequestException:
        pass
    return None


def walk_folder(session, folder_id, path_prefix=""):
    """Recursively yield (path, file_dict) for every file under folder_id."""
    # Files directly inside this folder
    try:
        files = get_all_pages(
            session, f"{CANVAS_BASE}/api/v1/folders/{folder_id}/files"
        )
    except requests.HTTPError:
        files = []
    for f in files:
        yield (path_prefix, f)

    # Recurse into subfolders
    try:
        subs = get_all_pages(
            session, f"{CANVAS_BASE}/api/v1/folders/{folder_id}/folders"
        )
    except requests.HTTPError:
        subs = []
    for sub in subs:
        name = (sub.get("name") or "").strip()
        if name.lower() in SKIP_FOLDERS:
            continue
        next_prefix = f"{path_prefix}/{name}" if path_prefix else name
        yield from walk_folder(session, sub["id"], next_prefix)


def pull_user_files_submissions(session, totals, dry_run=False):
    """Walk the user's entire personal Files tree and pull submission-like files
    that the per-course API missed. Filters by file extension to skip noise."""
    print("\nScanning user Files (full My Files tree) for anything the "
          "per-course Submissions API missed ...")
    root = get_user_files_root(session)
    if not root:
        print("  (could not resolve user Files root - skipping fallback)")
        return

    print(f"  walking from root folder '{root.get('name','?')}' (id={root.get('id')})")

    seen = 0
    for path_prefix, f in walk_folder(session, root["id"]):
        seen += 1
        orig = f.get("display_name") or f.get("filename") or f"file{f.get('id','x')}"
        ext = ("." + orig.rsplit(".", 1)[-1].lower()) if "." in orig else ""
        if ext and ext not in KEEP_EXTS:
            continue

        path_tag = sanitize(path_prefix.replace("/", "_"), 90) or "myfiles-root"
        fname = f"myfiles__{path_tag}__{sanitize(orig, 80)}"
        target = TARGET_DIR / fname

        # Skip if same original filename was already pulled via the per-course pass
        if not target.exists():
            existing = list(TARGET_DIR.glob(f"*__{sanitize(orig, 80)}"))
            if existing:
                totals["skip"] = totals.get("skip", 0) + 1
                continue

        att = {"url": f.get("url")}
        try:
            result = download(session, att, target, dry_run=dry_run)
        except requests.RequestException as e:
            print(f"  ! {fname}: {e}")
            totals["error"] = totals.get("error", 0) + 1
            continue

        totals[result] = totals.get(result, 0) + 1
        marker = {"downloaded": "+", "skip": ".", "would_download": "?", "no_url": "-"}.get(result, "?")
        print(f"  {marker} {fname}")

        if result == "downloaded":
            time.sleep(0.1)

    if seen == 0:
        print("  (no files found anywhere in My Files - that's unexpected, "
              "check API token has user:read_files scope)")


def main():
    dry_run = "--dry-run" in sys.argv

    cfg = load_config()
    token = cfg["token"]

    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {token}"

    print("Listing all enrolled courses ...")
    courses = list_all_courses(session)
    print(f"  found {len(courses)} courses")

    if not courses:
        print("No courses returned. Check token + permissions.")
        return

    if not dry_run:
        TARGET_DIR.mkdir(parents=True, exist_ok=True)

    totals = {"downloaded": 0, "skip": 0, "would_download": 0, "no_url": 0, "error": 0}

    for c in courses:
        code = c.get("course_code") or f"course{c['id']}"
        name = c.get("name", "")
        term_tag = short_term(c.get("term"))
        print(f"\n[{code} | {term_tag}] {name}")

        try:
            submissions = list_my_submissions(session, c["id"])
        except requests.HTTPError as e:
            print(f"  ! cannot list submissions ({e})")
            totals["error"] += 1
            continue

        with_files = [s for s in submissions if collect_attachments(s)]
        if not with_files:
            print("  (no submissions with attached files)")
            continue

        for sub in with_files:
            asg = sub.get("assignment") or {}
            asg_name = asg.get("name") or f"assignment-{sub.get('assignment_id', '?')}"

            for att in collect_attachments(sub):
                orig = att.get("display_name") or att.get("filename") or f"file{att.get('id','x')}"
                # <code>__<term>__<assignment>__<original>
                fname = (
                    f"{sanitize(code, 30)}__"
                    f"{sanitize(term_tag, 15)}__"
                    f"{sanitize(asg_name, 60)}__"
                    f"{sanitize(orig, 80)}"
                )
                target = TARGET_DIR / fname

                try:
                    result = download(session, att, target, dry_run=dry_run)
                except requests.RequestException as e:
                    print(f"  ! {fname}: {e}")
                    totals["error"] += 1
                    continue

                totals[result] = totals.get(result, 0) + 1
                marker = {"downloaded": "+", "skip": ".", "would_download": "?", "no_url": "-"}.get(result, "?")
                print(f"  {marker} {fname}")

                if result == "downloaded":
                    time.sleep(0.1)  # be nice to the Canvas server

    # User-files fallback: catches subjects where the Submissions API returned
    # empty (older courses, restricted access) but the file still exists under
    # My Files → submissions/.
    pull_user_files_submissions(session, totals, dry_run=dry_run)

    print("\n--- Summary ---")
    for k, v in totals.items():
        if v:
            print(f"  {k}: {v}")
    print(f"\nFiles in {TARGET_DIR}")
    if dry_run:
        print("(DRY RUN - no files written)")


if __name__ == "__main__":
    main()
