import argparse
import os
import re
import shutil
import unicodedata
from datetime import datetime
from dataclasses import dataclass, field

from mutagen.flac import FLAC

MUSIC_DIR = os.environ.get("MUSIC_DIR", "/Volumes/music-library")
TRASH_DIR = "_replaced_recordings"


@dataclass
class Track:
    path: str
    kind: str  # "recording" | "tidal" | "uncertain" | "other"
    isrc: str = ""
    artist: str = ""
    title: str = ""
    album: str = ""
    duration: float = 0.0


def classify(vendor, keys):
    libflac = "libFLAC" in vendor
    lavf = vendor.startswith("Lavf")
    mb = "musicbrainz_trackid" in keys
    tidal = "upc" in keys
    if libflac and mb and not tidal:
        return "recording"
    if lavf and tidal and not mb:
        return "tidal"
    if mb or tidal:
        return "uncertain"
    return "other"


def read_track(path):
    try:
        audio = FLAC(path)
        keys = {k.lower() for k in audio.keys()}
        first = lambda key: audio.get(key, [""])[0]
        return Track(
            path=path,
            kind=classify(audio.tags.vendor, keys),
            isrc=first("isrc"),
            artist=first("artist"),
            title=first("title"),
            album=first("album"),
            duration=audio.info.length,
        )
    except Exception:
        return Track(path=path, kind="other")


def scan_library(root):
    paths = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != TRASH_DIR]
        paths += [os.path.join(dirpath, f) for f in filenames if f.lower().endswith(".flac")]
    return [read_track(p) for p in sorted(paths)]


@dataclass
class Match:
    recording: Track
    tidal: Track | None  # None when removing without a Tidal check
    how: str  # "isrc" | "name" | "remove"


@dataclass
class Plan:
    exact: list = field(default_factory=list)
    by_name: list = field(default_factory=list)
    no_copy: list = field(default_factory=list)
    uncertain: list = field(default_factory=list)
    remove: list = field(default_factory=list)  # --all-recordings: every recording, no Tidal check


def normalize(text):
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"\(.*?\)|\[.*?\]", "", text)
    return "".join(c for c in text if c.isalnum())


def name_key(track):
    first_artist = re.split(r",|;|&| feat", track.artist, maxsplit=1)[0]
    artist, title = normalize(first_artist), normalize(track.title)
    return f"{artist}|{title}" if artist and title else ""


def build_plan(tracks, all_recordings=False):
    plan = Plan(uncertain=[t for t in tracks if t.kind == "uncertain"])
    if all_recordings:
        plan.remove = [Match(t, None, "remove") for t in tracks if t.kind == "recording"]
        return plan
    candidates = sorted((t for t in tracks if t.kind == "tidal"), key=lambda t: t.path)
    by_isrc = {}
    by_key = {}
    for t in candidates:
        if t.isrc:
            by_isrc.setdefault(t.isrc.upper(), t)
        if name_key(t):
            by_key.setdefault(name_key(t), []).append(t)
    for rec in (t for t in tracks if t.kind == "recording"):
        tidal = by_isrc.get(rec.isrc.upper()) if rec.isrc else None
        if tidal:
            plan.exact.append(Match(rec, tidal, "isrc"))
        elif name_key(rec) and name_key(rec) in by_key:
            closest = min(by_key[name_key(rec)], key=lambda t: abs(t.duration - rec.duration))
            plan.by_name.append(Match(rec, closest, "name"))
        else:
            plan.no_copy.append(rec)
    return plan


def _lines(text):
    # not str.splitlines: it also splits on \x0b, \u2028 etc. that can appear in titles
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def _entry(line):
    """Playlist entry text of a line, or "" for blank/comment lines."""
    entry = line.rstrip("\r\n").lstrip("﻿")
    return "" if not entry.strip() or entry.startswith("#") else entry


def _resolve(entry, playlist_dir):
    path = os.path.normpath(os.path.join(playlist_dir, entry))
    return unicodedata.normalize("NFC", path)


def rewrite_playlist(text, playlist_dir, moved):
    nfc_moved = {unicodedata.normalize("NFC", k): v for k, v in moved.items()}
    out, count = [], 0
    for line in _lines(text):
        entry = _entry(line)
        tidal = nfc_moved.get(_resolve(entry, playlist_dir)) if entry else None
        if tidal:
            bom = "﻿" if line.startswith("﻿") else ""
            ending = line[len(line.rstrip("\r\n")):]
            line = bom + os.path.relpath(tidal, playlist_dir) + ending
            count += 1
        out.append(line)
    return "".join(out), count


def dead_entries(text, playlist_dir):
    entries = (_entry(line) for line in _lines(text))
    return [e for e in entries if e and not os.path.exists(os.path.join(playlist_dir, e))]


def find_playlists(root):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != TRASH_DIR]
        found += [os.path.join(dirpath, f) for f in filenames if f.lower().endswith((".m3u", ".m3u8"))]
    return sorted(found)


AUDIO_EXTS = (".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aac")
PROMPT_HELP = {
    "isrc": "[y] yes  [n] no  [a] yes to all remaining folders (name matches are still asked "
            "one by one)  [q] stop, decline the rest: ",
    "name": "[y] yes  [n] no  [a] yes to all remaining name matches  [q] stop, decline the rest: ",
    "remove": "[y] yes  [n] no  [a] yes to all remaining folders  [q] stop, decline the rest: ",
}


def _plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def move_to_trash(path, root):
    """Move a file (and its sibling .lrc) into root/_replaced_recordings/, keeping its folders."""
    rel = os.path.relpath(path, root)
    dest = os.path.join(root, TRASH_DIR, rel)
    lrc = os.path.splitext(path)[0] + ".lrc"
    lrc_dest = os.path.splitext(dest)[0] + ".lrc"
    has_lrc = os.path.exists(lrc)
    for target in (dest, lrc_dest if has_lrc else None):
        if target and os.path.lexists(target):
            raise FileExistsError(f"already in trash: {os.path.relpath(target, root)}")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(path, dest)
    if has_lrc:
        shutil.move(lrc, lrc_dest)
    return dest


def _mmss(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def _rel(path, root):
    return os.path.relpath(path, root) if root else path


def _prompts(plan, root):
    """(text, matches) per question: one per recording folder, one per name match."""
    folders = {}
    for m in plan.exact + plan.remove:
        folders.setdefault((m.how, os.path.dirname(m.recording.path)), []).append(m)
    for (how, folder), matches in folders.items():
        if how == "remove":
            lines = [f"\nFolder {_rel(folder, root)} - {len(matches)} recording(s) to remove (no Tidal check):"]
            lines += [f"  {os.path.basename(m.recording.path)}" for m in matches]
        else:
            lines = [f"\nFolder {_rel(folder, root)} - {len(matches)} recording(s) with an exact Tidal copy:"]
            lines += [f"  {os.path.basename(m.recording.path)} -> {_rel(m.tidal.path, root)}" for m in matches]
        yield "\n".join(lines), matches
    for m in plan.by_name:
        rec, tidal = m.recording, m.tidal
        yield (f"\nSame name, no exact ID (check it is the same song):\n"
               f"  recording: {_rel(rec.path, root)} ({_mmss(rec.duration)})\n"
               f"  Tidal:     {_rel(tidal.path, root)} ({_mmss(tidal.duration)})"), [m]


def confirm(plan, ask=input, root=""):
    approved, declined = [], []
    answer, section = "", "isrc"
    for text, matches in _prompts(plan, root):
        if matches[0].how != section:  # "a" never carries over into the name matches
            section = matches[0].how
            answer = "" if answer == "a" else answer
        if answer == "q":
            declined += matches
            continue
        if answer != "a":
            print(text)
            answer = ""
            while answer not in ("y", "n", "a", "q"):
                answer = ask(PROMPT_HELP[section]).strip().lower()
        (approved if answer in ("y", "a") else declined).extend(matches)
    return approved, declined


def _audio_left(folder, gone):
    gone = {os.path.basename(p) for p in gone}
    names = os.listdir(folder) if os.path.isdir(folder) else []
    return [n for n in names if n.lower().endswith(AUDIO_EXTS) and n not in gone]


def _section(title, lines):
    return [f"## {title}", *(lines or ["(none)"]), ""]


def render_report(approved, declined, plan, playlist_changes, dead, root, applied, failed=()):
    rel = lambda p: _rel(p, root)
    by_folder = {}
    for m in approved:
        by_folder.setdefault(os.path.dirname(m.recording.path), []).append(m.recording.path)
    albums = [
        f"- {rel(folder)}: {'partially' if _audio_left(folder, gone) else 'fully'} erased"
        for folder, gone in sorted(by_folder.items())
    ]
    summary = [
        f"- {('Removed' if applied else 'Would remove') if plan.remove else ('Replaced' if applied else 'Would replace')}: {len(approved)}",
        f"- Kept, no Tidal copy: {len(plan.no_copy)}",
        f"- Kept, uncertain: {len(plan.uncertain)}",
        f"- Kept, declined: {len(declined)}",
    ]
    lines = [f"# Replace recordings report - {datetime.now():%Y-%m-%d %H:%M}", ""]
    lines += _section("Summary", summary)
    lines += _section("Erased songs", [
        f"- {rel(m.recording.path)} -> {rel(m.tidal.path)} ({m.how})" if m.tidal
        else f"- {rel(m.recording.path)} (removed, no Tidal check)" for m in approved])
    lines += _section("Albums affected", albums)
    lines += _section("Playlists updated", [
        f"- {rel(p)}: {n} line(s)" for p, n in sorted(playlist_changes.items())])
    lines += _section("Kept — no Tidal copy", [f"- {rel(t.path)}" for t in plan.no_copy])
    lines += _section("Kept — uncertain", [f"- {rel(t.path)}" for t in plan.uncertain])
    lines += _section("Kept — declined", [f"- {rel(m.recording.path)}" for m in declined])
    lines += _section("Kept — could not move", [
        f"- {rel(m.recording.path)}: {error}" for m, error in failed])
    lines += _section("Already broken playlist entries", [
        f"- {name}: {entry}" for name, entries in sorted(dead.items()) for entry in entries])
    return "\n".join(lines)


def _read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _print_header(root, plan, n_recordings):
    print(f"Library: {root}")
    print(f"  {_plural(n_recordings, 'recording')} found")
    if plan.remove:
        print(f"  {len(plan.remove)} to remove (--all-recordings: no Tidal check, playlists untouched)")
        print(f"  {len(plan.uncertain)} uncertain (kept)")
        return
    print(f"  {len(plan.exact)} exact matches (same ISRC)")
    print(f"  {len(plan.by_name)} name matches (same artist + title, you confirm each)")
    print(f"  {len(plan.no_copy)} with no Tidal copy (kept)")
    print(f"  {len(plan.uncertain)} uncertain (kept)")


def _dead_by_playlist(playlists, root):
    dead = {}
    for p in playlists:
        found = dead_entries(_read(p), os.path.dirname(p))
        if found:
            dead[os.path.relpath(p, root)] = found
    return dead


def _fix_playlists(playlists, moved, root):
    changes = {}
    for p in playlists:
        text = _read(p)
        new, count = rewrite_playlist(text, os.path.dirname(p), moved)
        if count:
            if not os.path.exists(p + ".bak"):
                _write(p + ".bak", text)
            _write(p, new)
            changes[p] = count
    return changes


def _move_all(approved, root):
    """Move approved recordings. Returns (done, failed, not_reached); Ctrl-C stops the loop."""
    done, failed = [], []
    print(f"\nReplacing {_plural(len(approved), 'recording')}...")
    for i, m in enumerate(approved):
        rel = os.path.relpath(m.recording.path, root)
        try:
            move_to_trash(m.recording.path, root)
        except KeyboardInterrupt:
            print(f"\n⚠ Stopped by user — finishing up with the {len(done)} files already moved")
            return done, failed, approved[i:]
        except OSError as e:
            print(f"  ✗ Could not move {rel}: {e}")
            failed.append((m, str(e)))
        else:
            print(f"  ✓ {rel}")
            done.append(m)
    return done, failed, []


def _preview_changes(playlists, matches):
    moved = {m.recording.path: m.tidal.path for m in matches if m.tidal}
    changes = {}
    for p in playlists:
        count = rewrite_playlist(_read(p), os.path.dirname(p), moved)[1]
        if count:
            changes[p] = count
    return changes


def _apply(root, plan, playlists, ask):
    try:
        approved, declined = confirm(plan, ask=ask, root=root)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled — nothing changed.")
        return 1
    dead = _dead_by_playlist(playlists, root)  # before moving, so our moves don't count
    done, failed, not_reached = _move_all(approved, root)
    declined += not_reached
    moved = {m.recording.path: m.tidal.path for m in done if m.tidal}
    changes = _fix_playlists(playlists, moved, root)
    report = render_report(done, declined, plan, changes, dead, root, applied=True, failed=failed)
    name = f"report-{datetime.now():%Y-%m-%d-%H%M%S}.md"
    path = os.path.join(root, TRASH_DIR, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write(path, report)
    skipped = f", {len(failed)} could not be moved" if failed else ""
    print(f"\n✓ {'Removed' if plan.remove else 'Replaced'} {len(done)}, kept {len(declined)} you declined{skipped}, "
          f"updated {len(changes)} playlist(s).")
    print(f"→ Report: {path}")
    print(f"→ To undo: move files back from {os.path.join(root, TRASH_DIR)} "
          f"and restore the playlists from their .bak files.")
    if not plan.remove:
        print("→ Moved recordings took their .lrc with them: run "
              "`uv run python lyrics_on_nas.py` to fetch lyrics for the Tidal copies.")
    return 0


def main(argv=None, ask=input):
    parser = argparse.ArgumentParser(description="Replace Audacity recordings with Tidal copies.")
    parser.add_argument("--apply", action="store_true", help="really move files and fix playlists")
    parser.add_argument("--all-recordings", action="store_true",
                        help="skip the Tidal check: list every recording (--apply removes them)")
    parser.add_argument("--music-dir", default=MUSIC_DIR)
    args = parser.parse_args(argv)
    root = os.path.abspath(args.music_dir)
    if not os.path.isdir(root):
        print(f"✗ Music folder not found: {root}")
        return 1
    tracks = scan_library(root)
    plan = build_plan(tracks, all_recordings=args.all_recordings)
    _print_header(root, plan, sum(t.kind == "recording" for t in tracks))
    playlists = find_playlists(root)
    if args.apply:
        return _apply(root, plan, playlists, ask)
    matches = plan.exact + plan.by_name + plan.remove
    print()
    print(render_report(matches, [], plan, _preview_changes(playlists, matches), _dead_by_playlist(playlists, root), root, applied=False))
    verb = "remove" if plan.remove else "replace"
    print(f"Nothing changed. Run again with --apply to {verb} {_plural(len(matches), 'recording')}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
