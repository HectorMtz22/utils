# music-lyrics

Fetches synced lyrics for a local FLAC/MP3 library and writes a `.lrc` file next
to each track.

[lrclib.net](https://lrclib.net) is tried first, then
[NetEase Cloud Music](https://music.163.com) as a fallback. Only **synced**
(timestamped) lyrics are written — tracks where only plain lyrics exist are
reported as warnings rather than written.

```bash
uv sync
export MUSIC_DIR=/path/to/your/music   # default: /Volumes/music-library
uv run python lyrics_on_nas.py
```

## Replace recordings with Tidal copies

`replace_recordings.py` finds songs you recorded with Audacity (FLACs written
by libFLAC that carry a MusicBrainz track id) and swaps them for the Tidal
download of the same song (FLACs from Lavf with a `upc` tag). Anything else is
never touched. Songs are matched by ISRC; if there is none, by artist + title,
and you confirm each of those yourself.

```bash
cd music-lyrics
uv run python replace_recordings.py            # preview: changes nothing
uv run python replace_recordings.py --apply    # asks, then replaces
MUSIC_DIR=/path/to/music uv run python replace_recordings.py   # or --music-dir /path
```

The preview prints counts and a full report. With `--apply` you are asked per
album folder (exact matches) or per song (name matches): `y` yes, `n` no,
`a` yes to all remaining (folders only; name matches are always asked one by
one), `q` stop and decline the rest. Approved recordings
(and their `.lrc`) are moved to `<library>/_replaced_recordings/`, and `.m3u` /
`.m3u8` playlists are repointed to the Tidal files (the original is saved once
as `<playlist>.bak`). A report is written to
`_replaced_recordings/report-YYYY-MM-DD-HHMMSS.md`.
Ctrl-C while moving stops cleanly: playlists for files already moved are still
fixed and the report is still written.

The `.lrc` moves with its recording, so the Tidal copy may lack lyrics: run
`uv run python lyrics_on_nas.py` afterwards to fetch them.

**Remove every recording, no Tidal check:** add `--all-recordings`. The preview
lists all recordings; with `--apply` you confirm per folder and they are moved
to `_replaced_recordings/` the same way. Playlists are left as they are, so
entries pointing at removed recordings will be broken.

```bash
uv run python replace_recordings.py --all-recordings            # list them
uv run python replace_recordings.py --all-recordings --apply    # asks, then removes
```

**Undo:** move the files back from `_replaced_recordings/` to the same relative
path in the library, and copy each `<playlist>.bak` over its playlist.

## Develop

```bash
uv sync
uv run pytest
```

