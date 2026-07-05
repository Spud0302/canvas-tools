"""
Canvas Bulk File Downloader
----------------------------
Downloads all files from one or more Canvas courses using the Canvas REST API.
Falls back to scraping modules, pages, and assignments when the Files API is
restricted (403) — which happens when the Files tab is hidden by the teacher.

Setup:
    py -m pip install requests

Usage:
    py canvas_download.py
"""

import sys
import re
import json
from pathlib import Path

try:
    import requests
except ImportError:
    print("Missing dependency. Run:  py -m pip install requests")
    sys.exit(1)


CONFIG_FILE = Path(__file__).parent / "canvas_config.json"
CANVAS_BASE = "https://rmit.instructure.com"

SKIP_EXTENSIONS = {
    # Images
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".tiff", ".ico",
    # Video
    ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv", ".webm", ".m4v",
    # Audio
    ".mp3", ".wav", ".aac", ".ogg", ".flac", ".m4a",
    # Disk images / installers
    ".iso", ".img", ".exe",
}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def load_config():
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE) as f:
            return json.load(f)
    return {}


def save_config(cfg):
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)
    print(f"  Config saved to {CONFIG_FILE}")


# ---------------------------------------------------------------------------
# Canvas API helpers
# ---------------------------------------------------------------------------

def get_all_pages(session, url, params=None, retries=3):
    """Follow Canvas pagination and return all items."""
    import time
    items = []
    params = dict(params or {})
    params["per_page"] = 100
    while url:
        for attempt in range(1, retries + 1):
            try:
                r = session.get(url, params=params, timeout=30)
                r.raise_for_status()
                break
            except requests.exceptions.ConnectionError as e:
                if attempt == retries:
                    raise
                print(f"    [network error] retrying ({attempt}/{retries})...")
                time.sleep(3 * attempt)
        r.raise_for_status()
        data = r.json()
        if isinstance(data, list):
            items.extend(data)
        else:
            items.append(data)
        url = None
        params = {}
        for part in r.headers.get("Link", "").split(","):
            if 'rel="next"' in part:
                m = re.search(r"<(.+?)>", part)
                if m:
                    url = m.group(1)
    return items


def fetch_file_info(session, course_id, file_id):
    """Fetch a single file's metadata by ID."""
    r = session.get(f"{CANVAS_BASE}/api/v1/courses/{course_id}/files/{file_id}")
    if r.status_code == 200:
        return r.json()
    return None


def get_course_name(session, course_id):
    r = session.get(f"{CANVAS_BASE}/api/v1/courses/{course_id}")
    if r.status_code == 200:
        return r.json().get("name", f"Course_{course_id}")
    return f"Course_{course_id}"


# ---------------------------------------------------------------------------
# File collection strategies
# ---------------------------------------------------------------------------

def collect_via_files_api(session, course_id):
    """Strategy 1: direct Files API (works when Files tab is visible)."""
    try:
        files = get_all_pages(session, f"{CANVAS_BASE}/api/v1/courses/{course_id}/files")
        print(f"  [files api] found {len(files)} file(s)")
        return {f["id"]: ("Files API", f) for f in files if f.get("url")}
    except requests.HTTPError as e:
        if e.response.status_code in (401, 403):
            print("  [files api] restricted — trying fallback strategies...")
        else:
            print(f"  [files api] HTTP {e.response.status_code}")
        return {}


def collect_via_modules(session, course_id):
    """Strategy 2: walk modules and pull File-type items, plus parse page/HTML bodies."""
    found = {}
    locked = []  # (module_name, item_title) pairs we couldn't access

    try:
        modules = get_all_pages(session, f"{CANVAS_BASE}/api/v1/courses/{course_id}/modules")
    except requests.HTTPError as e:
        print(f"  [modules] not accessible (HTTP {e.response.status_code})")
        return found

    if not modules:
        print("  [modules] no modules found")
        return found

    print(f"  [modules] found {len(modules)} module(s)")
    type_counts = {}

    for mod in modules:
        mod_name = mod.get("name", "Unknown Module")
        mod_locked = mod.get("locked_for_user", False)

        try:
            items = get_all_pages(
                session,
                f"{CANVAS_BASE}/api/v1/courses/{course_id}/modules/{mod['id']}/items"
            )
        except (requests.HTTPError, requests.exceptions.ConnectionError) as e:
            print(f"    [{mod_name}] skipped — {e}")
            continue

        for item in items:
            item_type = item.get("type", "Unknown")
            type_counts[item_type] = type_counts.get(item_type, 0) + 1
            item_title = item.get("title", "untitled")
            item_locked = item.get("locked_for_user", False) or mod_locked

            if item_type == "File":
                file_id = item.get("content_id")
                if file_id and file_id not in found:
                    info = fetch_file_info(session, course_id, file_id)
                    if info and info.get("url"):
                        found[file_id] = (mod_name, info)
                    elif item_locked:
                        locked.append((mod_name, item_title))
                    elif info:
                        # File exists but has no URL — try the external URL on the item
                        ext_url = item.get("external_url") or item.get("url")
                        if ext_url and ext_url.startswith(CANVAS_BASE):
                            # Might be a direct file link
                            info["url"] = ext_url
                            found[file_id] = (mod_name, info)
                        else:
                            locked.append((mod_name, item_title))

            # Also parse inline file links from Page items
            page_url = item.get("page_url")
            if item_type == "Page" and page_url and not item_locked:
                try:
                    detail = session.get(
                        f"{CANVAS_BASE}/api/v1/courses/{course_id}/pages/{page_url}"
                    ).json()
                    body = detail.get("body") or ""
                    for fid_str in re.findall(rf"/courses/{course_id}/files/(\d+)", body):
                        fid = int(fid_str)
                        if fid not in found:
                            info = fetch_file_info(session, course_id, fid)
                            if info and info.get("url"):
                                found[fid] = (mod_name, info)
                except Exception:
                    pass

    if type_counts:
        print(f"  [modules] item types: {type_counts}")
    print(f"  [modules] found {len(found)} downloadable file(s)")

    if locked:
        print(f"\n  [!] {len(locked)} item(s) locked behind completion requirements:")
        for mod_name, title in locked:
            print(f"      {mod_name} / {title}")
        print()

    return found


def collect_via_pages(session, course_id):
    """Strategy 3: parse file IDs embedded in page HTML bodies."""
    found = {}
    try:
        pages = get_all_pages(session, f"{CANVAS_BASE}/api/v1/courses/{course_id}/pages")
    except requests.HTTPError as e:
        print(f"  [pages] not accessible (HTTP {e.response.status_code})")
        return found

    for page in pages:
        page_title = page.get("title", "Pages")
        try:
            detail = session.get(
                f"{CANVAS_BASE}/api/v1/courses/{course_id}/pages/{page['url']}"
            ).json()
        except Exception:
            continue
        body = detail.get("body") or ""
        # Canvas embeds files as /courses/<id>/files/<file_id>
        for file_id_str in re.findall(rf"/courses/{course_id}/files/(\d+)", body):
            file_id = int(file_id_str)
            if file_id not in found:
                info = fetch_file_info(session, course_id, file_id)
                if info and info.get("url"):
                    found[file_id] = (page_title, info)

    print(f"  [pages] found {len(found)} file(s)")
    return found


def collect_via_assignments(session, course_id):
    """Strategy 4: parse file IDs embedded in assignment descriptions."""
    found = {}
    try:
        assignments = get_all_pages(
            session, f"{CANVAS_BASE}/api/v1/courses/{course_id}/assignments"
        )
    except requests.HTTPError as e:
        print(f"  [assignments] not accessible (HTTP {e.response.status_code})")
        return found

    for assignment in assignments:
        label = assignment.get("name", "Assignment")
        body = assignment.get("description") or ""
        for file_id_str in re.findall(rf"/courses/{course_id}/files/(\d+)", body):
            file_id = int(file_id_str)
            if file_id not in found:
                info = fetch_file_info(session, course_id, file_id)
                if info and info.get("url"):
                    found[file_id] = (label, info)

    print(f"  [assignments] found {len(found)} file(s)")
    return found


def collect_all_files(session, course_id):
    """Run all strategies and merge results, deduplicating by file ID."""
    all_files = {}
    all_files.update(collect_via_files_api(session, course_id))

    # Always run fallbacks — they may find files not listed in the Files API
    all_files.update(collect_via_modules(session, course_id))
    all_files.update(collect_via_pages(session, course_id))
    all_files.update(collect_via_assignments(session, course_id))

    return all_files  # {file_id: (label/folder, file_info)}


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

def sanitise(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(". ")


def download_file(session, label, file_info, dest_dir):
    # Use label (module name / page title) as subfolder
    sub = sanitise(label) if label else ""
    target_dir = dest_dir / sub if sub else dest_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    filename = sanitise(file_info.get("display_name") or file_info.get("filename") or "file")

    ext = Path(filename).suffix.lower()
    if ext in SKIP_EXTENSIONS:
        print(f"  [skip type] {filename}")
        return

    dest_path = target_dir / filename

    if dest_path.exists():
        print(f"  [skip] {dest_path.relative_to(dest_dir)}")
        return

    # Skip if a clean-named version of this file already exists
    clean_name = _base_name(filename)
    if clean_name != filename.lower() and (target_dir / clean_name).exists():
        print(f"  [skip clean exists] {filename}")
        return

    url = file_info.get("url")
    if not url:
        print(f"  [no url] {filename}")
        return

    import time

    def fmt_size(n):
        if n >= 1_048_576:
            return f"{n / 1_048_576:.1f} MB"
        if n >= 1024:
            return f"{n / 1024:.1f} KB"
        return f"{n} B"

    def fmt_speed(bps):
        if bps >= 1_048_576:
            return f"{bps / 1_048_576:.1f} MB/s"
        if bps >= 1024:
            return f"{bps / 1024:.0f} KB/s"
        return f"{bps:.0f} B/s"

    def draw_progress(done, total, speed, width=30):
        if total:
            pct = done / total
            filled = int(width * pct)
            bar = "#" * filled + "-" * (width - filled)
            size_str = f"{fmt_size(done)}/{fmt_size(total)}"
        else:
            bar = "?" * width
            size_str = fmt_size(done)
        speed_str = fmt_speed(speed) if speed else "---"
        print(f"\r  {bar} {size_str}  {speed_str}    ", end="", flush=True)

    for attempt in range(1, 4):
        try:
            with session.get(url, stream=True, timeout=120) as r:
                r.raise_for_status()
                total = int(r.headers.get("content-length", 0))
                downloaded = 0
                t_start = time.monotonic()
                t_last = t_start
                bytes_since_last = 0
                speed = 0.0

                print(f"  Downloading: {filename}")
                with open(dest_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        f.write(chunk)
                        downloaded += len(chunk)
                        bytes_since_last += len(chunk)
                        now = time.monotonic()
                        elapsed = now - t_last
                        if elapsed >= 0.5:
                            speed = bytes_since_last / elapsed
                            t_last = now
                            bytes_since_last = 0
                        draw_progress(downloaded, total, speed)

            draw_progress(downloaded, total, downloaded / max(time.monotonic() - t_start, 0.001))
            print(f"\n  [ok] {dest_path.relative_to(dest_dir)}")
            return
        except requests.exceptions.ConnectionError:
            print()
            if attempt == 3:
                print(f"  [error] {filename}: network error after 3 attempts")
            else:
                print(f"  [retry {attempt}] {filename}...")
                time.sleep(3 * attempt)
                if dest_path.exists():
                    dest_path.unlink()
        except Exception as e:
            print()
            print(f"  [error] {filename}: {e}")
            if dest_path.exists():
                dest_path.unlink()
            return


# ---------------------------------------------------------------------------
# Cleanup — deduplicate and rename suffixed files
# ---------------------------------------------------------------------------

_SUFFIX_PATTERNS = [
    re.compile(r"\s*\(\d+\)$"),
    re.compile(r"-\d+$"),
]


def _strip_suffixes(stem: str) -> str:
    while True:
        new = stem
        for pat in _SUFFIX_PATTERNS:
            new = pat.sub("", new).strip()
        if new == stem:
            break
        stem = new
    return stem


def _base_name(filename: str) -> str:
    p = Path(filename)
    return (_strip_suffixes(p.stem) + p.suffix).lower()


def _is_suffixed(filename: str) -> bool:
    return _strip_suffixes(Path(filename).stem) != Path(filename).stem


def cleanup_dir(dest_dir: Path):
    """Delete duplicate files then rename any remaining suffixed files."""
    from collections import defaultdict

    # --- Step 1: delete duplicates ---
    groups = defaultdict(list)
    for f in dest_dir.rglob("*"):
        if f.is_file():
            groups[(f.parent, _base_name(f.name))].append(f)

    deleted = 0
    for (_, _), files in groups.items():
        if len(files) < 2:
            continue
        no_suffix = [f for f in files if not _is_suffixed(f.name)]
        suffixed  = [f for f in files if _is_suffixed(f.name)]
        dupes = (suffixed + no_suffix[1:]) if no_suffix else sorted(files, key=lambda f: f.name)[1:]
        for f in dupes:
            try:
                f.unlink()
                print(f"  [dedup] removed {f.name}")
                deleted += 1
            except Exception as e:
                print(f"  [dedup error] {f.name}: {e}")

    # --- Step 2: rename remaining suffixed files ---
    renamed = 0
    for f in sorted(dest_dir.rglob("*")):
        if not f.is_file() or not _is_suffixed(f.name):
            continue
        clean = f.parent / _base_name(f.name)
        if not clean.exists():
            try:
                f.rename(clean)
                print(f"  [rename] {f.name}  →  {clean.name}")
                renamed += 1
            except Exception as e:
                print(f"  [rename error] {f.name}: {e}")

    if deleted or renamed:
        print(f"  Cleanup: {deleted} duplicate(s) removed, {renamed} file(s) renamed.\n")
    else:
        print("  Cleanup: nothing to do.\n")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def browse_enrolments(session) -> list:
    """Fetch enrolled courses, display them, let user pick which to download."""
    print("\n  Fetching your enrolments...")
    try:
        courses = get_all_pages(
            session,
            f"{CANVAS_BASE}/api/v1/courses",
            params={"enrollment_state": "active", "state[]": "available"},
        )
    except Exception as e:
        print(f"  [error] Could not fetch enrolments: {e}")
        return []

    if not courses:
        print("  No active courses found.")
        return []

    # Filter out courses without a name
    courses = [c for c in courses if c.get("name")]
    courses.sort(key=lambda c: c.get("name", ""))

    print(f"\n  {'#':<4} {'ID':<10} Course")
    print(f"  {'-'*4} {'-'*10} {'-'*50}")
    for i, c in enumerate(courses, 1):
        print(f"  {i:<4} {c['id']:<10} {c['name']}")

    print("\n  Enter numbers to download (e.g. 1,3,5), or 'all' for everything.")
    raw = input("  Selection: ").strip().lower()

    if raw == "all":
        return [str(c["id"]) for c in courses]

    selected = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            idx = int(part) - 1
            if 0 <= idx < len(courses):
                selected.append(str(courses[idx]["id"]))
            else:
                print(f"  [!] {part} out of range, skipped")
    return selected


def prompt(label, default=None):
    suffix = f" [{default}]" if default else ""
    value = input(f"{label}{suffix}: ").strip()
    return value or default


def main():
    print("=" * 60)
    print("  Canvas Bulk File Downloader")
    print("=" * 60)

    cfg = load_config()

    # Token
    token = cfg.get("token") or prompt(
        "Canvas API token (Account > Settings > New Access Token)"
    )
    if not token:
        print("No token provided. Exiting.")
        sys.exit(1)

    # Session (needed early for course lookup)
    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {token}",
        "User-Agent": "canvas-bulk-downloader/1.0",
    })

    # Course IDs
    saved_courses = cfg.get("course_ids", [])
    if saved_courses:
        print(f"\nSaved course IDs: {', '.join(str(c) for c in saved_courses)}")
        choice = input("Use saved courses, browse enrolments, or enter manually? (saved/browse/manual) [saved]: ").strip().lower()
        if choice == "browse":
            course_ids = browse_enrolments(session)
        elif choice == "manual":
            course_ids = None
        else:
            course_ids = saved_courses
    else:
        print()
        choice = input("Browse your Canvas enrolments or enter course IDs manually? (browse/manual) [browse]: ").strip().lower()
        if choice != "manual":
            course_ids = browse_enrolments(session)
        else:
            course_ids = None

    if not course_ids:
        raw = prompt("Course ID(s) — separate multiple with commas")
        course_ids = [c.strip() for c in raw.split(",") if c.strip()]

    # Download directory
    default_dir = cfg.get("download_dir") or str(Path.home() / "Downloads" / "Canvas")
    download_root = Path(prompt("Download folder", default_dir)).expanduser().resolve()

    # Save config
    cfg.update({"token": token, "course_ids": course_ids, "download_dir": str(download_root)})
    if input("\nSave these settings for next time? (y/n) [y]: ").strip().lower() != "n":
        save_config(cfg)

    print()
    for course_id in course_ids:
        print(f"--- Course {course_id} ---")
        name = get_course_name(session, course_id)
        print(f"  Name: {name}")
        dest_dir = download_root / sanitise(name)
        dest_dir.mkdir(parents=True, exist_ok=True)
        print(f"  Saving to: {dest_dir}\n")

        all_files = collect_all_files(session, course_id)
        print(f"\n  Total unique files: {len(all_files)}\n")

        for file_id, (label, file_info) in all_files.items():
            download_file(session, label, file_info, dest_dir)

        print(f"\n  Cleaning up {name}...")
        cleanup_dir(dest_dir)
        print(f"  Done: {name}\n")

    print("All courses complete.")
    input("Press Enter to exit...")


if __name__ == "__main__":
    main()
