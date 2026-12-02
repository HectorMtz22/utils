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
