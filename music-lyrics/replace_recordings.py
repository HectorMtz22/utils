import os
from dataclasses import dataclass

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
