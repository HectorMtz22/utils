import unicodedata

import replace_recordings as rr
from conftest import make_flac

RECORDING_VENDOR = "reference libFLAC 1.4.2 20221022"
TIDAL_VENDOR = "Lavf61.7.103"


# ---------------------------------------------------------------------------
# classify
# ---------------------------------------------------------------------------

def test_classify_recording():
    assert rr.classify(RECORDING_VENDOR, {"musicbrainz_trackid", "isrc"}) == "recording"


def test_classify_tidal():
    assert rr.classify(TIDAL_VENDOR, {"upc", "isrc"}) == "tidal"


def test_classify_libflac_with_tidal_tags_is_uncertain():
    assert rr.classify(RECORDING_VENDOR, {"upc", "isrc"}) == "uncertain"


def test_classify_lavf_with_musicbrainz_is_uncertain():
    assert rr.classify(TIDAL_VENDOR, {"musicbrainz_trackid"}) == "uncertain"


def test_classify_plain_is_other():
    assert rr.classify(RECORDING_VENDOR, {"artist", "title"}) == "other"


# ---------------------------------------------------------------------------
# read_track / scan_library
# ---------------------------------------------------------------------------

def test_read_track_reads_tags(tmp_path):
    path = make_flac(tmp_path / "a.flac", vendor=TIDAL_VENDOR, seconds=200,
                     upc="123", isrc="ESA1", artist="Ana", title="Hola", album="Uno")
    track = rr.read_track(path)
    assert track.kind == "tidal"
    assert (track.isrc, track.artist, track.title, track.album) == ("ESA1", "Ana", "Hola", "Uno")
    assert track.path == path
    assert abs(track.duration - 200) < 1


def test_read_track_unreadable_is_other(tmp_path):
    path = tmp_path / "x.flac"
    path.write_bytes(b"garbage")
    assert rr.read_track(str(path)).kind == "other"


def test_scan_skips_trash_dir(tmp_path):
    make_flac(tmp_path / "b.flac", musicbrainz_trackid="m")
    make_flac(tmp_path / "a.flac", musicbrainz_trackid="m")
    (tmp_path / "notes.txt").write_text("x")
    trash = tmp_path / "_replaced_recordings"
    trash.mkdir()
    make_flac(trash / "old.flac", musicbrainz_trackid="m")
    tracks = rr.scan_library(str(tmp_path))
    assert [t.path for t in tracks] == [str(tmp_path / "a.flac"), str(tmp_path / "b.flac")]


# ---------------------------------------------------------------------------
# normalize / build_plan
# ---------------------------------------------------------------------------

def rec(path, **kw):
    return rr.Track(path=path, kind="recording", **kw)


def tidal(path, **kw):
    return rr.Track(path=path, kind="tidal", **kw)


def test_normalize_strips_brackets_accents_punctuation():
    assert rr.normalize("Do I Wanna Know? (Live)") == "doiwannaknow"
    assert rr.normalize("Devuélveme") == "devuelveme"


def test_build_plan_isrc_match_is_exact():
    r = rec("r.flac", isrc="US123", artist="A", title="X")
    t = tidal("t.flac", isrc="US123", artist="B", title="Y")
    plan = rr.build_plan([r, t])
    assert plan.exact == [rr.Match(r, t, "isrc")]
    assert plan.by_name == [] and plan.no_copy == []


def test_build_plan_isrc_case_insensitive():
    r = rec("r.flac", isrc="us123")
    t = tidal("t.flac", isrc="US123")
    assert rr.build_plan([r, t]).exact == [rr.Match(r, t, "isrc")]


def test_build_plan_name_match_when_no_isrc():
    r = rec("r.flac", artist="Arctic Monkeys & Co", title="Do I Wanna Know? (Live)")
    t = tidal("t.flac", artist="Arctic Monkeys", title="Do I Wanna Know?")
    assert rr.build_plan([r, t]).by_name == [rr.Match(r, t, "name")]


def test_build_plan_name_falls_back_when_isrc_unmatched():
    r = rec("r.flac", isrc="AAA", artist="A", title="X")
    t = tidal("t.flac", isrc="BBB", artist="A", title="X")
    assert rr.build_plan([r, t]).by_name == [rr.Match(r, t, "name")]


def test_build_plan_name_prefers_closest_duration():
    r = rec("r.flac", artist="A", title="X", duration=200.0)
    far = tidal("a.flac", artist="A", title="X", duration=260.0)
    near = tidal("b.flac", artist="A", title="X", duration=201.0)
    assert rr.build_plan([r, far, near]).by_name[0].tidal is near


def test_build_plan_duplicate_isrc_picks_first_sorted_path():
    r = rec("r.flac", isrc="US1")
    t1 = tidal("a/t.flac", isrc="US1")
    t2 = tidal("b/t.flac", isrc="US1")
    assert rr.build_plan([r, t2, t1]).exact[0].tidal is t1


def test_build_plan_unmatched_goes_to_no_copy():
    r = rec("r.flac", artist="A", title="X")
    t = tidal("t.flac", artist="A", title="Other")
    assert rr.build_plan([r, t]).no_copy == [r]


def test_build_plan_collects_uncertain():
    u = rr.Track(path="u.flac", kind="uncertain")
    o = rr.Track(path="o.flac", kind="other")
    plan = rr.build_plan([u, o])
    assert plan.uncertain == [u] and plan.no_copy == []


def test_normalize_keeps_cjk():
    assert rr.normalize("晴天") == "晴天"


def test_build_plan_empty_title_never_name_matches():
    r = rec("r.flac", artist="A", title="")
    t = tidal("t.flac", artist="A", title="")
    assert rr.build_plan([r, t]).no_copy == [r]


def test_build_plan_different_cjk_titles_do_not_match():
    r = rec("r.flac", artist="周杰倫", title="晴天")
    t = tidal("t.flac", artist="周杰倫", title="七里香")
    assert rr.build_plan([r, t]).no_copy == [r]


# ---------------------------------------------------------------------------
# playlists
# ---------------------------------------------------------------------------

def test_rewrite_replaces_moved_entry_with_relative_tidal_path():
    pdir = "/lib/Hmm Playlist"
    moved = {"/lib/Hmm Playlist/12 - Limón y Sal.flac": "/lib/Jesse & Joy/Album/03. Limón y Sal.flac"}
    text = "#EXTM3U\n12 - Limón y Sal.flac\n"
    new, n = rr.rewrite_playlist(text, pdir, moved)
    assert n == 1
    assert new == "#EXTM3U\n../Jesse & Joy/Album/03. Limón y Sal.flac\n"


def test_rewrite_handles_parent_relative_entries():
    moved = {"/lib/A/B/x.flac": "/lib/T/Alb/x.flac"}
    new, n = rr.rewrite_playlist("../A/B/x.flac\n", "/lib/Playlists", moved)
    assert (new, n) == ("../T/Alb/x.flac\n", 1)


def test_rewrite_matches_nfd_vs_nfc():
    nfd = unicodedata.normalize("NFD", "/lib/Devuélveme/x.flac")
    moved = {nfd: "/lib/T/y.flac"}
    nfc_line = unicodedata.normalize("NFC", "../Devuélveme/x.flac")
    new, n = rr.rewrite_playlist(nfc_line + "\n", "/lib/P", moved)
    assert (new, n) == ("../T/y.flac\n", 1)


def test_rewrite_preserves_crlf_bom_and_extinf():
    moved = {"/lib/A/x.flac": "/lib/T/x.flac"}
    text = "﻿#EXTM3U\r\n#EXTINF:194, A - x\r\n../A/x.flac\r\n"
    new, n = rr.rewrite_playlist(text, "/lib/P", moved)
    assert n == 1
    assert new == "﻿#EXTM3U\r\n#EXTINF:194, A - x\r\n../T/x.flac\r\n"


def test_rewrite_handles_bom_on_first_entry():
    moved = {"/lib/A/x.flac": "/lib/T/x.flac"}
    new, n = rr.rewrite_playlist("﻿../A/x.flac\r\n", "/lib/P", moved)
    assert (new, n) == ("﻿../T/x.flac\r\n", 1)


def test_rewrite_leaves_unrelated_entries():
    moved = {"/lib/A/x.flac": "/lib/T/x.flac"}
    text = "#EXTM3U\n\n../A/other.flac\n"
    assert rr.rewrite_playlist(text, "/lib/P", moved) == (text, 0)


def test_dead_entries_lists_missing_files(tmp_path):
    (tmp_path / "here.flac").write_bytes(b"")
    text = "#EXTM3U\nhere.flac\r\ngone.flac\r\n\n"
    assert rr.dead_entries(text, str(tmp_path)) == ["gone.flac"]


def test_find_playlists_sorted_and_skips_trash(tmp_path):
    for rel in ["b/z.m3u", "a/y.m3u8", "a/n.txt", f"{rr.TRASH_DIR}/old.m3u"]:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")
    found = rr.find_playlists(str(tmp_path))
    assert found == [str(tmp_path / "a/y.m3u8"), str(tmp_path / "b/z.m3u")]
