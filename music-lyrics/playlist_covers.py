import argparse
import os
import shutil
import unicodedata
from dataclasses import dataclass, field

from replace_recordings import MUSIC_DIR, printable, walk_library


@dataclass
class Plan:
    to_copy: list = field(default_factory=list)  # (cover, target, playlist)
    has_image: list = field(default_factory=list)  # playlists whose image already exists
    no_cover: list = field(default_factory=list)  # playlists with no cover.jpg beside them


def _key(path):
    """For comparing only: one name can be listed with another accent encoding or letter case."""
    return unicodedata.normalize("NFC", path).casefold()


def plan_covers(library):
    """Sort every playlist into copy / already has an image / no cover.jpg."""
    names = {_key(p) for p in library.paths}
    covers = {}  # folder -> cover.jpg as listed; the exact name wins over other letter cases
    for path in library.paths:
        folder, name = os.path.split(path)
        if name.lower() == "cover.jpg" and (folder not in covers or name == "cover.jpg"):
            covers[folder] = path
    plan, seen = Plan(), set()
    for playlist in library.playlists:
        folder, name = os.path.split(playlist)
        target = os.path.splitext(playlist)[0] + ".jpg"
        if name.startswith("._") or _key(target) in seen:  # AppleDouble file / same target as X.m3u
            continue
        seen.add(_key(target))
        if _key(target) in names:
            plan.has_image.append(playlist)
        elif folder in covers:
            plan.to_copy.append((covers[folder], target, playlist))
        else:
            plan.no_cover.append(playlist)
    return plan


def copy_covers(items, on_copied=lambda target: None):
    """Copy each cover without overwriting.

    Returns (copied items, items whose image already existed, failed (item, message) pairs).
    """
    copied, existed, failed = [], [], []
    for item in items:
        source, target, _ = item
        created = False
        try:
            with open(source, "rb") as src, open(target, "xb") as dst:
                created = True
                shutil.copyfileobj(src, dst)
        except FileExistsError:  # appeared after the listing: keep it
            existed.append(item)
        except BaseException as e:  # incl. Ctrl-C: leave no partial image
            warning = _remove_partial(target) if created else ""
            if not isinstance(e, Exception):
                if warning:
                    print(warning)
                raise
            failed.append((item, f"{e}; {warning}" if warning else str(e)))
        else:
            copied.append(item)
            on_copied(target)  # outside the try: an interrupt here must not delete a finished copy
    return copied, existed, failed


def _remove_partial(target):
    """Remove a half-written target. Returns a warning if it could not be removed."""
    try:
        os.remove(target)
    except FileNotFoundError:
        pass
    except OSError:
        return f"partial image left at {printable(target)}, delete it by hand"
    return ""


def _section(title, lines):
    print(f"\n{title}")
    for line in lines:
        print(f"  {printable(line)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Copy each playlist folder's cover.jpg to <playlist>.jpg.")
    parser.add_argument("--apply", action="store_true", help="really copy the images")
    parser.add_argument("--music-dir", default=MUSIC_DIR)
    args = parser.parse_args(argv)
    root = os.path.abspath(args.music_dir)
    if not os.path.isdir(root):
        print(f"✗ Music folder not found: {root}")
        return 1
    plan = plan_covers(walk_library(root))
    print(f"Library: {root}")
    failed = []
    if args.apply:
        print("\nCopying")
        copied, existed, failed = copy_covers(
            plan.to_copy, lambda t: print(f"  {printable(os.path.relpath(t, root))}", flush=True))
        print(f"\n{len(copied)} copied")
        plan.has_image += [playlist for _, _, playlist in existed]  # report late arrivals as already having one
        if failed:
            _section(f"{len(failed)} failed", [f"{os.path.relpath(t, root)}: {msg}" for (_, t, _), msg in failed])
    else:
        _section(f"{len(plan.to_copy)} to copy", [os.path.relpath(t, root) for _, t, _ in plan.to_copy])
    _section(f"{len(plan.has_image)} already has an image (kept)", [os.path.relpath(p, root) for p in plan.has_image])
    _section(f"{len(plan.no_cover)} no cover.jpg in folder", [os.path.relpath(p, root) for p in plan.no_cover])
    if not args.apply:
        if plan.to_copy:
            print(f"\nNothing changed. Run again with --apply to copy {len(plan.to_copy)} image(s).")
        else:
            print("\nNothing to copy.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
