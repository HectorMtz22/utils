import lyrics_on_nas


# ---------------------------------------------------------------------------
# is_synced
# ---------------------------------------------------------------------------

def test_is_synced_true_on_timestamped():
    assert lyrics_on_nas.is_synced("[00:12.34] hola") is True


def test_is_synced_false_on_plain():
    assert lyrics_on_nas.is_synced("just some plain lyrics\nno timestamps") is False


def test_is_synced_false_on_empty():
    assert lyrics_on_nas.is_synced("") is False


def test_is_synced_false_on_none():
    assert lyrics_on_nas.is_synced(None) is False


# ---------------------------------------------------------------------------
# fetch_netease
# ---------------------------------------------------------------------------

class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _make_netease_get(search_payload, lyric_payload,
                      search_status=200, lyric_status=200):
    def fake_get(url, params=None, headers=None, timeout=None):
        if "search" in url:
            return FakeResponse(search_status, search_payload)
        if "lyric" in url:
            return FakeResponse(lyric_status, lyric_payload)
        raise AssertionError(f"unexpected url: {url}")
    return fake_get


def test_fetch_netease_returns_synced(monkeypatch):
    search = {"result": {"songs": [{"id": 42}]}}
    lyric = {"lrc": {"lyric": "[00:01.00] línea sincronizada"}}
    monkeypatch.setattr(lyrics_on_nas.requests, "get",
                        _make_netease_get(search, lyric))
    synced, plain = lyrics_on_nas.fetch_netease("Artist", "Title")
    assert synced == "[00:01.00] línea sincronizada"
    assert plain is None


def test_fetch_netease_returns_plain(monkeypatch):
    search = {"result": {"songs": [{"id": 42}]}}
    lyric = {"lrc": {"lyric": "letra sin marcas de tiempo"}}
    monkeypatch.setattr(lyrics_on_nas.requests, "get",
                        _make_netease_get(search, lyric))
    synced, plain = lyrics_on_nas.fetch_netease("Artist", "Title")
    assert synced is None
    assert plain == "letra sin marcas de tiempo"


def test_fetch_netease_no_songs(monkeypatch):
    search = {"result": {"songs": []}}
    lyric = {"lrc": {"lyric": "[00:01.00] never reached"}}
    monkeypatch.setattr(lyrics_on_nas.requests, "get",
                        _make_netease_get(search, lyric))
    assert lyrics_on_nas.fetch_netease("Artist", "Title") == (None, None)


def test_fetch_netease_request_error(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("network down")
    monkeypatch.setattr(lyrics_on_nas.requests, "get", boom)
    assert lyrics_on_nas.fetch_netease("Artist", "Title") == (None, None)


# ---------------------------------------------------------------------------
# resolve_synced selection
# ---------------------------------------------------------------------------

def test_resolve_synced_lrclib_synced_skips_netease(monkeypatch):
    monkeypatch.setattr(lyrics_on_nas, "fetch_lrclib",
                        lambda a, t: ("[00:01.00] desde lrclib", None))

    def must_not_call(a, t):
        raise AssertionError("fetch_netease should not be called")
    monkeypatch.setattr(lyrics_on_nas, "fetch_netease", must_not_call)

    assert lyrics_on_nas.resolve_synced("A", "T") == ("[00:01.00] desde lrclib", "lrclib")


def test_resolve_synced_lrclib_plain_then_netease(monkeypatch, capsys):
    monkeypatch.setattr(lyrics_on_nas, "fetch_lrclib",
                        lambda a, t: (None, "plana lrclib"))
    monkeypatch.setattr(lyrics_on_nas, "fetch_netease",
                        lambda a, t: ("[00:02.00] desde netease", None))

    synced, source = lyrics_on_nas.resolve_synced("A", "T")
    assert synced == "[00:02.00] desde netease"
    assert source == "NetEase"
    out = capsys.readouterr().out
    assert "⚠ Solo letra plana en lrclib" in out


def test_resolve_synced_both_plain(monkeypatch, capsys):
    monkeypatch.setattr(lyrics_on_nas, "fetch_lrclib",
                        lambda a, t: (None, "plana lrclib"))
    monkeypatch.setattr(lyrics_on_nas, "fetch_netease",
                        lambda a, t: (None, "plana netease"))

    assert lyrics_on_nas.resolve_synced("A", "T") == (None, None)
    out = capsys.readouterr().out
    assert "⚠ Solo letra plana en lrclib" in out
    assert "⚠ Solo letra plana en NetEase" in out


def test_resolve_synced_nothing(monkeypatch, capsys):
    monkeypatch.setattr(lyrics_on_nas, "fetch_lrclib", lambda a, t: (None, None))
    monkeypatch.setattr(lyrics_on_nas, "fetch_netease", lambda a, t: (None, None))

    assert lyrics_on_nas.resolve_synced("A", "T") == (None, None)
    out = capsys.readouterr().out
    assert "⚠" not in out


# ---------------------------------------------------------------------------
# fetch_lrclib
# ---------------------------------------------------------------------------

def _make_lrclib_get(payload, status=200):
    def fake_get(url, params=None, headers=None, timeout=None):
        return FakeResponse(status, payload)
    return fake_get


def test_fetch_lrclib_returns_synced_and_plain(monkeypatch):
    payload = {"syncedLyrics": "[00:01.00] sync", "plainLyrics": "plain"}
    monkeypatch.setattr(lyrics_on_nas.requests, "get", _make_lrclib_get(payload))
    assert lyrics_on_nas.fetch_lrclib("A", "T") == ("[00:01.00] sync", "plain")


def test_fetch_lrclib_plain_only(monkeypatch):
    payload = {"syncedLyrics": None, "plainLyrics": "plain"}
    monkeypatch.setattr(lyrics_on_nas.requests, "get", _make_lrclib_get(payload))
    assert lyrics_on_nas.fetch_lrclib("A", "T") == (None, "plain")


def test_fetch_lrclib_non_200(monkeypatch):
    monkeypatch.setattr(lyrics_on_nas.requests, "get",
                        _make_lrclib_get({"syncedLyrics": "[00:01.00] x"}, status=404))
    assert lyrics_on_nas.fetch_lrclib("A", "T") == (None, None)


def test_fetch_lrclib_request_error(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("network down")
    monkeypatch.setattr(lyrics_on_nas.requests, "get", boom)
    assert lyrics_on_nas.fetch_lrclib("A", "T") == (None, None)


# ---------------------------------------------------------------------------
# fetch_netease — error / empty branches
# ---------------------------------------------------------------------------

def test_fetch_netease_search_non_200(monkeypatch):
    monkeypatch.setattr(lyrics_on_nas.requests, "get",
                        _make_netease_get({}, {}, search_status=500))
    assert lyrics_on_nas.fetch_netease("A", "T") == (None, None)


def test_fetch_netease_lyric_non_200(monkeypatch):
    search = {"result": {"songs": [{"id": 42}]}}
    monkeypatch.setattr(lyrics_on_nas.requests, "get",
                        _make_netease_get(search, {}, lyric_status=404))
    assert lyrics_on_nas.fetch_netease("A", "T") == (None, None)


def test_fetch_netease_empty_body(monkeypatch):
    search = {"result": {"songs": [{"id": 42}]}}
    lyric = {"lrc": {"lyric": "   "}}
    monkeypatch.setattr(lyrics_on_nas.requests, "get",
                        _make_netease_get(search, lyric))
    assert lyrics_on_nas.fetch_netease("A", "T") == (None, None)


# ---------------------------------------------------------------------------
# is_placeholder_lyric — NetEase instrumental / metadata-only filtering
# ---------------------------------------------------------------------------

def test_is_placeholder_instrumental():
    assert lyrics_on_nas.is_placeholder_lyric("[99:00.00]纯音乐，请欣赏") is True


def test_is_placeholder_timestamps_only():
    assert lyrics_on_nas.is_placeholder_lyric("[00:00.00]\n[00:01.00]") is True


def test_is_placeholder_false_on_real_lyrics():
    assert lyrics_on_nas.is_placeholder_lyric("[00:01.00] hola mundo") is False


def test_fetch_netease_skips_instrumental(monkeypatch):
    search = {"result": {"songs": [{"id": 42}]}}
    lyric = {"lrc": {"lyric": "[99:00.00]纯音乐，请欣赏"}}
    monkeypatch.setattr(lyrics_on_nas.requests, "get",
                        _make_netease_get(search, lyric))
    assert lyrics_on_nas.fetch_netease("A", "T") == (None, None)


def test_main_skips_replace_recordings_trash(tmp_path, monkeypatch):
    (tmp_path / "a.flac").write_bytes(b"")
    (tmp_path / "_replaced_recordings").mkdir()
    (tmp_path / "_replaced_recordings" / "b.flac").write_bytes(b"")
    seen = []
    monkeypatch.setattr(lyrics_on_nas, "MUSIC_DIR", str(tmp_path))
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: seen.append(p) or (None, None))
    lyrics_on_nas.main()
    assert seen == [str(tmp_path / "a.flac")]


# ---------------------------------------------------------------------------
# Speed over SMB: one listing, lean FLAC tags, lookups in parallel
# ---------------------------------------------------------------------------

import os
import threading
import time

import pytest

from mutagen.flac import FLAC, Picture

from conftest import EVIL, assert_clean, make_flac


def test_main_knows_existing_lrc_from_the_listing(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.flac").write_bytes(b"")
    (tmp_path / "a.lrc").write_text("[00:01]la")
    (tmp_path / "b.mp3").write_bytes(b"")
    monkeypatch.setattr(lyrics_on_nas, "MUSIC_DIR", str(tmp_path))
    monkeypatch.setattr(lyrics_on_nas.os.path, "exists",
                        lambda p: (_ for _ in ()).throw(AssertionError(f"disk check for {p}")))
    seen = []
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: seen.append(p) or (None, None))
    lyrics_on_nas.main()
    assert seen == [str(tmp_path / "b.mp3")]
    assert "✓ Ya existe: a.flac" in capsys.readouterr().out


def test_get_tags_flac_skips_cover_art(tmp_path, monkeypatch):
    path = make_flac(tmp_path / "a.flac", artist="Ana", title="Hola")
    audio = FLAC(path)
    pic = Picture()
    pic.type, pic.mime, pic.data = 3, "image/jpeg", b"\xff" * 300_000
    audio.add_picture(pic)
    audio.save()
    read, real_open = [], open

    class Counting:
        def __init__(self, f): self.f = f
        def __enter__(self): return self
        def __exit__(self, *a): self.f.close()
        def __getattr__(self, name): return getattr(self.f, name)
        def read(self, n=-1):
            data = self.f.read(n); read.append(len(data)); return data
        def readinto(self, b):
            n = self.f.readinto(b); read.append(n or 0); return n

    monkeypatch.setattr("builtins.open", lambda p, *a, **k: Counting(real_open(p, *a, **k)))
    tags = lyrics_on_nas.get_tags(path)
    monkeypatch.undo()
    assert tags == ("Ana", "Hola")
    assert sum(read) < 10_000


def test_main_looks_up_songs_in_parallel_and_keeps_each_songs_lines_together(
        tmp_path, monkeypatch, capsys):
    for name in ("a", "b"):
        (tmp_path / f"{name}.flac").write_bytes(b"")
    monkeypatch.setattr(lyrics_on_nas, "MUSIC_DIR", str(tmp_path))
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: ("Art", os.path.basename(p)[0]))
    both_running = threading.Barrier(2, timeout=5)  # sequential lookups would time out here

    def resolve(artist, title, say=print):
        both_running.wait()
        say(f"⚠ note for {title}")
        return (f"[00:01]{title}", "lrclib") if title == "a" else (None, None)

    monkeypatch.setattr(lyrics_on_nas, "resolve_synced", resolve)
    lyrics_on_nas.main()
    assert capsys.readouterr().out.splitlines() == [
        "→ Buscando: Art - a", "⚠ note for a", "✓ Descargado (lrclib)",
        "→ Buscando: Art - b", "⚠ note for b", "✗ No encontrado",
    ]
    assert (tmp_path / "a.lrc").read_text() == "[00:01]a"
    assert not (tmp_path / "b.lrc").exists()


def test_resolve_synced_sends_notes_to_say(monkeypatch):
    monkeypatch.setattr(lyrics_on_nas, "fetch_lrclib", lambda a, t: (None, "plain"))
    monkeypatch.setattr(lyrics_on_nas, "fetch_netease", lambda a, t: (None, None))
    notes = []
    assert lyrics_on_nas.resolve_synced("A", "T", say=notes.append) == (None, None)
    assert notes == ["⚠ Solo letra plana en lrclib"]


# ---------------------------------------------------------------------------
# Review fixes: shared .lrc, letter case, unwritable .lrc, API errors visible
# ---------------------------------------------------------------------------

def _library_of(tmp_path, monkeypatch, *names):
    for name in names:
        (tmp_path / name).write_bytes(b"")
    monkeypatch.setattr(lyrics_on_nas, "MUSIC_DIR", str(tmp_path))


def test_main_looks_up_only_one_track_per_lrc(tmp_path, monkeypatch, capsys):
    _library_of(tmp_path, monkeypatch, "Song.flac", "Song.mp3")
    seen, looked_up = [], []
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: seen.append(p) or ("Art", "Song"))
    monkeypatch.setattr(lyrics_on_nas, "resolve_synced",
                        lambda a, t, say=print: looked_up.append(t) or ("[00:01]x", "lrclib"))
    lyrics_on_nas.main()
    assert seen == [str(tmp_path / "Song.flac")] and looked_up == ["Song"]
    assert capsys.readouterr().out.splitlines() == [
        "→ Buscando: Art - Song", "✓ Descargado (lrclib)",
        "↷ Mismo .lrc que otra pista: Song.mp3"]


def test_main_uses_the_tagged_track_when_its_lrc_twin_has_no_tags(
        tmp_path, monkeypatch, capsys):
    _library_of(tmp_path, monkeypatch, "Song.flac", "Song.mp3")
    monkeypatch.setattr(lyrics_on_nas, "get_tags",
                        lambda p: ("Art", "Song") if p.endswith(".mp3") else (None, None))
    monkeypatch.setattr(lyrics_on_nas, "resolve_synced",
                        lambda a, t, say=print: ("[00:01]x", "lrclib"))
    lyrics_on_nas.main()
    assert capsys.readouterr().out.splitlines() == [
        "→ Buscando: Art - Song", "✓ Descargado (lrclib)",
        "↷ Mismo .lrc que otra pista: Song.flac"]
    assert (tmp_path / "Song.lrc").read_text() == "[00:01]x"


def test_main_reports_every_untagged_track_of_a_shared_lrc(tmp_path, monkeypatch, capsys):
    _library_of(tmp_path, monkeypatch, "Song.flac", "Song.mp3")
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: (None, None))
    lyrics_on_nas.main()
    assert capsys.readouterr().out.splitlines() == [
        "✗ Sin tags: Song.flac", "✗ Sin tags: Song.mp3"]


def test_ctrl_c_cancels_queued_lookups_instead_of_running_them(tmp_path, monkeypatch):
    _library_of(tmp_path, monkeypatch, *(f"{i:02}.flac" for i in range(40)))
    ran = []

    def fetch(paths):
        time.sleep(0.05)
        ran.append(paths)
        return ["done"]

    def ctrl_c(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(lyrics_on_nas, "fetch_song", fetch)
    monkeypatch.setattr("builtins.print", ctrl_c)  # Ctrl-C while printing the first track
    with pytest.raises(KeyboardInterrupt):
        lyrics_on_nas.main()
    assert len(ran) <= 2 * lyrics_on_nas.LOOKUP_WORKERS  # only the lookups already running


def test_main_existing_lrc_matches_ignoring_letter_case(tmp_path, monkeypatch, capsys):
    _library_of(tmp_path, monkeypatch, "Track.flac", "track.LRC")
    monkeypatch.setattr(lyrics_on_nas, "get_tags",
                        lambda p: (_ for _ in ()).throw(AssertionError("looked up")))
    lyrics_on_nas.main()
    assert "✓ Ya existe: Track.flac" in capsys.readouterr().out


def test_main_carries_on_when_an_lrc_cannot_be_saved(tmp_path, monkeypatch, capsys):
    (tmp_path / "locked").mkdir()
    _library_of(tmp_path, monkeypatch, "locked/a.flac", "b.flac")
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: ("Art", os.path.basename(p)[0]))
    monkeypatch.setattr(lyrics_on_nas, "resolve_synced",
                        lambda a, t, say=print: (f"[00:01]{t}", "lrclib"))
    (tmp_path / "locked").chmod(0o555)
    try:
        lyrics_on_nas.main()
    finally:
        (tmp_path / "locked").chmod(0o755)
    out = capsys.readouterr().out
    assert "✗ No se pudo guardar" in out
    assert (tmp_path / "b.lrc").read_text() == "[00:01]b"


def test_fetch_lrclib_warns_on_errors_but_not_on_not_found(monkeypatch, capsys):
    monkeypatch.setattr(lyrics_on_nas.requests, "get", _make_lrclib_get({}, status=429))
    assert lyrics_on_nas.fetch_lrclib("A", "T") == (None, None)
    monkeypatch.setattr(lyrics_on_nas.requests, "get", _make_lrclib_get({}, status=404))
    lyrics_on_nas.fetch_lrclib("A", "T")
    def boom(*a, **k):
        raise RuntimeError("network down")
    monkeypatch.setattr(lyrics_on_nas.requests, "get", boom)
    lyrics_on_nas.fetch_lrclib("A", "T")
    assert capsys.readouterr().out.splitlines() == [
        "⚠ lrclib respondió HTTP 429", "⚠ Error con lrclib: network down"]


def test_fetch_netease_warns_on_http_and_api_errors(monkeypatch, capsys):
    monkeypatch.setattr(lyrics_on_nas.requests, "get",
                        _make_netease_get({}, {}, search_status=503))
    assert lyrics_on_nas.fetch_netease("A", "T") == (None, None)
    monkeypatch.setattr(lyrics_on_nas.requests, "get",
                        _make_netease_get({"code": -460, "msg": "Cheating"}, {}))
    assert lyrics_on_nas.fetch_netease("A", "T") == (None, None)
    assert capsys.readouterr().out.splitlines() == [
        "⚠ NetEase respondió HTTP 503", "⚠ NetEase respondió código -460"]


def test_api_warnings_stay_with_their_track(tmp_path, monkeypatch, capsys):
    _library_of(tmp_path, monkeypatch, "a.flac")
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: ("Art", "a"))
    monkeypatch.setattr(lyrics_on_nas.requests, "get", _make_lrclib_get({}, status=500))
    monkeypatch.setattr(lyrics_on_nas, "fetch_netease", lambda a, t: (None, None))
    lyrics_on_nas.main()
    assert capsys.readouterr().out.splitlines() == [
        "→ Buscando: Art - a", "⚠ lrclib respondió HTTP 500", "✗ No encontrado"]


def test_main_never_overwrites_a_symlinked_lrc(tmp_path, monkeypatch, capsys):
    _library_of(tmp_path, monkeypatch, "Song.flac", "lyrics.txt")
    (tmp_path / "Song.lrc").symlink_to(tmp_path / "lyrics.txt")
    monkeypatch.setattr(lyrics_on_nas, "get_tags",
                        lambda p: (_ for _ in ()).throw(AssertionError("looked up")))
    lyrics_on_nas.main()
    assert "✓ Ya existe: Song.flac" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# names and tags are untrusted: nothing in them may reach the terminal as a control code
# ---------------------------------------------------------------------------


def test_main_cleans_names_in_ya_existe_and_sin_tags(tmp_path, monkeypatch, capsys):
    _library_of(tmp_path, monkeypatch, f"{EVIL}.flac", f"{EVIL}.lrc", f"b{EVIL}.flac",
                f"b{EVIL}.mp3")
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: (None, None))
    lyrics_on_nas.main()
    out = capsys.readouterr().out
    assert_clean(out)
    assert "✓ Ya existe: x?[31m?FORGED.flac" in out
    assert out.count("✗ Sin tags: bx?[31m?FORGED.") == 2


def test_main_cleans_tags_but_looks_up_and_saves_the_originals(tmp_path, monkeypatch, capsys):
    _library_of(tmp_path, monkeypatch, f"{EVIL}.flac", f"{EVIL}.mp3")
    monkeypatch.setattr(lyrics_on_nas, "get_tags",
                        lambda p: (f"Art{EVIL}", f"Song{EVIL}") if p.endswith(".flac") else (None, None))
    looked_up = []
    monkeypatch.setattr(lyrics_on_nas, "resolve_synced",
                        lambda a, t, say=print: looked_up.append((a, t)) or ("[00:01]x\n[00:02]y\n", "lrclib"))
    lyrics_on_nas.main()
    assert_clean(capsys.readouterr().out)
    assert looked_up == [(f"Art{EVIL}", f"Song{EVIL}")]  # clean_title only strips brackets
    assert (tmp_path / f"{EVIL}.lrc").read_text() == "[00:01]x\n[00:02]y\n"  # newlines kept


def test_main_cleans_errors_that_quote_the_tags(tmp_path, monkeypatch, capsys):
    _library_of(tmp_path, monkeypatch, "a.flac")
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: (f"Art{EVIL}", f"Song{EVIL}"))

    sent = []

    def get(url, **kw):
        sent.append(kw["params"])
        raise RuntimeError("failed for " + " ".join(map(str, kw["params"].values())))

    monkeypatch.setattr(lyrics_on_nas.requests, "get", get)
    lyrics_on_nas.main()
    out = capsys.readouterr().out
    assert "Error con lrclib" in out
    assert_clean(out)
    lrclib, netease = sent  # the requests carry the original tags
    assert lrclib == {"artist_name": f"Art{EVIL}", "track_name": f"Song{EVIL}"}
    assert netease["s"] == f"Art{EVIL} Song{EVIL}"


def test_warn_outside_a_track_is_cleaned_too(capsys):
    lyrics_on_nas.warn(f"⚠ {EVIL}")
    assert_clean(capsys.readouterr().out)


def test_main_cleans_the_save_error(tmp_path, monkeypatch, capsys):
    _library_of(tmp_path, monkeypatch, "a.flac")
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: ("A", "S"))
    monkeypatch.setattr(lyrics_on_nas, "resolve_synced",
                        lambda a, t, say=print: ("[00:01]x", "lrclib"))

    def no_open(*a, **k):
        raise OSError(f"cannot write {EVIL}")

    monkeypatch.setattr("builtins.open", no_open)
    lyrics_on_nas.main()
    out = capsys.readouterr().out
    assert "No se pudo guardar" in out
    assert_clean(out)


def test_main_keeps_text_people_use(tmp_path, monkeypatch, capsys):
    name = "Café 東京 👨\u200d👩\u200d👧"
    _library_of(tmp_path, monkeypatch, f"{name}.flac")
    monkeypatch.setattr(lyrics_on_nas, "get_tags", lambda p: (None, None))
    lyrics_on_nas.main()
    assert f"✗ Sin tags: {name}.flac" in capsys.readouterr().out
