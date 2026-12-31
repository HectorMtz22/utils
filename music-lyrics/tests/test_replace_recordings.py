import pytest
import struct
import time
import shutil
import signal
import os
import re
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


def test_build_plan_name_falls_back_when_tidal_has_no_isrc():
    r = rec("r.flac", isrc="AAA", artist="A", title="X")
    t = tidal("t.flac", artist="A", title="X")
    assert rr.build_plan([r, t]).by_name == [rr.Match(r, t, "name")]


def test_build_plan_different_isrcs_never_name_match():
    r = rec("r.flac", isrc="AAA", artist="A", title="Song (Live)")
    t = tidal("t.flac", isrc="BBB", artist="A", title="Song")
    plan = rr.build_plan([r, t])
    assert plan.by_name == [] and plan.no_copy == [r]


def test_build_plan_name_match_skips_tidal_with_conflicting_isrc():
    r = rec("r.flac", isrc="AAA", artist="A", title="X", duration=60.0)
    conflicting = tidal("t1.flac", isrc="BBB", artist="A", title="X", duration=60.0)
    unknown = tidal("t2.flac", artist="A", title="X", duration=90.0)
    assert rr.build_plan([r, conflicting, unknown]).by_name == [rr.Match(r, unknown, "name")]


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


# ---------------------------------------------------------------------------
# Task 4: trash, confirm, report, main
# ---------------------------------------------------------------------------

def _rec(path, title="Song", album="Alb", isrc="", duration=60.0):
    return rr.Track(str(path), "recording", isrc, "Artist", title, album, duration)


def _tidal(path, title="Song", album="Alb", isrc="", duration=60.0):
    return rr.Track(str(path), "tidal", isrc, "Artist", title, album, duration)


def _answers(*replies):
    it = iter(replies)
    return lambda prompt="": next(it)


def _match(root, folder, name, how="isrc"):
    return rr.Match(_rec(root / folder / name), _tidal(root / "Tidal" / name), how)


def test_move_to_trash_moves_audio_and_lrc(tmp_path):
    song = tmp_path / "Rec" / "a.flac"
    song.parent.mkdir()
    song.write_bytes(b"x")
    (tmp_path / "Rec" / "a.lrc").write_text("lyrics")
    new = rr.move_to_trash(str(song), str(tmp_path))
    assert new == str(tmp_path / rr.TRASH_DIR / "Rec" / "a.flac")
    assert not song.exists() and not (tmp_path / "Rec" / "a.lrc").exists()
    assert (tmp_path / rr.TRASH_DIR / "Rec" / "a.lrc").read_text() == "lyrics"


def test_confirm_folder_prompt_yes_approves_all_in_folder(tmp_path):
    plan = rr.Plan(exact=[_match(tmp_path, "Rec", "a.flac"), _match(tmp_path, "Rec", "b.flac")])
    approved, declined = rr.confirm(plan, ask=_answers("y"))
    assert len(approved) == 2 and declined == []


def test_confirm_name_match_no_declines(tmp_path):
    plan = rr.Plan(by_name=[_match(tmp_path, "Rec", "a.flac", "name")])
    approved, declined = rr.confirm(plan, ask=_answers("n"))
    assert approved == [] and len(declined) == 1


def test_confirm_reasks_on_invalid_answer(tmp_path):
    plan = rr.Plan(by_name=[_match(tmp_path, "Rec", "a.flac", "name")])
    approved, _ = rr.confirm(plan, ask=_answers("", "maybe", "y"))
    assert len(approved) == 1


def test_confirm_all_approves_rest(tmp_path):
    plan = rr.Plan(
        exact=[_match(tmp_path, "Rec1", "a.flac"), _match(tmp_path, "Rec2", "b.flac"),
               _match(tmp_path, "Rec3", "c.flac")],
        by_name=[_match(tmp_path, "Rec4", "d.flac", "name")],
    )
    approved, declined = rr.confirm(plan, ask=_answers("n", "a", "n"))
    assert [m.recording.path for m in approved] == [
        str(tmp_path / "Rec2" / "b.flac"), str(tmp_path / "Rec3" / "c.flac")]
    assert len(declined) == 2


def test_confirm_all_in_exact_section_still_asks_name_matches(tmp_path):
    plan = rr.Plan(
        exact=[_match(tmp_path, "Rec1", "a.flac"), _match(tmp_path, "Rec2", "b.flac")],
        by_name=[_match(tmp_path, "Rec3", "c.flac", "name"), _match(tmp_path, "Rec4", "d.flac", "name")],
    )
    asked = []
    replies = iter(["a", "n", "a"])

    def ask(prompt=""):
        asked.append(prompt)
        return next(replies)

    approved, declined = rr.confirm(plan, ask=ask)
    assert len(asked) == 3  # exact "a", first name match "n", second name match "a"
    assert [m.how for m in approved] == ["isrc", "isrc", "name"]
    assert [m.recording.path for m in declined] == [str(tmp_path / "Rec3" / "c.flac")]


def test_confirm_quit_declines_rest(tmp_path):
    plan = rr.Plan(
        exact=[_match(tmp_path, "Rec1", "a.flac"), _match(tmp_path, "Rec2", "b.flac")],
        by_name=[_match(tmp_path, "Rec3", "c.flac", "name")],
    )
    approved, declined = rr.confirm(plan, ask=_answers("y", "q"))
    assert len(approved) == 1 and len(declined) == 2


def test_render_report_sections_and_partial_album(tmp_path):
    (tmp_path / "Full").mkdir()
    (tmp_path / "Part").mkdir()
    (tmp_path / "Part" / "other.flac").write_bytes(b"x")
    m1, m2 = _match(tmp_path, "Full", "a.flac"), _match(tmp_path, "Part", "b.flac")
    left = _rec(tmp_path / "Left" / "c.flac")
    plan = rr.Plan(exact=[m1, m2], no_copy=[left])
    report = rr.render_report(
        [m1, m2], [], plan, {str(tmp_path / "x.m3u"): 2},
        {"x.m3u": ["gone.flac"]}, str(tmp_path), applied=True)
    for heading in ("Summary", "Erased songs", "Albums affected", "Playlists updated",
                    "Kept — no Tidal copy", "Kept — uncertain", "Kept — declined",
                    "Already broken playlist entries"):
        assert f"## {heading}" in report
    assert "Full" in report and "fully" in report and "partially" in report
    assert "Left/c.flac" in report and "gone.flac" in report
    assert str(tmp_path) not in report


def _library(tmp_path):
    root = tmp_path / "lib"
    (root / "Rec").mkdir(parents=True)
    (root / "Tidal").mkdir()
    rec = make_flac(root / "Rec" / "a.flac", artist="A", title="T", isrc="X1",
                    musicbrainz_trackid="mb")
    make_flac(root / "Tidal" / "a.flac", vendor=TIDAL_VENDOR, artist="A", title="T",
              isrc="X1", upc="u")
    playlist = root / "list.m3u"
    playlist.write_text("Rec/a.flac\n", encoding="utf-8")
    return root, rec, playlist


def test_main_preview_changes_nothing(tmp_path, capsys):
    root, rec, playlist = _library(tmp_path)
    assert rr.main(["--music-dir", str(root)], ask=_answers()) == 0
    out = capsys.readouterr().out
    assert "--apply" in out and "Nothing changed" in out
    assert os.path.exists(rec) and playlist.read_text() == "Rec/a.flac\n"
    assert not (root / rr.TRASH_DIR).exists()


def test_main_apply_end_to_end(tmp_path, capsys):
    root, rec, playlist = _library(tmp_path)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    trash = root / rr.TRASH_DIR
    assert (trash / "Rec" / "a.flac").exists() and not os.path.exists(rec)
    assert playlist.read_text() == "Tidal/a.flac\n"
    assert (root / "list.m3u.bak").read_text() == "Rec/a.flac\n"
    reports = list(trash.glob("report-*.md"))
    assert len(reports) == 1
    assert str(reports[0]) in capsys.readouterr().out


def test_main_apply_quit_still_writes_report(tmp_path):
    root, rec, playlist = _library(tmp_path)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "q") == 0
    assert os.path.exists(rec) and playlist.read_text() == "Rec/a.flac\n"
    assert len(list((root / rr.TRASH_DIR).glob("report-*.md"))) == 1


def test_main_missing_dir_returns_1(tmp_path, capsys):
    assert rr.main(["--music-dir", str(tmp_path / "nope")]) == 1
    assert "✗ Music folder not found" in capsys.readouterr().out


def test_move_to_trash_refuses_to_overwrite(tmp_path):
    song = tmp_path / "Rec" / "a.flac"
    song.parent.mkdir()
    song.write_bytes(b"new")
    (tmp_path / "Rec" / "a.lrc").write_text("lyrics")
    old = tmp_path / rr.TRASH_DIR / "Rec" / "a.lrc"
    old.parent.mkdir(parents=True)
    old.write_text("old")
    with pytest.raises(FileExistsError):
        rr.move_to_trash(str(song), str(tmp_path))
    assert song.read_bytes() == b"new" and old.read_text() == "old"
    assert not (tmp_path / rr.TRASH_DIR / "Rec" / "a.flac").exists()


def test_main_apply_continues_after_failed_move(tmp_path, capsys):
    root, rec, playlist = _library(tmp_path)
    make_flac(root / "Rec" / "b.flac", artist="A", title="U", isrc="X2", musicbrainz_trackid="mb")
    make_flac(root / "Tidal" / "b.flac", vendor=TIDAL_VENDOR, artist="A", title="U",
              isrc="X2", upc="u")
    playlist.write_text("Rec/a.flac\nRec/b.flac\n", encoding="utf-8")
    blocker = root / rr.TRASH_DIR / "Rec" / "a.flac"
    blocker.parent.mkdir(parents=True)
    blocker.write_text("old")
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert os.path.exists(rec) and not (root / "Rec" / "b.flac").exists()
    assert playlist.read_text() == "Rec/a.flac\nTidal/b.flac\n"
    assert "✗ Could not move Rec/a.flac" in capsys.readouterr().out
    report = next(blocker.parent.parent.glob("report-*.md")).read_text()
    assert "## Kept — could not move\n- Rec/a.flac:" in report


def test_main_preview_reports_playlist_changes(tmp_path, capsys):
    root, rec, playlist = _library(tmp_path)
    rr.main(["--music-dir", str(root)])
    out = capsys.readouterr().out
    assert "list.m3u: 1 line(s)" in out
    assert playlist.read_text() == "Rec/a.flac\n" and not (root / "list.m3u.bak").exists()


def test_main_apply_ctrl_c_mid_move_still_fixes_playlists_and_reports(tmp_path, capsys, monkeypatch):
    root, rec, playlist = _library(tmp_path)
    make_flac(root / "Rec" / "b.flac", artist="A", title="U", isrc="X2", musicbrainz_trackid="mb")
    make_flac(root / "Tidal" / "b.flac", vendor=TIDAL_VENDOR, artist="A", title="U",
              isrc="X2", upc="u")
    playlist.write_text("Rec/a.flac\nRec/b.flac\n", encoding="utf-8")
    real = rr.move_to_trash
    calls = []

    def flaky(path, root_):
        calls.append(path)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(path, root_)

    monkeypatch.setattr(rr, "move_to_trash", flaky)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert not os.path.exists(rec) and (root / "Rec" / "b.flac").exists()
    assert playlist.read_text() == "Tidal/a.flac\nRec/b.flac\n"
    out = capsys.readouterr().out
    assert "⚠ Stopped by user — finishing up with the 1 files already moved" in out
    report = next((root / rr.TRASH_DIR).glob("report-*.md")).read_text()
    assert "## Kept — declined\n(none)" in report
    assert "## Kept — not reached (stopped)\n- Rec/b.flac" in report
    assert "1 not reached" in out and "kept 0 you declined" in out


@pytest.mark.parametrize("exc", [KeyboardInterrupt, EOFError])
def test_main_apply_cancel_at_prompt_changes_nothing(tmp_path, capsys, exc):
    root, rec, playlist = _library(tmp_path)

    def ask(prompt=""):
        raise exc

    assert rr.main(["--apply", "--music-dir", str(root)], ask=ask) == 1
    assert "Cancelled — nothing changed." in capsys.readouterr().out
    assert os.path.exists(rec) and not (root / rr.TRASH_DIR).exists()


def test_main_apply_report_name_has_seconds(tmp_path):
    root, _, _ = _library(tmp_path)
    rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y")
    name = next((root / rr.TRASH_DIR).glob("report-*.md")).name
    assert re.fullmatch(r"report-\d{4}-\d\d-\d\d-\d{6}\.md", name)


def test_main_apply_final_summary_suggests_fetching_lyrics(tmp_path, capsys):
    root, _, _ = _library(tmp_path)
    rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y")
    assert "lyrics_on_nas.py" in capsys.readouterr().out


def test_main_preview_singular_recording(tmp_path, capsys):
    root, _, _ = _library(tmp_path)
    rr.main(["--music-dir", str(root)])
    out = capsys.readouterr().out
    assert "1 recording found" in out and "replace 1 recording." in out


# ---------------------------------------------------------------------------
# --all-recordings: exact ISRC matches are replaced, every other recording is removed
# ---------------------------------------------------------------------------

def test_build_plan_all_recordings_replaces_isrc_matches_and_removes_the_rest():
    rec = _rec("/m/Rec/a.flac", isrc="X1")
    same_name = _rec("/m/Rec/b.flac", title="Named")
    lone = _rec("/m/Rec/c.flac", title="Other")
    tidal = _tidal("/m/Tidal/a.flac", isrc="X1")
    named_tidal = _tidal("/m/Tidal/b.flac", title="Named")
    plan = rr.build_plan([rec, same_name, lone, tidal, named_tidal], all_recordings=True)
    assert plan.all_recordings
    assert [(m.recording, m.tidal) for m in plan.exact] == [(rec, tidal)]
    assert [(m.recording, m.tidal, m.how) for m in plan.remove] == [
        (same_name, None, "remove"), (lone, None, "remove")]
    assert plan.by_name == [] and plan.no_copy == []


def test_build_plan_default_removes_nothing():
    plan = rr.build_plan([_rec("/m/Rec/b.flac")])
    assert not plan.all_recordings and plan.remove == [] and len(plan.no_copy) == 1


def test_confirm_remove_asks_per_folder(tmp_path):
    plan = rr.Plan(remove=[rr.Match(_rec(tmp_path / "A" / "a.flac"), None, "remove"),
                           rr.Match(_rec(tmp_path / "A" / "b.flac"), None, "remove"),
                           rr.Match(_rec(tmp_path / "B" / "c.flac"), None, "remove")])
    approved, declined = rr.confirm(plan, ask=_answers("y", "n"))
    assert len(approved) == 2 and len(declined) == 1


def test_confirm_all_in_exact_section_still_asks_removals(tmp_path):
    plan = rr.Plan(exact=[_match(tmp_path, "Rec", "a.flac")],
                   remove=[rr.Match(_rec(tmp_path / "Rec" / "b.flac"), None, "remove")])
    approved, declined = rr.confirm(plan, ask=_answers("a", "n"))
    assert [m.how for m in approved] == ["isrc"] and [m.how for m in declined] == ["remove"]


def test_broken_by_removal_counts_entries_per_playlist(tmp_path):
    (tmp_path / "a.m3u").write_text("#EXTM3U\nRec/b.flac\nRec/c.flac\n", encoding="utf-8")
    (tmp_path / "b.m3u").write_text("Rec/c.flac\n", encoding="utf-8")
    (tmp_path / "c.m3u").write_text("#EXTM3U\nRec/b.flac\nRec/b.flac\n", encoding="utf-8")
    playlists = [str(tmp_path / n) for n in ("a.m3u", "b.m3u", "c.m3u", "gone.m3u")]
    refs, emptied = rr.broken_by_removal(playlists, [str(tmp_path / "Rec" / "b.flac")])
    assert refs == {str(tmp_path / "a.m3u"): 1}  # gone.m3u can't be read: skipped, no crash
    assert emptied == {str(tmp_path / "c.m3u"): 2}


def _mixed_library(tmp_path):
    root, rec, playlist = _library(tmp_path)
    solo = make_flac(root / "Rec" / "b.flac", artist="B", title="Solo", musicbrainz_trackid="mb2")
    solo_list = root / "solo.m3u"  # only removed songs: gets deleted
    solo_list.write_text("#EXTM3U\nRec/b.flac\n", encoding="utf-8")
    mix_list = root / "mix.m3u"  # one removed, one replaced: kept
    mix_list.write_text("Rec/b.flac\nRec/a.flac\n", encoding="utf-8")
    return root, rec, solo, playlist, solo_list, mix_list


def test_main_all_recordings_preview(tmp_path, capsys):
    root, rec, solo, playlist, solo_list, mix_list = _mixed_library(tmp_path)
    assert rr.main(["--all-recordings", "--music-dir", str(root)], ask=_answers()) == 0
    out = capsys.readouterr().out
    assert "1 with no exact Tidal match (removed)" in out
    assert "name matches" not in out
    assert "# Replace and remove recordings report" in out
    assert "- Would replace: 1\n- Would remove: 1\n" in out
    assert "## Playlists with removed songs\n- mix.m3u: 1 line(s)\n" in out
    assert "## Playlists to delete (only removed songs)\n- solo.m3u\n" in out
    assert "--apply to replace 1 and remove 1 recording(s)." in out
    assert os.path.exists(rec) and os.path.exists(solo) and solo_list.exists()
    assert not (root / rr.TRASH_DIR).exists()


def test_main_all_recordings_apply_repoints_matches_and_removes_the_rest(tmp_path, capsys):
    root, rec, solo, playlist, solo_list, mix_list = _mixed_library(tmp_path)
    args = ["--all-recordings", "--apply", "--music-dir", str(root)]
    assert rr.main(args, ask=lambda p="": "y") == 0
    trash = root / rr.TRASH_DIR
    assert (trash / "Rec" / "a.flac").exists() and (trash / "Rec" / "b.flac").exists()
    assert playlist.read_text() == "Tidal/a.flac\n"
    assert mix_list.read_text() == "Rec/b.flac\nTidal/a.flac\n"
    assert not solo_list.exists() and not (root / "solo.m3u.bak").exists()
    assert (trash / "solo.m3u").read_text() == "#EXTM3U\nRec/b.flac\n"
    report = next(trash.glob("report-*.md")).read_text()
    assert "- Replaced: 1\n- Removed: 1\n" in report
    assert "Rec/b.flac (removed, no exact Tidal match)" in report
    assert "## Playlists with removed songs\n- mix.m3u: 1 line(s)\n" in report
    assert "## Playlists deleted (only removed songs)\n- solo.m3u\n" in report
    out = capsys.readouterr().out
    assert "✓ Replaced 1, removed 1," in out and "deleted 1 playlist(s)" in out
    assert "1 playlist(s) now point at removed songs" in out


def test_main_all_recordings_only_removals_no_bak_or_lyrics_hint(tmp_path, capsys):
    root = tmp_path / "lib"
    (root / "Rec").mkdir(parents=True)
    make_flac(root / "Rec" / "b.flac", artist="B", title="Solo", musicbrainz_trackid="mb2")
    args = ["--all-recordings", "--apply", "--music-dir", str(root)]
    assert rr.main(args, ask=lambda p="": "y") == 0
    out = capsys.readouterr().out
    assert "✓ Replaced 0, removed 1," in out
    assert ".bak" not in out and "lyrics_on_nas" not in out


def test_main_all_recordings_empty_library_keeps_remove_wording(tmp_path, capsys):
    assert rr.main(["--all-recordings", "--music-dir", str(tmp_path)], ask=_answers()) == 0
    out = capsys.readouterr().out
    assert "0 with no exact Tidal match (removed)" in out
    assert "--apply to replace 0 and remove 0 recording(s)." in out


def test_main_default_apply_still_mentions_bak_and_lyrics(tmp_path, capsys):
    root, rec, playlist = _library(tmp_path)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    out = capsys.readouterr().out
    assert "✓ Replaced 1" in out and ".bak" in out and "lyrics_on_nas" in out


def test_confirm_exact_help_mentions_removals_only_when_there_are_some(tmp_path):
    prompts = []
    ask = lambda prompt="": prompts.append(prompt) or "y"
    removal = rr.Match(_rec(tmp_path / "Rec" / "b.flac"), None, "remove")
    rr.confirm(rr.Plan(exact=[_match(tmp_path, "Rec", "a.flac")], remove=[removal]), ask=ask)
    rr.confirm(rr.Plan(exact=[_match(tmp_path, "Rec", "a.flac")]), ask=ask)
    assert "folders to remove are still asked" in prompts[0] and "name" not in prompts[0]
    assert "folders to remove" not in prompts[2]


def test_render_report_all_recordings_hides_kept_no_copy(tmp_path):
    plan = rr.Plan(all_recordings=True)
    report = rr.render_report([], [], plan, {}, {}, str(tmp_path), applied=False)
    assert "no Tidal copy" not in report
    default = rr.render_report([], [], rr.Plan(), {}, {}, str(tmp_path), applied=False)
    assert "- Kept, no Tidal copy: 0" in default and "## Kept — no Tidal copy" in default


def test_main_all_recordings_removes_name_match_without_asking(tmp_path):
    root = tmp_path / "lib"
    (root / "Rec").mkdir(parents=True)
    (root / "Tidal").mkdir()
    make_flac(root / "Rec" / "a.flac", artist="A", title="T", musicbrainz_trackid="mb")
    make_flac(root / "Tidal" / "a.flac", vendor=TIDAL_VENDOR, artist="A", title="T", upc="u")
    prompts = []
    ask = lambda prompt="": prompts.append(prompt) or "y"
    assert rr.main(["--all-recordings", "--apply", "--music-dir", str(root)], ask=ask) == 0
    assert len(prompts) == 1 and "name" not in prompts[0]
    assert (root / rr.TRASH_DIR / "Rec" / "a.flac").exists()


def test_move_to_trash_without_lrc_leaves_sibling(tmp_path):
    (tmp_path / "x.m3u").write_text("a.flac\n")
    (tmp_path / "x.lrc").write_text("unrelated")
    rr.move_to_trash(str(tmp_path / "x.m3u"), str(tmp_path), with_lrc=False)
    assert (tmp_path / rr.TRASH_DIR / "x.m3u").exists() and (tmp_path / "x.lrc").exists()


def test_main_default_mode_never_deletes_playlists(tmp_path):
    root, rec, playlist = _library(tmp_path)
    (root / "Rec" / "b.flac").write_bytes(b"")  # unreadable: kind other, untouched
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert playlist.exists()


# ---------------------------------------------------------------------------
# Ctrl-C at any point in the move loop is handled
# ---------------------------------------------------------------------------

def test_main_apply_ctrl_c_right_after_a_move_counts_it_as_moved(tmp_path, capsys, monkeypatch):
    root, rec, playlist = _library(tmp_path)
    real = rr.move_to_trash

    def interrupted_after(path, root_, **kw):
        real(path, root_, **kw)
        raise KeyboardInterrupt  # file already moved, but _move_all never saw it return

    monkeypatch.setattr(rr, "move_to_trash", interrupted_after)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert not os.path.exists(rec)
    assert playlist.read_text() == "Tidal/a.flac\n"
    report = next((root / rr.TRASH_DIR).glob("report-*.md")).read_text()
    assert "- Replaced: 1\n" in report and "## Kept — declined\n(none)" in report


def test_main_apply_ctrl_c_between_moves_still_finishes(tmp_path, capsys, monkeypatch):
    root, rec, playlist = _library(tmp_path)
    make_flac(root / "Rec" / "b.flac", artist="A", title="U", isrc="X2", musicbrainz_trackid="mb")
    make_flac(root / "Tidal" / "b.flac", vendor=TIDAL_VENDOR, artist="A", title="U",
              isrc="X2", upc="u")
    playlist.write_text("Rec/a.flac\nRec/b.flac\n", encoding="utf-8")
    real_print = print

    def print_then_stop(*args, **kw):
        real_print(*args, **kw)
        if args and str(args[0]).startswith("  ✓ "):
            raise KeyboardInterrupt  # Ctrl-C lands on the progress line, outside the move

    monkeypatch.setattr("builtins.print", print_then_stop)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert not os.path.exists(rec) and (root / "Rec" / "b.flac").exists()
    assert playlist.read_text() == "Tidal/a.flac\nRec/b.flac\n"
    report = next((root / rr.TRASH_DIR).glob("report-*.md")).read_text()
    assert "- Replaced: 1\n" in report and "## Kept — not reached (stopped)\n- Rec/b.flac" in report


@pytest.mark.parametrize("exc", [PermissionError, KeyboardInterrupt])
def test_move_to_trash_puts_audio_back_if_lrc_move_fails(tmp_path, monkeypatch, exc):
    song = tmp_path / "Rec" / "a.flac"
    song.parent.mkdir()
    song.write_bytes(b"x")
    (tmp_path / "Rec" / "a.lrc").write_text("lyrics")
    real = rr.shutil.move

    def flaky(src, dst):
        if src.endswith(".lrc"):
            raise exc
        return real(src, dst)

    monkeypatch.setattr(rr.shutil, "move", flaky)
    with pytest.raises(exc):
        rr.move_to_trash(str(song), str(tmp_path))
    assert song.read_bytes() == b"x"
    assert not (tmp_path / rr.TRASH_DIR / "Rec" / "a.flac").exists()


def test_main_apply_unwritable_playlist_still_fixes_others_and_reports(tmp_path, capsys):
    root, rec, playlist = _library(tmp_path)
    locked = root / "a-locked.m3u"
    locked.write_text("Rec/a.flac\n", encoding="utf-8")
    locked.chmod(0o444)
    try:
        assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    finally:
        locked.chmod(0o644)
    assert playlist.read_text() == "Tidal/a.flac\n"
    report = next((root / rr.TRASH_DIR).glob("report-*.md")).read_text()
    assert "## Playlists not updated\n- a-locked.m3u:" in report
    assert "- Rec/a.flac -> Tidal/a.flac" in report


def test_main_apply_ctrl_c_while_fixing_playlists_still_reports(tmp_path, monkeypatch):
    root, rec, playlist = _library(tmp_path)

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(rr, "rewrite_playlist", interrupted)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    report = next((root / rr.TRASH_DIR).glob("report-*.md")).read_text()
    assert "- Rec/a.flac -> Tidal/a.flac" in report
    assert "## Playlists not updated\n- list.m3u: stopped by user" in report


def test_main_apply_second_run_backs_up_current_playlist(tmp_path):
    root, rec, playlist = _library(tmp_path)
    (root / "list.m3u.bak").write_text("stale\n", encoding="utf-8")
    playlist.write_text("Mine.flac\nRec/a.flac\n", encoding="utf-8")
    rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y")
    assert (root / "list.m3u.bak").read_text() == "Mine.flac\nRec/a.flac\n"


def _cp1252_playlist(root):
    playlist = root / "list.m3u"
    playlist.write_bytes("#EXTINF:1,Beyoncé\nRec/a.flac\n".encode("cp1252"))
    return playlist


def test_main_preview_reads_legacy_cp1252_playlist(tmp_path, capsys):
    root, rec, _ = _library(tmp_path)
    _cp1252_playlist(root)
    assert rr.main(["--music-dir", str(root)], ask=_answers()) == 0
    assert "- list.m3u: 1 line(s)" in capsys.readouterr().out


def test_main_apply_rewrites_legacy_playlist_in_its_own_encoding(tmp_path):
    root, rec, _ = _library(tmp_path)
    playlist = _cp1252_playlist(root)
    original = playlist.read_bytes()
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert playlist.read_bytes() == "#EXTINF:1,Beyoncé\nTidal/a.flac\n".encode("cp1252")
    assert (root / "list.m3u.bak").read_bytes() == original


def test_read_playlist_falls_back_to_latin1_for_bytes_cp1252_lacks():
    raw = b"Caf\x81.flac\n"  # 0x81 is undefined in cp1252
    assert rr.decode_playlist(raw) == (raw.decode("latin-1"), "latin-1")


def test_read_playlist_prefers_utf8():
    assert rr.decode_playlist("Beyoncé\n".encode("utf-8")) == ("Beyoncé\n", "utf-8")


def test_main_apply_keeps_legacy_playlist_intact_if_new_path_needs_other_encoding(tmp_path):
    root, rec, _ = _library(tmp_path)
    os.rename(root / "Tidal" / "a.flac", root / "Tidal" / "日本.flac")
    playlist = _cp1252_playlist(root)
    original = playlist.read_bytes()
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert playlist.read_bytes() == original
    report = next((root / rr.TRASH_DIR).glob("report-*.md")).read_text()
    assert "## Playlists not updated\n- list.m3u:" in report


# ---------------------------------------------------------------------------
# Real Ctrl-C (SIGINT) during --apply: noted, acted on between steps
# ---------------------------------------------------------------------------

def _ctrl_c():
    os.kill(os.getpid(), signal.SIGINT)


def _two_song_library(tmp_path):
    root, rec, playlist = _library(tmp_path)
    (root / "Rec" / "a.lrc").write_text("lyrics")
    make_flac(root / "Rec" / "b.flac", artist="A", title="U", isrc="X2", musicbrainz_trackid="mb")
    make_flac(root / "Tidal" / "b.flac", vendor=TIDAL_VENDOR, artist="A", title="U",
              isrc="X2", upc="u")
    playlist.write_text("Rec/a.flac\nRec/b.flac\n", encoding="utf-8")
    return root, rec, playlist


def test_ctrl_c_mid_move_finishes_that_song_then_stops(tmp_path, capsys, monkeypatch):
    root, rec, playlist = _two_song_library(tmp_path)
    real = rr.shutil.move

    def ctrl_c_on_first_audio(src, dst):
        result = real(src, dst)
        if src == rec:
            _ctrl_c()  # between the audio and its .lrc
        return result

    monkeypatch.setattr(rr.shutil, "move", ctrl_c_on_first_audio)
    before = signal.getsignal(signal.SIGINT)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    trash = root / rr.TRASH_DIR
    assert (trash / "Rec" / "a.flac").exists() and (trash / "Rec" / "a.lrc").exists()
    assert (root / "Rec" / "b.flac").exists()
    assert playlist.read_text() == "Tidal/a.flac\nRec/b.flac\n"
    report = next(trash.glob("report-*.md")).read_text()
    assert "## Kept — not reached (stopped)\n- Rec/b.flac" in report
    assert "stopping after the current file" in capsys.readouterr().out
    assert signal.getsignal(signal.SIGINT) is before


def test_ctrl_c_pressed_repeatedly_still_fixes_playlists_and_reports(tmp_path, monkeypatch):
    root, rec, playlist = _two_song_library(tmp_path)
    real = rr.move_to_trash

    def mashing(path, root_, **kw):
        result = real(path, root_, **kw)
        _ctrl_c(); _ctrl_c(); _ctrl_c()
        return result

    monkeypatch.setattr(rr, "move_to_trash", mashing)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert playlist.read_text() == "Tidal/a.flac\nRec/b.flac\n"
    assert list((root / rr.TRASH_DIR).glob("report-*.md"))


def test_ctrl_c_while_fixing_playlists_stops_after_the_current_one(tmp_path, monkeypatch):
    root, rec, playlist = _library(tmp_path)
    second = root / "z.m3u"
    second.write_text("Rec/a.flac\n", encoding="utf-8")
    real = rr._write

    def ctrl_c_mid_playlist(path, text, encoding="utf-8"):
        if path.endswith("list.m3u.bak"):
            _ctrl_c()  # after the backup, before the playlist itself is written
        return real(path, text, encoding)

    monkeypatch.setattr(rr, "_write", ctrl_c_mid_playlist)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert playlist.read_text() == "Tidal/a.flac\n"  # the one in progress is finished
    assert second.read_text() == "Rec/a.flac\n"
    report = next((root / rr.TRASH_DIR).glob("report-*.md")).read_text()
    assert "## Playlists not updated\n- z.m3u: stopped by user" in report


def test_main_all_recordings_playlist_vanishing_before_delete_still_reports(tmp_path, monkeypatch):
    root, rec, solo, playlist, solo_list, mix_list = _mixed_library(tmp_path)
    real = rr.move_to_trash

    def vanished(path, root_, **kw):
        if path.endswith(".m3u"):
            os.remove(path)  # e.g. a sync client removed it
            raise FileNotFoundError(path)
        return real(path, root_, **kw)

    monkeypatch.setattr(rr, "move_to_trash", vanished)
    args = ["--all-recordings", "--apply", "--music-dir", str(root)]
    assert rr.main(args, ask=lambda p="": "y") == 0
    report = next((root / rr.TRASH_DIR).glob("report-*.md")).read_text()
    assert "- solo.m3u: 1 line(s)" in report


def test_main_all_recordings_deleted_playlist_takes_its_bak(tmp_path):
    root, rec, solo, playlist, solo_list, mix_list = _mixed_library(tmp_path)
    (root / "solo.m3u.bak").write_text("older\n", encoding="utf-8")
    args = ["--all-recordings", "--apply", "--music-dir", str(root)]
    assert rr.main(args, ask=lambda p="": "y") == 0
    assert not (root / "solo.m3u.bak").exists()
    assert (root / rr.TRASH_DIR / "solo.m3u.bak").read_text() == "older\n"


# ---------------------------------------------------------------------------
# Navidrome: the trash folder carries a blank .ndignore
# ---------------------------------------------------------------------------

def test_main_apply_creates_blank_ndignore_in_trash(tmp_path):
    root, rec, playlist = _library(tmp_path)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert (root / rr.TRASH_DIR / ".ndignore").read_bytes() == b""  # blank = skip whole folder


def test_main_apply_creates_ndignore_even_when_everything_is_declined(tmp_path):
    root, rec, playlist = _library(tmp_path)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "n") == 0
    assert (root / rr.TRASH_DIR / ".ndignore").exists()


def test_main_apply_keeps_an_existing_ndignore(tmp_path):
    root, rec, playlist = _library(tmp_path)
    (root / rr.TRASH_DIR).mkdir()
    (root / rr.TRASH_DIR / ".ndignore").write_text("*.flac\n")
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert (root / rr.TRASH_DIR / ".ndignore").read_text() == "*.flac\n"


def test_main_apply_undo_hint_says_to_leave_ndignore(tmp_path, capsys):
    root, rec, playlist = _library(tmp_path)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    undo = next(l for l in capsys.readouterr().out.splitlines() if "To undo" in l)
    assert "leave .ndignore and the report" in undo


def test_main_apply_carries_on_if_ndignore_cannot_be_created(tmp_path, capsys, monkeypatch):
    root, rec, playlist = _library(tmp_path)
    real_open = open

    def no_dotfiles(path, *args, **kw):
        if str(path).endswith(".ndignore"):
            raise PermissionError("dotfiles vetoed")
        return real_open(path, *args, **kw)

    monkeypatch.setattr(rr, "open", no_dotfiles, raising=False)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert not os.path.exists(rec) and playlist.read_text() == "Tidal/a.flac\n"
    assert list((root / rr.TRASH_DIR).glob("report-*.md"))
    out = capsys.readouterr().out
    assert "Could not create" in out and "Navidrome may index" in out


@pytest.mark.parametrize("content, warned", [("*.md\n", True), ("", False)])
def test_main_apply_notes_a_kept_non_blank_ndignore(tmp_path, capsys, content, warned):
    root, rec, playlist = _library(tmp_path)
    (root / rr.TRASH_DIR).mkdir()
    (root / rr.TRASH_DIR / ".ndignore").write_text(content)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert ("isn't blank" in capsys.readouterr().out) is warned


def test_ctrl_c_while_preparing_trash_stops_before_any_move(tmp_path, capsys, monkeypatch):
    root, rec, playlist = _library(tmp_path)
    real_open = open

    def ctrl_c_on_ndignore(path, *args, **kw):
        if str(path).endswith(".ndignore"):
            _ctrl_c()
        return real_open(path, *args, **kw)

    monkeypatch.setattr(rr, "open", ctrl_c_on_ndignore, raising=False)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    assert os.path.exists(rec) and playlist.read_text() == "Rec/a.flac\n"
    report = next((root / rr.TRASH_DIR).glob("report-*.md")).read_text()
    assert "## Kept — not reached (stopped)\n- Rec/a.flac" in report
    assert "⚠ Ctrl-C: stopping after the current file" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Speed over SMB: one parallel walk, lean FLAC reads, cheap existence checks
# ---------------------------------------------------------------------------

from mutagen.flac import FLAC, Picture


def _with_cover(path, size=300_000):
    audio = FLAC(path)
    pic = Picture()
    pic.type, pic.mime, pic.data = 3, "image/jpeg", b"\xff" * size
    audio.add_picture(pic)
    audio.save()
    return path


def test_read_track_skips_cover_art(tmp_path, monkeypatch):
    path = _with_cover(make_flac(tmp_path / "a.flac", vendor=TIDAL_VENDOR, seconds=200,
                                 upc="1", isrc="ESA1", artist="Ana", title="Hola", album="Uno"))
    read = []
    real_open = open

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
    track = rr.read_track(path)
    monkeypatch.undo()
    assert (track.kind, track.isrc, track.artist, track.title, track.album) == (
        "tidal", "ESA1", "Ana", "Hola", "Uno")
    assert abs(track.duration - 200) < 1
    assert sum(read) < 10_000  # the 300 KB picture is seeked past, not read


def test_read_track_matches_mutagen_on_recordings_and_tidal(tmp_path):
    rec_path = make_flac(tmp_path / "r.flac", seconds=61, musicbrainz_trackid="m",
                         ISRC="X1", Artist="Ana", title="Uno=Dos")
    tidal = _with_cover(make_flac(tmp_path / "t.flac", vendor=TIDAL_VENDOR, upc="1"))
    for path in (rec_path, tidal):
        audio = FLAC(path)
        track = rr.read_track(path)
        assert track.kind == rr.classify(audio.tags.vendor, {k.lower() for k in audio.keys()})
        assert (track.isrc, track.artist, track.title) == tuple(
            audio.get(k, [""])[0] for k in ("isrc", "artist", "title"))
        assert track.duration == audio.info.length


def test_read_track_falls_back_to_mutagen_for_id3_prefixed_flac(tmp_path):
    path = make_flac(tmp_path / "a.flac", musicbrainz_trackid="m", title="T")
    data = open(path, "rb").read()
    open(path, "wb").write(b"ID3\x03\x00\x00\x00\x00\x00\x00" + data)  # empty ID3v2 header first
    track = rr.read_track(path)
    assert track.kind == "recording" and track.title == "T"


def test_read_track_truncated_metadata_is_other(tmp_path):
    path = tmp_path / "x.flac"
    path.write_bytes(b"fLaC\x00\x00\x00\x22" + b"\x00" * 5)
    assert rr.read_track(str(path)).kind == "other"


def test_walk_library_finds_everything_in_one_pass(tmp_path):
    (tmp_path / "A" / "B").mkdir(parents=True)
    (tmp_path / "A" / "B" / "s.flac").write_bytes(b"")
    (tmp_path / "A" / "cover.jpg").write_bytes(b"")
    (tmp_path / "z.m3u8").write_text("")
    (tmp_path / "A" / rr.TRASH_DIR).mkdir()  # skipped at any depth, like os.walk did
    (tmp_path / "A" / rr.TRASH_DIR / "old.flac").write_bytes(b"")
    lib = rr.walk_library(str(tmp_path))
    assert lib.flacs == [str(tmp_path / "A" / "B" / "s.flac")]
    assert lib.playlists == [str(tmp_path / "z.m3u8")]
    assert str(tmp_path / "A" / "cover.jpg") in lib.files
    assert not any(rr.TRASH_DIR in p for p in lib.files)


class _VanishedEntry:
    """A listed entry deleted before it could be stat'ed (some network mounts stat here)."""
    def __init__(self, entry):
        self._entry = entry

    def __getattr__(self, name):
        return getattr(self._entry, name)

    def is_dir(self, follow_symlinks=True):
        raise FileNotFoundError(self._entry.path)

    def is_symlink(self):
        raise FileNotFoundError(self._entry.path)


def test_walk_library_carries_on_when_an_entry_vanishes_mid_scan(tmp_path, monkeypatch):
    (tmp_path / "gone.flac").write_bytes(b"")
    (tmp_path / "kept.flac").write_bytes(b"")
    real = rr._scandir
    monkeypatch.setattr(rr, "_scandir", lambda p: [
        _VanishedEntry(e) if e.name == "gone.flac" else e for e in real(p)])
    lib = rr.walk_library(str(tmp_path))
    assert str(tmp_path / "kept.flac") in lib.flacs


def test_dangling_symlink_is_a_dead_playlist_entry(tmp_path):
    (tmp_path / "real.flac").write_bytes(b"")
    (tmp_path / "alive.flac").symlink_to(tmp_path / "real.flac")
    (tmp_path / "dangling.flac").symlink_to(tmp_path / "missing.flac")
    known = rr.walk_library(str(tmp_path)).files
    dead = rr.dead_entries("alive.flac\ndangling.flac\n", str(tmp_path), known)
    assert dead == ["dangling.flac"]


def test_dead_entries_checks_disk_only_for_entries_not_in_the_listing(tmp_path, monkeypatch):
    (tmp_path / "here.flac").write_bytes(b"")
    known = {str(tmp_path / "here.flac")}
    checked = []
    real = os.path.exists
    monkeypatch.setattr(rr.os.path, "exists", lambda p: checked.append(p) or real(p))
    dead = rr.dead_entries("here.flac\ngone.flac\n", str(tmp_path), known)
    assert dead == ["gone.flac"]
    assert checked == [os.path.join(str(tmp_path), "gone.flac")]


def test_main_lists_the_library_only_once(tmp_path, monkeypatch):
    root, rec, playlist = _library(tmp_path)
    listed = []
    real = rr._scandir
    monkeypatch.setattr(rr, "_scandir", lambda p: listed.append(p) or real(p))
    assert rr.main(["--music-dir", str(root)], ask=_answers()) == 0
    assert listed.count(str(root)) == 1


@pytest.mark.parametrize("comment", [
    struct.pack("<I", 4) + b"Lavf" + struct.pack("<I", 0xFFFFFFFF),          # huge count, no entries
    struct.pack("<I", 4) + b"Lavf" + struct.pack("<I", 1) + struct.pack("<I", 999) + b"a=b",
    struct.pack("<I", 0xFFFF) + b"Lavf",                                     # vendor runs past the end
])
def test_read_track_corrupt_vorbis_comment_is_other_and_fast(tmp_path, comment):
    streaminfo = bytes(10) + ((44100 << 44) | (1 << 41) | (15 << 36) | 44100).to_bytes(8, "big") + bytes(16)
    data = (b"fLaC" + b"\x00" + len(streaminfo).to_bytes(3, "big") + streaminfo
            + b"\x84" + len(comment).to_bytes(3, "big") + comment)
    path = tmp_path / "bad.flac"
    path.write_bytes(data)
    start = time.perf_counter()
    assert rr.read_track(str(path)).kind == "other"
    assert time.perf_counter() - start < 1


# ---------------------------------------------------------------------------
# printable: names and tags are untrusted before they reach the terminal
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "\x1b", "\x00", "\x07", "\r", "\n", "\t", "\x7f",  # Cc: C0, DEL
    "\x9b", "\x85",  # Cc: C1 (U+009B is a CSI)
    "\udcff",  # Cs: lone surrogate (undecodable byte in a name)
    "\u2028", "\u2029",  # Zl, Zp
    "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",  # bidi embeddings and overrides
    "\u2066", "\u2067", "\u2068", "\u2069",  # bidi isolates
])
def test_printable_replaces_dangerous_characters(bad):
    assert rr.printable(f"a{bad}b") == "a?b"


@pytest.mark.parametrize("fine", [
    "Café", "Cafe\u0301",  # accents, NFC and NFD
    "東京 ラブソング", "a\u3000b",  # CJK, ideographic space
    "👨\u200d👩\u200d👧 🎵", "❤\ufe0f",  # ZWJ emoji, variation selector
])
def test_printable_keeps_text_people_use(fine):
    assert rr.printable(fine) == fine


def test_printable_takes_any_object():
    assert rr.printable(FileNotFoundError("a\x1bb")) == "a?b"


EVIL = "x\x1b[31m\nFORGED.flac"  # an escape sequence and a newline in a name


def _no_escapes(out):
    assert "\x1b" not in out and "\x9b" not in out
    assert not [l for l in out.splitlines() if l.lstrip(" -").startswith("FORGED")]


def _evil_library(tmp_path):
    root, rec, playlist = _library(tmp_path)
    make_flac(root / "Rec" / EVIL, artist="B", title="U", isrc="X2", musicbrainz_trackid="mb")
    make_flac(root / "Tidal" / EVIL, vendor=TIDAL_VENDOR, artist="B", title="U", isrc="X2", upc="u")
    (root / "Rec" / ("e\x1b[2Jv\nFORGED.m3u")).write_text(
        "Rec/missing\x1b[2J\u2028FORGED.flac\n", encoding="utf-8")
    return root


def test_confirm_prompt_text_has_no_control_characters(tmp_path, capsys):
    m = _match(tmp_path, "Rec", EVIL)
    name_match = _match(tmp_path, "Rec2", EVIL, how="name")
    plan = rr.Plan(exact=[m], by_name=[name_match])
    rr.confirm(plan, ask=_answers("y", "y"), root=str(tmp_path))
    out = capsys.readouterr().out
    _no_escapes(out)
    assert "x?[31m?FORGED.flac" in out


def test_main_preview_and_report_have_no_control_characters(tmp_path, capsys):
    root = _evil_library(tmp_path)
    assert rr.main(["--music-dir", str(root)], ask=_answers()) == 0
    out = capsys.readouterr().out
    _no_escapes(out)
    assert "x?[31m?FORGED.flac" in out  # the name is still shown, defanged
    assert "Rec/missing?[2J?FORGED.flac" in out.replace(os.sep, "/")  # entry from playlist content


def test_main_apply_output_and_saved_report_have_no_control_characters(tmp_path, capsys):
    root = _evil_library(tmp_path)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    _no_escapes(capsys.readouterr().out)
    trash = root / rr.TRASH_DIR
    assert (trash / "Rec" / EVIL).exists()  # moved under its real name
    assert not (root / "Rec" / EVIL).exists()
    (report,) = trash.glob("report-*.md")
    text = report.read_text(encoding="utf-8")
    _no_escapes(text)
    assert "x?[31m?FORGED.flac" in text


def test_failure_messages_have_no_control_characters(tmp_path, capsys, monkeypatch):
    root = _evil_library(tmp_path)
    def boom(path, root, with_lrc=True):
        raise OSError(f"no way: {path}")
    monkeypatch.setattr(rr, "move_to_trash", boom)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    _no_escapes(capsys.readouterr().out)
    (report,) = (root / rr.TRASH_DIR).glob("report-*.md")
    _no_escapes(report.read_text(encoding="utf-8"))


@pytest.mark.parametrize("fails_on", [".m3u", ".bak"])
def test_playlist_delete_failures_have_no_control_characters(tmp_path, capsys, monkeypatch, fails_on):
    root, rec, solo, playlist, solo_list, mix_list = _mixed_library(tmp_path)
    evil_list = root / "e\x1b[2J\nFORGED.m3u"  # only removed songs: gets deleted
    evil_list.write_text("Rec/b.flac\n", encoding="utf-8")
    (root / (evil_list.name + ".bak")).write_text("old\n", encoding="utf-8")
    real = rr.move_to_trash

    def move(path, root, with_lrc=True):
        if "FORGED" in path and path.endswith(fails_on):
            raise OSError(f"no way: {path}")
        return real(path, root, with_lrc)

    monkeypatch.setattr(rr, "move_to_trash", move)
    assert rr.main(["--apply", "--all-recordings", "--music-dir", str(root)],
                   ask=lambda p="": "y") == 0
    out = capsys.readouterr().out
    assert "Could not" in out and "e?[2J?FORGED.m3u" in out
    _no_escapes(out)


def test_confirm_remove_prompt_has_no_control_characters(tmp_path, capsys):
    plan = rr.Plan(remove=[_match(tmp_path, "Rec", EVIL, how="remove")], all_recordings=True)
    rr.confirm(plan, ask=_answers("y"), root=str(tmp_path))
    out = capsys.readouterr().out
    _no_escapes(out)
    assert "x?[31m?FORGED.flac" in out


def test_playlist_update_failure_has_no_control_characters(tmp_path, capsys, monkeypatch):
    root = _evil_library(tmp_path)
    (root / "e\x1b[2J\nFORGED.m3u").write_text("Rec/a.flac\n", encoding="utf-8")  # gets rewritten
    real = rr._write

    def write(path, text, encoding="utf-8"):
        if path.endswith(".md"):
            return real(path, text, encoding)
        raise OSError(f"cannot write {path}")

    monkeypatch.setattr(rr, "_write", write)
    assert rr.main(["--apply", "--music-dir", str(root)], ask=lambda p="": "y") == 0
    out = capsys.readouterr().out
    assert "Could not update" in out
    _no_escapes(out)
    (report,) = (root / rr.TRASH_DIR).glob("report-*.md")
    text = report.read_text(encoding="utf-8")
    assert "- e?[2J?FORGED.m3u: cannot write" in text
    _no_escapes(text)
