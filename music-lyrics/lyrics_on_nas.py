import os
import re
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import requests
from mutagen.flac import FLAC
from mutagen.id3 import ID3

from replace_recordings import printable, read_flac_tags, walk_library

MUSIC_DIR = os.environ.get("MUSIC_DIR", "/Volumes/music-library")
LOOKUP_WORKERS = 4  # songs looked up at once: overlaps NAS and web waits, stays polite to the APIs

NETEASE_HEADERS = {
    "Referer": "https://music.163.com",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
}

_track = threading.local()  # where the track being looked up in this thread collects its lines


def warn(message):
    """A warning from deep in a lookup: kept with its track's lines when in fetch_song."""
    getattr(_track, "say", print)(printable(message))


def clean_title(title):
    title = re.sub(r'\(.*?\)', '', title)
    title = re.sub(r'\[.*?\]', '', title)
    return title.strip()

def is_synced(text):
    if not text:
        return False
    return bool(re.search(r'\[\d{1,2}:\d{2}', text))

def is_placeholder_lyric(text):
    # NetEase returns instrumental/metadata-only bodies that still carry
    # timestamps; reject them so we don't write junk .lrc files.
    if "纯音乐" in text:  # instrumental marker ("pure music")
        return True
    return not re.sub(r'\[[^\]]*\]', '', text).strip()

def get_tags(filepath):
    try:
        if filepath.endswith(".flac"):
            found = read_flac_tags(filepath)  # skips cover art; None means use mutagen
            tags = found[1] if found else FLAC(filepath)
            artist = tags.get("artist", [""])[0]
            title = tags.get("title", [""])[0]
        elif filepath.endswith(".mp3"):
            audio = ID3(filepath)
            artist = str(audio.get("TPE1", ""))
            title = str(audio.get("TIT2", ""))
        else:
            return None, None
        return artist, title
    except:
        return None, None

def fetch_lrclib(artist, title):
    try:
        r = requests.get("https://lrclib.net/api/get", params={
            "artist_name": artist,
            "track_name": title,
        }, timeout=10)
        if r.status_code == 200:
            data = r.json()
            return data.get("syncedLyrics"), data.get("plainLyrics")
        if r.status_code != 404:  # 404 just means lrclib has no lyrics for it
            warn(f"⚠ lrclib respondió HTTP {r.status_code}")
    except Exception as e:
        warn(f"⚠ Error con lrclib: {e}")
    return None, None


def _netease_json(r):
    """The JSON body, or None after a warning if NetEase answered with an error
    (e.g. code -460 when it throttles), which would otherwise look like "no lyrics"."""
    if r.status_code != 200:
        warn(f"⚠ NetEase respondió HTTP {r.status_code}")
        return None
    data = r.json()
    if data.get("code", 200) != 200:
        warn(f"⚠ NetEase respondió código {data['code']}")
        return None
    return data

def fetch_netease(artist, title):
    try:
        r = requests.get("https://music.163.com/api/search/get", params={
            "s": f"{artist} {title}",
            "type": 1,
            "limit": 5,
        }, headers=NETEASE_HEADERS, timeout=10)
        data = _netease_json(r)
        if data is None:
            return None, None
        songs = (data.get("result") or {}).get("songs") or []
        if not songs:
            return None, None
        song_id = songs[0]["id"]

        r = requests.get("https://music.163.com/api/song/lyric", params={
            "id": song_id,
            "lv": -1,
            "kv": -1,
            "tv": -1,
        }, headers=NETEASE_HEADERS, timeout=10)
        data = _netease_json(r)
        if data is None:
            return None, None
        lyric = ((data.get("lrc") or {}).get("lyric") or "").strip()
        if not lyric or is_placeholder_lyric(lyric):
            return None, None
        if is_synced(lyric):
            return lyric, None
        return None, lyric
    except Exception as e:
        warn(f"⚠ Error con NetEase: {e}")
        return None, None

def resolve_synced(artist, title, say=print):
    synced, plain = fetch_lrclib(artist, title)
    if synced:
        return synced, "lrclib"
    if plain:
        say("⚠ Solo letra plana en lrclib")
    synced, plain = fetch_netease(artist, title)
    if synced:
        return synced, "NetEase"
    if plain:
        say("⚠ Solo letra plana en NetEase")
    return None, None

def fetch_song(filepaths):
    """Look up and save one .lrc's lyrics, from the first of the tracks sharing it (Song.flac,
    Song.mp3) whose tags name artist and title. Returns its output lines, so songs looked up
    at the same time don't print over each other."""
    for filepath in filepaths:
        artist, title = get_tags(filepath)
        if artist and title:
            break
    else:
        return [f"✗ Sin tags: {os.path.basename(p)}" for p in filepaths]
    lines = fetch_lyrics(filepath, artist, title)
    lines += [f"↷ Mismo .lrc que otra pista: {os.path.basename(p)}"
              for p in filepaths if p != filepath]
    return lines

def fetch_lyrics(filepath, artist, title):
    clean = clean_title(title)
    lines = [f"→ Buscando: {artist} - {clean}"]
    _track.say = lines.append
    try:
        synced, source = resolve_synced(artist, clean, say=lines.append)
    finally:
        del _track.say
    if not synced:
        lines.append("✗ No encontrado")
        return lines
    try:
        with open(os.path.splitext(filepath)[0] + ".lrc", "w", encoding="utf-8") as f:
            f.write(synced)
    except OSError as e:  # one unwritable folder must not stop the rest of the library
        lines.append(f"✗ No se pudo guardar ({source}): {e}")
    else:
        lines.append(f"✓ Descargado ({source})")
    return lines

def main():
    library = walk_library(MUSIC_DIR)  # one parallel listing; skips replace_recordings.py's trash
    # the share ignores letter case (and the listing's Unicode form), so compare that way
    # every listed name, links included: a linked .lrc is lyrics too, never overwritten
    existing = {unicodedata.normalize("NFC", p).casefold() for p in library.paths}
    songs = {}  # .lrc -> its tracks: Song.flac and Song.mp3 share Song.lrc, looked up once
    for filepath in library.paths:
        file = os.path.basename(filepath)
        if not file.endswith((".flac", ".mp3")):
            continue
        lrc = unicodedata.normalize("NFC", os.path.splitext(filepath)[0] + ".lrc").casefold()
        if lrc in existing:
            print(f"✓ Ya existe: {printable(file)}")
        else:
            songs.setdefault(lrc, []).append(filepath)
    with ThreadPoolExecutor(LOOKUP_WORKERS) as pool:
        try:
            for lines in pool.map(fetch_song, songs.values()):  # in library order: a slow track holds back the rest
                print("\n".join(printable(line) for line in lines))  # each line on its own: a name can't forge one
        except KeyboardInterrupt:  # map() queued every song: drop the rest, don't wait them out
            pool.shutdown(wait=False, cancel_futures=True)
            raise

if __name__ == "__main__":
    main()
