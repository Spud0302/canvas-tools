"""
Canvas Downloads Organiser
---------------------------
Moves files from ~/Downloads/Canvas/<Subject (NNNN)>/Week X/ into
  Jack/Dip Info Tech (Adv Networking)/<Subject>/_Source/Week X/,
preserving the week/assessment subfolder structure.
If a file with the same name already exists anywhere under the subject folder,
the original is kept and the download is skipped.

Usage:
    python3 canvas_organise_downloads.py
"""

import sys
import re
import shutil
from pathlib import Path

CANVAS_ROOT    = Path.home() / "Downloads" / "Canvas"
VAULT_SUBJECTS = Path("/home/spud/Documents/Jack/Dip Info Tech (Adv Networking)")
SOURCE_SUBDIR  = "_Source"   # per-subject folder that holds raw course materials

# Maps Canvas course folder name (without year suffix) to the vault subject folder name.
SUBJECT_MAP = {
    "Apply intermediate object-oriented language skills": "Apply intermediate object-oriented language skills",
    "Design, build and test network servers":            "Design, build and test network servers",
    "Enterprise Virtualisation":                         "Enterprise Virtualisation",
    "ICT Projects":                                      "ICT Projects",
    "Manage network security":                           "Manage network security",
    "Network infrastructure":                            "Network infrastructure",
    "Plan, implement and test enterprise communication solutions": "Plan, implement and test enterprise communication solutions",
}


def strip_year(folder_name: str) -> str:
    """Remove a trailing ' (NNNN)' from a Canvas course folder name."""
    return re.sub(r"\s*\(\d{4}\)$", "", folder_name).strip()


def build_existing_index(subject_dir: Path) -> dict:
    """lowercase filename -> Path for every file under subject_dir (recursively)."""
    index = {}
    if subject_dir.exists():
        for f in subject_dir.rglob("*"):
            if f.is_file():
                index[f.name.lower()] = f
    return index


def main():
    print("=" * 60)
    print("  Canvas Downloads Organiser")
    print("=" * 60)

    if not CANVAS_ROOT.exists():
        print(f"Canvas downloads folder not found: {CANVAS_ROOT}")
        sys.exit(1)
    if not VAULT_SUBJECTS.exists():
        print(f"Vault subjects folder not found: {VAULT_SUBJECTS}")
        sys.exit(1)

    moves   = []   # (src, dst)
    skipped = []   # (src, existing) — duplicate
    ignored = []   # course folders with no matching subject

    for canvas_course_dir in sorted(CANVAS_ROOT.iterdir()):
        if not canvas_course_dir.is_dir():
            continue

        subject_key = strip_year(canvas_course_dir.name)
        subject = SUBJECT_MAP.get(subject_key)
        if not subject:
            ignored.append(canvas_course_dir.name)
            continue

        dest_subject_dir = VAULT_SUBJECTS / subject / SOURCE_SUBDIR
        # Dedup against the whole subject folder (not just _Source), so files
        # already pulled into notes etc. aren't re-added.
        existing = build_existing_index(VAULT_SUBJECTS / subject)

        for src in sorted(canvas_course_dir.rglob("*")):
            if not src.is_file():
                continue
            rel = src.relative_to(canvas_course_dir)   # keep week/assessment subfolders
            dst = dest_subject_dir / rel
            if src.name.lower() in existing:
                skipped.append((src, existing[src.name.lower()]))
            else:
                moves.append((src, dst))

    print(f"\n  Files to move:  {len(moves)}")
    print(f"  Duplicates:     {len(skipped)} (originals kept)")
    print(f"  Unknown:        {len(ignored)}\n")

    if moves:
        print("  MOVES:")
        for src, dst in moves:
            print(f"    {src.relative_to(CANVAS_ROOT)}")
            print(f"    -> {dst.relative_to(VAULT_SUBJECTS)}\n")

    if skipped:
        print("  DUPLICATES (will keep original):")
        for src, existing in skipped:
            print(f"    SKIP    {src.relative_to(CANVAS_ROOT)}")
            print(f"    EXISTS  {existing.relative_to(VAULT_SUBJECTS)}\n")

    if ignored:
        print("  UNKNOWN course folders (skipped):")
        for name in ignored:
            print(f"    {name}")
        print()

    moved = errors = 0
    if moves:
        answer = input(f"Move {len(moves)} file(s)? (yes/no) [no]: ").strip().lower()
        if answer == "yes":
            for src, dst in moves:
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dst))
                    print(f"  [moved] {dst.relative_to(VAULT_SUBJECTS)}")
                    moved += 1
                except Exception as e:
                    print(f"  [error] {src.name}: {e}")
                    errors += 1
        else:
            print("  Moves skipped.")
    else:
        print("  Nothing to move.")

    print(f"\n  {moved} moved, {errors} errors, {len(skipped)} duplicates skipped.")

    # Clean up leftover duplicate files and now-empty download folders.
    remaining = [src for src, _ in skipped if src.exists()]
    if remaining:
        print(f"\n  {len(remaining)} duplicate file(s) left in Canvas downloads.")
        answer = input("  Delete duplicate files and remove download folders? (yes/no) [no]: ").strip().lower()
        if answer == "yes":
            deleted = 0
            for src in remaining:
                try:
                    src.unlink()
                    print(f"  [deleted] {src.relative_to(CANVAS_ROOT)}")
                    deleted += 1
                except Exception as e:
                    print(f"  [error] {src.name}: {e}")

            removed_dirs = 0
            for d in sorted(CANVAS_ROOT.rglob("*"), reverse=True):
                if d.is_dir():
                    try:
                        d.rmdir()
                        print(f"  [removed dir] {d.relative_to(CANVAS_ROOT)}")
                        removed_dirs += 1
                    except OSError:
                        pass
            try:
                CANVAS_ROOT.rmdir()
                print("  [removed dir] Canvas/")
            except OSError:
                pass
            print(f"\n  {deleted} file(s) deleted, {removed_dirs} folder(s) removed.")

    input("\nPress Enter to exit...")


if __name__ == "__main__":
    main()
