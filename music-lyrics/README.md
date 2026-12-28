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

It lists the library once (16 folders at a time) and knows which tracks already
have a `.lrc` from that listing, reads FLAC tags without loading embedded cover
art, and looks up 4 tracks at a time. Each track's output lines stay together.
`_replaced_recordings/` (see below) is skipped. Tracks that share a `.lrc`
(`Song.flac` and `Song.mp3`) are looked up once, with the first one whose
tags give artist and title; an existing `.lrc` counts whatever its letter case. If lrclib or NetEase answers with an error (for
example NetEase throttling), you see a `⚠` warning instead of a silent
"No encontrado".

## Replace recordings with Tidal copies

`replace_recordings.py` finds songs you recorded with Audacity (FLACs written
by libFLAC that carry a MusicBrainz track id) and swaps them for the Tidal
download of the same song (FLACs from Lavf with a `upc` tag). Anything else is
never touched. Songs are matched by ISRC; if there is none, by artist + title,
and you confirm each of those yourself. Two songs tagged with different ISRCs
are never name-matched (a live or remixed version keeps its own ISRC).

```bash
cd music-lyrics
uv run python replace_recordings.py            # preview: changes nothing
uv run python replace_recordings.py --apply    # asks, then replaces
MUSIC_DIR=/path/to/music uv run python replace_recordings.py   # or --music-dir /path
```

The preview prints counts and a full report. With `--apply` you are asked per
album folder (exact matches) or per song (name matches): `y` yes, `n` no,
`a` yes to all remaining of that kind (at a folder prompt it covers the
remaining folders, but name matches are still asked; at a name-match prompt it
covers the remaining name matches), `q` stop and decline the rest. Approved recordings
(and their `.lrc`) are moved to `<library>/_replaced_recordings/`, and `.m3u` /
`.m3u8` playlists are repointed to the Tidal files (each run saves the playlist
as it was just before as `<playlist>.bak`, replacing any older one). Legacy
non-UTF-8 playlists (e.g. cp1252 `.m3u`) are read and written back in their own
encoding. A report is
written to `_replaced_recordings/report-YYYY-MM-DD-HHMMSS.md`.
Ctrl-C after the prompts never cuts a step in half: while moving, it stops after
the current song (which moves with its `.lrc` or not at all); while updating
playlists, it stops after the current playlist. Either way, playlists for the
files already moved are fixed and the report is still written, however many
times you press it (Ctrl-\ quits at once). A playlist that can't be updated is
listed in the report instead of stopping it.

The `.lrc` moves with its recording, so the Tidal copy may lack lyrics: run
`uv run python lyrics_on_nas.py` afterwards to fetch them.

**Remove every recording:** add `--all-recordings`. There is no name matching
and no per-song question. Recordings with an exact ISRC match are replaced as
above (playlists repointed). Every other recording is moved to
`_replaced_recordings/` as well, after you confirm each folder. Their playlist
entries can't be repointed, so they will be broken: the preview and the report
list them under "Playlists with removed songs". A playlist left with nothing
but removed recordings is deleted (moved to `_replaced_recordings/` too, along
with its `.bak` if it has one).

```bash
uv run python replace_recordings.py --all-recordings            # preview
uv run python replace_recordings.py --all-recordings --apply    # asks, then replaces and removes
```

**Undo:** move the files back from `_replaced_recordings/` to the same relative
path in the library (but leave `.ndignore` and the reports there), and copy each
`<playlist>.bak` over its playlist.

**Navidrome:** `--apply` puts a blank `.ndignore` in `_replaced_recordings/`
(before moving anything), so Navidrome doesn't index the moved recordings as
duplicates. An existing `.ndignore` there is left as it is (with a warning if
it isn't blank). If the file can't be created, for example on a share that
refuses dotfiles, you get a warning and the run carries on. Never move the
`.ndignore` back into the library: a blank one there hides the whole library
from Navidrome. `lyrics_on_nas.py` skips `_replaced_recordings/` too. Navidrome's
docs don't say whether `.ndignore` also stops playlist auto-import from that folder.

### Speed on a NAS (SMB)

Over SMB most of the time goes to waiting on network round trips, not to
transferring data. Measured on a 2,807-FLAC library (1,731 folders, 39
playlists) mounted from a TrueNAS share in Finder, a dry run took **377 s**
before and **18 s** now (11 s on a second run, while macOS still caches the
listing). The script:

- lists the library **once**, 16 folders at a time (it used to walk it twice,
  one folder at a time: ~64 s → ~3 s);
- reads only each FLAC's tag and length blocks and **skips embedded cover art**,
  16 files at a time. mutagen read ~1.5 MB per file, mostly pictures; now it's
  ~2 KB (~6 min → ~12 s). FLACs with an ID3 header still go through mutagen;
- checks playlist entries against that listing and only asks the NAS about
  entries it doesn't find (1,789 checks, ~8 s → ~1 s). This also stops
  accented names being reported as broken when the playlist and the share
  encode the accents differently.

If it is still slow for you:

- **Use a wired connection.** Wi-Fi adds latency to every round trip.
- **Run it on the NAS itself**, over SSH, with `MUSIC_DIR` set to the
  dataset's local path (e.g. `/mnt/<pool>/music-library`). There is no network
  in the way at all. On TrueNAS this needs Python and `uv` in a shell where you
  are allowed to install them, for example a container.
- **Turn off SMB packet signing** on your Mac, if your home network is trusted:
  add `[default]` and `signing_required=no` to `/etc/nsmb.conf`, then unmount and
  reconnect the share. Signing every packet costs throughput; it protects
  against tampering on untrusted networks. (Not measured here.)
- **Leave the share alone while it runs.** Finder previews, Spotlight or
  Navidrome scanning the same share compete for the same connection.

## Playlist covers

Copy each playlist folder's `cover.jpg` to `<playlist name>.jpg` next to the
playlist (`.m3u` and `.m3u8`). Navidrome v0.61.0+ uses that image as the
playlist's cover, unless one was uploaded in its web UI.

```bash
uv run python playlist_covers.py            # preview: changes nothing
uv run python playlist_covers.py --apply    # copy the images
```

It only adds files: an existing `<playlist>.jpg` is never overwritten, and
`cover.jpg` and the playlists are never modified. `X.m3u` and `X.m3u8` in one
folder share one image and are reported once, under the first. Skipped, and listed in the
report: playlists that already have an image, and playlists with no `cover.jpg`
in their folder. A failed copy is reported, its partial file is removed, it doesn't stop
the others, and the exit code is 1. If that partial file can't be removed, the
report gives its path: delete it by hand, or the next run takes it for a real cover.
`--apply` prints each copy as it happens, so an interrupted run shows what was added. `--music-dir` / `MUSIC_DIR` work as above.

## Develop

```bash
uv sync
uv run pytest
```

