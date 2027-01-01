import argparse
import os
import re
import shutil
import signal
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from dataclasses import dataclass, field

from mutagen.flac import FLAC

MUSIC_DIR = os.environ.get("MUSIC_DIR", "/Volumes/music-library")
TRASH_DIR = "_replaced_recordings"
WORKERS = 16  # over SMB most time is waiting on round trips, so overlap them


_UNSAFE = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")  # bidi marks, embeddings, overrides, isolates


def printable(text):
    """text for the terminal: control, surrogate, line-separator and bidi characters become ?.
    Not str.isprintable(): it also rejects ZWJ emoji and U+3000. Clean each name or line on
    its own, before it is joined into longer text."""
    return "".join(
        "?" if unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") else c
        for c in _UNSAFE.sub("?", str(text)))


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


def _vorbis_comments(data):
    """(vendor, {lowercase key: [values]}) from a VORBIS_COMMENT block. A length or count
    that runs past the block is corrupt: ValueError, rather than looping on it."""
    def take(pos, size):
        if pos + size > len(data):
            raise ValueError("corrupt VORBIS_COMMENT block")
        return data[pos:pos + size]

    size = int.from_bytes(take(0, 4), "little")
    vendor, pos = take(4, size).decode("utf-8", "replace"), 4 + size
    count, pos, tags = int.from_bytes(take(pos, 4), "little"), pos + 4, {}
    for _ in range(count):
        size = int.from_bytes(take(pos, 4), "little")
        key, _, value = take(pos + 4, size).decode("utf-8", "replace").partition("=")
        tags.setdefault(key.lower(), []).append(value)
        pos += 4 + size
    return vendor, tags


def read_flac_tags(path):
    """(vendor, tags, seconds) from the STREAMINFO and VORBIS_COMMENT blocks only, seeking
    past the rest: embedded cover art is often over 1 MB, and over SMB reading it was most of
    the scan. None if the file doesn't start with "fLaC" (e.g. an ID3 header first)."""
    vendor, tags, seconds = "", {}, 0.0
    with open(path, "rb") as f:
        if f.read(4) != b"fLaC":
            return None
        while True:
            header = f.read(4)
            if len(header) < 4:
                raise ValueError("truncated FLAC metadata")
            last, kind, size = header[0] & 0x80, header[0] & 0x7F, int.from_bytes(header[1:], "big")
            if kind == 0:  # STREAMINFO: 20-bit sample rate and 36-bit sample count at byte 10
                packed = int.from_bytes(f.read(size)[10:18], "big")
                rate, samples = packed >> 44, packed & ((1 << 36) - 1)
                seconds = samples / rate if rate else 0.0
            elif kind == 4:
                block = f.read(size)
                if len(block) < size:
                    raise ValueError("truncated FLAC metadata")
                vendor, tags = _vorbis_comments(block)
            else:
                f.seek(size, 1)
            if last:
                return vendor, tags, seconds


def _mutagen_tags(path):
    """Slow path (reads every metadata block) for FLACs read_flac_tags can't handle."""
    audio = FLAC(path)
    vendor = audio.tags.vendor  # no tags at all: AttributeError, so the track is "other"
    return vendor, {k.lower(): audio[k] for k in audio.keys()}, audio.info.length


def read_track(path):
    try:
        vendor, tags, seconds = read_flac_tags(path) or _mutagen_tags(path)
        first = lambda key: tags.get(key, [""])[0]
        return Track(
            path=path,
            kind=classify(vendor, set(tags)),
            isrc=first("isrc"),
            artist=first("artist"),
            title=first("title"),
            album=first("album"),
            duration=seconds,
        )
    except Exception:
        return Track(path=path, kind="other")


@dataclass
class Library:
    flacs: list
    playlists: list
    files: set  # every file path seen (NFC), so existence checks need no network call
    paths: list = field(default_factory=list)  # every file path as listed (open these, not NFC)


def _scandir(path):
    try:
        with os.scandir(path) as it:
            return list(it)
    except OSError:
        return []


def walk_library(root):
    """One walk of the library, skipping the trash; folders are listed WORKERS at a time."""
    flacs, playlists, files, paths, pending = [], [], set(), [], [root]
    with ThreadPoolExecutor(WORKERS) as pool:
        while pending:
            listings, pending = list(pool.map(_scandir, pending)), []
            for entry in (e for listing in listings for e in listing):
                try:  # may stat on some network mounts; os.walk took a vanished entry as a file too
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    is_dir = False
                if is_dir:
                    if entry.name != TRASH_DIR:
                        pending.append(entry.path)
                    continue
                try:
                    link = entry.is_symlink()
                except OSError:
                    link = True
                if not link:  # a link may dangle: leave it to the disk check
                    files.add(unicodedata.normalize("NFC", entry.path))
                paths.append(entry.path)
                name = entry.name.lower()
                if name.endswith(".flac"):
                    flacs.append(entry.path)
                elif name.endswith((".m3u", ".m3u8")):
                    playlists.append(entry.path)
    return Library(sorted(flacs), sorted(playlists), files, sorted(paths))


def read_tracks(paths):
    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(read_track, paths))


def scan_library(root):
    return read_tracks(walk_library(root).flacs)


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
    remove: list = field(default_factory=list)  # --all-recordings: recordings with no ISRC match
    all_recordings: bool = False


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
    plan = Plan(uncertain=[t for t in tracks if t.kind == "uncertain"], all_recordings=all_recordings)
    candidates = sorted((t for t in tracks if t.kind == "tidal"), key=lambda t: t.path)
    by_isrc = {}
    by_key = {}
    for t in candidates:
        if t.isrc:
            by_isrc.setdefault(t.isrc.upper(), t)
        if name_key(t):
            by_key.setdefault(name_key(t), []).append(t)
    for rec in (t for t in tracks if t.kind == "recording"):
        isrc = rec.isrc.upper()
        tidal = by_isrc.get(isrc) if isrc else None
        # both sides tagged with different ISRCs = a different recording (live, remix, remaster)
        same_name = [t for t in by_key.get(name_key(rec), [])
                     if not (isrc and t.isrc and t.isrc.upper() != isrc)]
        if tidal:
            plan.exact.append(Match(rec, tidal, "isrc"))
        elif all_recordings:  # no name matching: anything without an exact match goes
            plan.remove.append(Match(rec, None, "remove"))
        elif same_name:
            closest = min(same_name, key=lambda t: abs(t.duration - rec.duration))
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


def dead_entries(text, playlist_dir, known=frozenset()):
    """Entries whose file is missing. Paths in `known` (from the walk) need no disk check."""
    entries = (_entry(line) for line in _lines(text))
    return [e for e in entries if e and _resolve(e, playlist_dir) not in known
            and not os.path.exists(os.path.join(playlist_dir, e))]


def _entries(playlist):
    return [e for e in (_entry(line) for line in _lines(_read(playlist)[0])) if e]


def broken_by_removal(playlists, removed):
    """({playlist: count} with some entries pointing at removed recordings,
    {playlist: count} with nothing else). Unreadable playlists are skipped."""
    gone = {unicodedata.normalize("NFC", p) for p in removed}
    refs, emptied = {}, {}
    for p in playlists:
        try:
            entries = _entries(p)
        except OSError:
            continue
        count = sum(1 for e in entries if _resolve(e, os.path.dirname(p)) in gone)
        if count:
            (emptied if count == len(entries) else refs)[p] = count
    return refs, emptied


def find_playlists(root):
    return walk_library(root).playlists


AUDIO_EXTS = (".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".aac")
PROMPT_HELP = {
    "isrc": "[y] yes  [n] no  [a] yes to all remaining folders (name matches are still asked "
            "one by one)  [q] stop, decline the rest: ",
    "name": "[y] yes  [n] no  [a] yes to all remaining name matches  [q] stop, decline the rest: ",
    "remove": "[y] yes  [n] no  [a] yes to all remaining folders  [q] stop, decline the rest: ",
    "isrc+remove": "[y] yes  [n] no  [a] yes to all remaining folders (folders to remove are "
                   "still asked)  [q] stop, decline the rest: ",
}


def _plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def move_to_trash(path, root, with_lrc=True):
    """Move a file (and its sibling .lrc) into root/_replaced_recordings/, keeping its folders."""
    rel = os.path.relpath(path, root)
    dest = os.path.join(root, TRASH_DIR, rel)
    lrc = os.path.splitext(path)[0] + ".lrc"
    lrc_dest = os.path.splitext(dest)[0] + ".lrc"
    has_lrc = with_lrc and os.path.exists(lrc)
    for target in (dest, lrc_dest if has_lrc else None):
        if target and os.path.lexists(target):
            raise FileExistsError(f"already in trash: {os.path.relpath(target, root)}")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(path, dest)
    if has_lrc:
        try:
            shutil.move(lrc, lrc_dest)
        except BaseException:
            shutil.move(dest, path)  # all or nothing: never report a half-moved song as kept
            raise
    return dest


def prepare_trash(root):
    """Create the trash folder with a blank .ndignore, so Navidrome skips it and everything
    under it (a blank file means "ignore this folder"; a pattern file is left as it is)."""
    trash = os.path.join(root, TRASH_DIR)
    ndignore = os.path.join(trash, ".ndignore")
    rel = os.path.relpath(ndignore, root)
    try:
        os.makedirs(trash, exist_ok=True)
        if not os.path.lexists(ndignore):
            open(ndignore, "wb").close()
        elif os.path.getsize(ndignore):
            print(f"⚠ Kept your {rel}: it isn't blank, so unless its patterns cover them, "
                  f"Navidrome may index the moved recordings.")
    except OSError as e:  # e.g. a NAS share that refuses dotfiles: not worth stopping for
        print(f"⚠ Could not create {rel} ({e}): Navidrome may index the moved recordings.")
    return trash


def _in_trash(path, root):
    dest = os.path.join(root, TRASH_DIR, os.path.relpath(path, root))
    return not os.path.lexists(path) and os.path.lexists(dest)


def _mmss(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def _rel(path, root):
    """A path as shown to the user; never use it to open or compare files."""
    return printable(os.path.relpath(path, root) if root else path)


def _prompts(plan, root):
    """(text, matches) per question: one per recording folder, one per name match."""
    folders = {}
    for m in plan.exact + plan.remove:
        folders.setdefault((m.how, os.path.dirname(m.recording.path)), []).append(m)
    for (how, folder), matches in folders.items():
        if how == "remove":
            lines = [f"\nFolder {_rel(folder, root)} - {len(matches)} recording(s) with no exact Tidal match, to remove:"]
            lines += [f"  {printable(os.path.basename(m.recording.path))}" for m in matches]
        else:
            lines = [f"\nFolder {_rel(folder, root)} - {len(matches)} recording(s) with an exact Tidal copy:"]
            lines += [f"  {printable(os.path.basename(m.recording.path))} -> {_rel(m.tidal.path, root)}" for m in matches]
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
        if matches[0].how != section:  # "a" never carries over into the next group
            section = matches[0].how
            answer = "" if answer == "a" else answer
        if answer == "q":
            declined += matches
            continue
        if answer != "a":
            print(text)
            answer = ""
            while answer not in ("y", "n", "a", "q"):
                help_key = "isrc+remove" if section == "isrc" and plan.remove else section
                answer = ask(PROMPT_HELP[help_key]).strip().lower()
        (approved if answer in ("y", "a") else declined).extend(matches)
    return approved, declined


def _audio_left(folder, gone):
    gone = {os.path.basename(p) for p in gone}
    names = os.listdir(folder) if os.path.isdir(folder) else []
    return [n for n in names if n.lower().endswith(AUDIO_EXTS) and n not in gone]


def _section(title, lines):
    return [f"## {title}", *(lines or ["(none)"]), ""]


def render_report(approved, declined, plan, playlist_changes, dead, root, applied, failed=(),
                  not_reached=(), playlist_errors=(), removed_refs=None, deleted_playlists=()):
    rel = lambda p: _rel(p, root)
    by_folder = {}
    for m in approved:
        by_folder.setdefault(os.path.dirname(m.recording.path), []).append(m.recording.path)
    albums = [
        f"- {rel(folder)}: {'partially' if _audio_left(folder, gone) else 'fully'} erased"
        for folder, gone in sorted(by_folder.items())
    ]
    replaced, removed = ("Replaced", "Removed") if applied else ("Would replace", "Would remove")
    n_replaced = sum(1 for m in approved if m.tidal)
    summary = [f"- {replaced}: {n_replaced}"]
    if plan.all_recordings:
        summary.append(f"- {removed}: {len(approved) - n_replaced}")
    else:
        summary.append(f"- Kept, no Tidal copy: {len(plan.no_copy)}")
    summary += [
        f"- Kept, uncertain: {len(plan.uncertain)}",
        f"- Kept, declined: {len(declined)}",
        f"- Kept, not reached (stopped): {len(not_reached)}",
    ]
    title = "Replace and remove recordings" if plan.all_recordings else "Replace recordings"
    lines = [f"# {title} report - {datetime.now():%Y-%m-%d %H:%M}", ""]
    lines += _section("Summary", summary)
    lines += _section("Erased songs", [
        f"- {rel(m.recording.path)} -> {rel(m.tidal.path)} ({m.how})" if m.tidal
        else f"- {rel(m.recording.path)} (removed, no exact Tidal match)" for m in approved])
    lines += _section("Albums affected", albums)
    lines += _section("Playlists updated", [
        f"- {rel(p)}: {n} line(s)" for p, n in sorted(playlist_changes.items())])
    lines += _section("Playlists not updated", [f"- {rel(p)}: {printable(error)}" for p, error in playlist_errors])
    if plan.all_recordings:
        lines += _section("Playlists with removed songs", [
            f"- {rel(p)}: {n} line(s)" for p, n in sorted((removed_refs or {}).items())])
        deleted_title = "Playlists deleted" if applied else "Playlists to delete"
        lines += _section(f"{deleted_title} (only removed songs)", [
            f"- {rel(p)}" for p in sorted(deleted_playlists)])
    if not plan.all_recordings:  # under --all-recordings these are removed, not kept
        lines += _section("Kept — no Tidal copy", [f"- {rel(t.path)}" for t in plan.no_copy])
    lines += _section("Kept — uncertain", [f"- {rel(t.path)}" for t in plan.uncertain])
    lines += _section("Kept — declined", [f"- {rel(m.recording.path)}" for m in declined])
    lines += _section("Kept — not reached (stopped)", [f"- {rel(m.recording.path)}" for m in not_reached])
    lines += _section("Kept — could not move", [
        f"- {rel(m.recording.path)}: {printable(error)}" for m, error in failed])
    lines += _section("Already broken playlist entries", [
        f"- {printable(name)}: {printable(entry)}" for name, entries in sorted(dead.items()) for entry in entries])
    return "\n".join(lines)


def decode_playlist(raw):
    """(text, encoding): UTF-8, else legacy cp1252 (old .m3u), else latin-1, which never fails."""
    for encoding in ("utf-8", "cp1252"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1"), "latin-1"


def _read(path):
    with open(path, "rb") as f:
        return decode_playlist(f.read())


def _write(path, text, encoding="utf-8"):
    data = text.encode(encoding)  # before opening: an unencodable path must not truncate the file
    with open(path, "wb") as f:
        f.write(data)


def _print_header(root, plan, n_recordings):
    print(f"Library: {root}")
    print(f"  {_plural(n_recordings, 'recording')} found")
    print(f"  {len(plan.exact)} exact matches (same ISRC)")
    if plan.all_recordings:
        print(f"  {len(plan.remove)} with no exact Tidal match (removed)")
    else:
        print(f"  {len(plan.by_name)} name matches (same artist + title, you confirm each)")
        print(f"  {len(plan.no_copy)} with no Tidal copy (kept)")
    print(f"  {len(plan.uncertain)} uncertain (kept)")


def _dead_by_playlist(playlists, root, known=frozenset()):
    dead = {}
    for p in playlists:
        found = dead_entries(_read(p)[0], os.path.dirname(p), known)
        if found:
            dead[os.path.relpath(p, root)] = found
    return dead


def _fix_playlists(playlists, moved, root, stop=lambda: False):
    """Returns (changes, errors); a bad playlist or Ctrl-C never stops the report being written."""
    changes, errors = {}, []
    for i, p in enumerate(playlists):
        if stop():
            print("\n⚠ Stopped by user — leaving the remaining playlists unchanged")
            errors += [(q, "stopped by user") for q in playlists[i:]]
            break
        try:
            text, encoding = _read(p)
            new, count = rewrite_playlist(text, os.path.dirname(p), moved)
            if count:
                _write(p + ".bak", text, encoding)  # always this run's "before", so the undo advice holds
                _write(p, new, encoding)
                changes[p] = count
        except KeyboardInterrupt:
            print("\n⚠ Stopped by user — leaving the remaining playlists unchanged")
            errors += [(q, "stopped by user") for q in playlists[i:]]
            break
        except (OSError, UnicodeError) as e:
            print(f"  ✗ Could not update {_rel(p, root)}: {printable(e)}")
            errors.append((p, str(e)))
    return changes, errors


def _move_all(approved, root, stop=lambda: False):
    """Move approved recordings. Returns (done, failed, not_reached); stop() is checked
    between files, and a raw Ctrl-C (no handler installed) also stops the loop."""
    done, failed = [], []
    print(f"\nReplacing {_plural(len(approved), 'recording')}...")
    try:
        for i, m in enumerate(approved):
            if stop():
                print(f"\n⚠ Stopped by user — finishing up with the {len(done)} files already moved")
                return done, failed, approved[i:]
            rel = _rel(m.recording.path, root)
            try:
                move_to_trash(m.recording.path, root)
            except OSError as e:
                failed.append((m, str(e)))
                print(f"  ✗ Could not move {rel}: {printable(e)}")
            else:
                done.append(m)
                print(f"  ✓ {rel}")
    except KeyboardInterrupt:
        # Ctrl-C can land anywhere in the loop: trust the disk, not the lists, for what moved
        reached = {id(m) for m in done} | {id(m) for m, _ in failed}
        rest = [m for m in approved if id(m) not in reached]
        done += [m for m in rest if _in_trash(m.recording.path, root)]
        not_reached = [m for m in rest if not _in_trash(m.recording.path, root)]
        print(f"\n⚠ Stopped by user — finishing up with the {len(done)} files already moved")
        return done, failed, not_reached
    return done, failed, []


class _CtrlC:
    """SIGINT handler for --apply after the prompts: Ctrl-C never cuts a step in half (a song
    and its .lrc, a playlist write, the report). It is noted, and the loop stops before its
    next step. Ctrl-\\ still quits at once."""

    def __init__(self):
        self.requested, self.message = False, ""

    def phase(self, message):
        self.requested, self.message = False, message

    def __call__(self, signum, frame):
        if not self.requested:
            print(f"\n⚠ Ctrl-C: {self.message}")
        self.requested = True


@contextmanager
def _handle_ctrl_c():
    handler = _CtrlC()
    try:
        old = signal.signal(signal.SIGINT, handler)
    except ValueError:  # not the main thread: Ctrl-C isn't delivered here anyway
        old = None
    try:
        yield handler
    finally:
        if old is not None:
            signal.signal(signal.SIGINT, old)


def _preview_changes(playlists, matches):
    moved = {m.recording.path: m.tidal.path for m in matches if m.tidal}
    changes = {}
    for p in playlists:
        count = rewrite_playlist(_read(p)[0], os.path.dirname(p), moved)[1]
        if count:
            changes[p] = count
    return changes


def _delete_playlists(emptied, root, removed_refs):
    """Move playlists that only held removed songs (and their .bak) to the trash;
    one that can't be moved is listed as broken instead."""
    deleted = []
    for p, count in emptied.items():
        try:
            move_to_trash(p, root, with_lrc=False)
        except OSError as e:
            print(f"  ✗ Could not delete playlist {_rel(p, root)}: {printable(e)}")
            removed_refs[p] = count
            continue
        deleted.append(p)
        if os.path.exists(p + ".bak"):
            try:
                move_to_trash(p + ".bak", root, with_lrc=False)
            except OSError as e:
                print(f"  ✗ Could not move {_rel(p, root)}.bak: {printable(e)}")
    return deleted


def _apply(root, plan, playlists, ask, known=frozenset()):
    try:
        approved, declined = confirm(plan, ask=ask, root=root)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled — nothing changed.")
        return 1
    dead = _dead_by_playlist(playlists, root, known)  # before moving, so our moves don't count
    with _handle_ctrl_c() as ctrl_c:
        ctrl_c.phase("stopping after the current file, then fixing playlists and writing the report")
        prepare_trash(root)  # before the first move, so Navidrome never indexes the trash
        done, failed, not_reached = _move_all(approved, root, stop=lambda: ctrl_c.requested)
        moved = {m.recording.path: m.tidal.path for m in done if m.tidal}
        ctrl_c.phase("stopping after the current playlist, then writing the report")
        changes, playlist_errors = _fix_playlists(playlists, moved, root,
                                                  stop=lambda: ctrl_c.requested)
        ctrl_c.phase("writing the report first, one moment")
        removed_refs, emptied = broken_by_removal(
            playlists, [m.recording.path for m in done if not m.tidal])
        deleted = _delete_playlists(emptied, root, removed_refs)
        report = render_report(done, declined, plan, changes, dead, root, applied=True,
                               failed=failed, not_reached=not_reached,
                               playlist_errors=playlist_errors, removed_refs=removed_refs,
                               deleted_playlists=deleted)
        name = f"report-{datetime.now():%Y-%m-%d-%H%M%S}.md"
        path = os.path.join(root, TRASH_DIR, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _write(path, report)
    skipped = f", {len(failed)} could not be moved" if failed else ""
    skipped += f", {len(not_reached)} not reached" if not_reached else ""
    n_replaced = len(moved)
    counts = f"Replaced {n_replaced}"
    if plan.all_recordings:
        counts += f", removed {len(done) - n_replaced}"
    unfixed = f", {len(playlist_errors)} not updated" if playlist_errors else ""
    playlists_done = f"updated {len(changes)} playlist(s){unfixed}"
    if plan.all_recordings:
        playlists_done += f", deleted {len(deleted)} playlist(s)"
    print(f"\n✓ {counts}, kept {len(declined)} you declined{skipped}, {playlists_done}.")
    if removed_refs:
        print(f"⚠ {len(removed_refs)} playlist(s) now point at removed songs (listed in the report).")
    print(f"→ Report: {path}")
    bak = " and restore the playlists from their .bak files" if changes else ""
    print(f"→ To undo: move files back from {os.path.join(root, TRASH_DIR)} (leave .ndignore "
          f"and the report there: a blank .ndignore in the library hides it all from Navidrome){bak}.")
    if n_replaced:
        print("→ Moved recordings took their .lrc with them: run "
              "`uv run python lyrics_on_nas.py` to fetch lyrics for the Tidal copies.")
    return 0


def main(argv=None, ask=input):
    parser = argparse.ArgumentParser(description="Replace Audacity recordings with Tidal copies.")
    parser.add_argument("--apply", action="store_true", help="really move files and fix playlists")
    parser.add_argument("--all-recordings", action="store_true",
                        help="remove every recording; only exact ISRC matches are replaced (no name matching)")
    parser.add_argument("--music-dir", default=MUSIC_DIR)
    args = parser.parse_args(argv)
    root = os.path.abspath(args.music_dir)
    if not os.path.isdir(root):
        print(f"✗ Music folder not found: {root}")
        return 1
    library = walk_library(root)
    tracks = read_tracks(library.flacs)
    plan = build_plan(tracks, all_recordings=args.all_recordings)
    _print_header(root, plan, sum(t.kind == "recording" for t in tracks))
    playlists = library.playlists
    if args.apply:
        return _apply(root, plan, playlists, ask, library.files)
    matches = plan.exact + plan.by_name + plan.remove
    print()
    removed_refs, emptied = broken_by_removal(playlists, [m.recording.path for m in plan.remove])
    print(render_report(matches, [], plan, _preview_changes(playlists, matches),
                        _dead_by_playlist(playlists, root, library.files), root, applied=False,
                        removed_refs=removed_refs, deleted_playlists=emptied))
    if plan.all_recordings:
        todo = f"replace {len(matches) - len(plan.remove)} and remove {len(plan.remove)} recording(s)"
    else:
        todo = f"replace {_plural(len(matches), 'recording')}"
    print(f"Nothing changed. Run again with --apply to {todo}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
