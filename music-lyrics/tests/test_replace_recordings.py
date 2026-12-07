import pytest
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
