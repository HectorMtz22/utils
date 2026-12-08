import os
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import requests
from mutagen.flac import FLAC
from mutagen.id3 import ID3

from replace_recordings import read_flac_tags, walk_library

MUSIC_DIR = os.environ.get("MUSIC_DIR", "/Volumes/music-library")
LOOKUP_WORKERS = 4  # songs looked up at once: overlaps NAS and web waits, stays polite to the APIs

NETEASE_HEADERS = {
    "Referer": "https://music.163.com",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
}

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
    except:
        pass
    return None, None

def fetch_netease(artist, title):
    try:
        r = requests.get("https://music.163.com/api/search/get", params={
            "s": f"{artist} {title}",
            "type": 1,
            "limit": 5,
        }, headers=NETEASE_HEADERS, timeout=10)
        if r.status_code != 200:
            return None, None
        songs = (r.json().get("result") or {}).get("songs") or []
        if not songs:
            return None, None
        song_id = songs[0]["id"]

        r = requests.get("https://music.163.com/api/song/lyric", params={
            "id": song_id,
            "lv": -1,
            "kv": -1,
            "tv": -1,
        }, headers=NETEASE_HEADERS, timeout=10)
        if r.status_code != 200:
            return None, None
        lyric = ((r.json().get("lrc") or {}).get("lyric") or "").strip()
        if not lyric or is_placeholder_lyric(lyric):
            return None, None
        if is_synced(lyric):
            return lyric, None
        return None, lyric
    except:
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

def fetch_song(filepath):
    """Look up and save one song's lyrics; returns its output lines, so songs looked up at
    the same time don't print over each other."""
    file = os.path.basename(filepath)
    artist, title = get_tags(filepath)
    if not artist or not title:
        return [f"✗ Sin tags: {file}"]
    clean = clean_title(title)
    lines = [f"→ Buscando: {artist} - {clean}"]
    synced, source = resolve_synced(artist, clean, say=lines.append)
    if synced:
        with open(os.path.splitext(filepath)[0] + ".lrc", "w", encoding="utf-8") as f:
            f.write(synced)
        lines.append(f"✓ Descargado ({source})")
    else:
        lines.append("✗ No encontrado")
    return lines

def main():
    library = walk_library(MUSIC_DIR)  # one parallel listing; skips replace_recordings.py's trash
    songs = []
    for filepath in library.paths:
        file = os.path.basename(filepath)
        if not file.endswith((".flac", ".mp3")):
            continue
        lrc = unicodedata.normalize("NFC", os.path.splitext(filepath)[0] + ".lrc")
        if lrc in library.files:
            print(f"✓ Ya existe: {file}")
            continue
        songs.append(filepath)
    with ThreadPoolExecutor(LOOKUP_WORKERS) as pool:
        for lines in pool.map(fetch_song, songs):  # in order, as each song finishes
            print("\n".join(lines))

if __name__ == "__main__":
    main()
