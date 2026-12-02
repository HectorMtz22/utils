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
