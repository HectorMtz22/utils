import os
import re
import unicodedata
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
    tidal: Track
    how: str  # "isrc" | "name"


@dataclass
class Plan:
    exact: list = field(default_factory=list)
    by_name: list = field(default_factory=list)
    no_copy: list = field(default_factory=list)
    uncertain: list = field(default_factory=list)


def normalize(text):
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"\(.*?\)|\[.*?\]", "", text)
    return "".join(c for c in text if c.isalnum())


def name_key(track):
    first_artist = re.split(r",|;|&| feat", track.artist, maxsplit=1)[0]
    artist, title = normalize(first_artist), normalize(track.title)
    return f"{artist}|{title}" if artist and title else ""


def build_plan(tracks):
    plan = Plan(uncertain=[t for t in tracks if t.kind == "uncertain"])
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
