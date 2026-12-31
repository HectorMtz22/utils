import os
import unicodedata

import pytest

import playlist_covers as pc
from replace_recordings import Library

COVER = b"\xff\xd8 fake jpeg bytes \xff\xd9"


def make_album(root, name, playlists=("Mix.m3u",), cover="cover.jpg"):
    folder = root / name
    folder.mkdir()
    for playlist in playlists:
        (folder / playlist).write_text("#EXTM3U\n")
    if cover:
        (folder / cover).write_bytes(COVER)
    return folder


def run(root, *args):
    return pc.main(["--music-dir", str(root), *args])


def test_preview_writes_nothing(tmp_path, capsys):
    folder = make_album(tmp_path, "A")
    before = sorted(os.listdir(folder))
    assert run(tmp_path) == 0
    assert sorted(os.listdir(folder)) == before
    out = capsys.readouterr().out
    assert "A/Mix.jpg" in out.replace(os.sep, "/")
    assert "Nothing changed. Run again with --apply" in out


def test_preview_with_nothing_to_copy_does_not_suggest_apply(tmp_path, capsys):
    make_album(tmp_path, "A", cover=None)
    assert run(tmp_path) == 0
    out = capsys.readouterr().out
    assert "Nothing to copy." in out
    assert "--apply" not in out


def test_apply_copies_identical_bytes(tmp_path):
    folder = make_album(tmp_path, "A")
    assert run(tmp_path, "--apply") == 0
    assert (folder / "Mix.jpg").read_bytes() == COVER
    assert (folder / "cover.jpg").read_bytes() == COVER


def test_existing_image_is_kept(tmp_path, capsys):
    folder = make_album(tmp_path, "A")
    (folder / "Mix.jpg").write_bytes(b"mine")
    assert run(tmp_path, "--apply") == 0
    assert (folder / "Mix.jpg").read_bytes() == b"mine"
    out = capsys.readouterr().out
    assert "1 already has an image (kept)" in out
    assert "A/Mix.m3u" in out.replace(os.sep, "/")


def test_existing_image_matched_ignoring_case_and_accents(tmp_path):
    folder = make_album(tmp_path, "A", playlists=("Café.m3u",))
    (folder / unicodedata.normalize("NFD", "CAFÉ.JPG")).write_bytes(b"mine")
    before = sorted(os.listdir(folder))
    assert run(tmp_path, "--apply") == 0
    assert sorted(os.listdir(folder)) == before


def test_playlist_without_cover_is_reported(tmp_path, capsys):
    folder = make_album(tmp_path, "A", cover=None)
    assert run(tmp_path, "--apply") == 0
    assert not (folder / "Mix.jpg").exists()
    out = capsys.readouterr().out
    assert "1 no cover.jpg in folder" in out
    assert "A/Mix.m3u" in out.replace(os.sep, "/")


def test_cover_name_any_case(tmp_path):
    folder = make_album(tmp_path, "A", cover="Cover.JPG")
    run(tmp_path, "--apply")
    assert (folder / "Mix.jpg").read_bytes() == COVER


def test_m3u8_playlist(tmp_path):
    folder = make_album(tmp_path, "A", playlists=("Mix.m3u8",))
    run(tmp_path, "--apply")
    assert (folder / "Mix.jpg").read_bytes() == COVER


def test_m3u_and_m3u8_share_one_copy(tmp_path, capsys):
    folder = make_album(tmp_path, "A", playlists=("Mix.m3u", "Mix.m3u8"))
    assert run(tmp_path, "--apply") == 0
    assert (folder / "Mix.jpg").read_bytes() == COVER
    assert "1 copied" in capsys.readouterr().out


def test_names_with_dots_spaces_and_accents(tmp_path):
    folder = make_album(tmp_path, "A", playlists=("Vol. 2 - Café.mix.m3u",))
    run(tmp_path, "--apply")
    assert (folder / "Vol. 2 - Café.mix.jpg").read_bytes() == COVER


def test_trash_folder_ignored(tmp_path):
    folder = make_album(tmp_path, "_replaced_recordings")
    run(tmp_path, "--apply")
    assert not (folder / "Mix.jpg").exists()


def test_appledouble_playlist_ignored(tmp_path):
    folder = make_album(tmp_path, "A", playlists=("._Mix.m3u",))
    run(tmp_path, "--apply")
    assert not (folder / "._Mix.jpg").exists()


def test_failed_copy_reported_others_continue(tmp_path, monkeypatch, capsys):
    bad = make_album(tmp_path, "A")
    good = make_album(tmp_path, "B")
    real = pc.shutil.copyfileobj

    def flaky(src, dst, *a):
        if os.path.basename(os.path.dirname(dst.name)) == "A":
            dst.write(b"partial")
            raise OSError("disk full")
        return real(src, dst, *a)

    monkeypatch.setattr(pc.shutil, "copyfileobj", flaky)
    assert run(tmp_path, "--apply") == 1
    assert not (bad / "Mix.jpg").exists()  # no partial image left
    assert (good / "Mix.jpg").read_bytes() == COVER
    out = capsys.readouterr().out
    assert "disk full" in out
    assert "1 failed" in out


def test_image_appearing_after_listing_is_not_overwritten(tmp_path):
    folder = make_album(tmp_path, "A")
    plan = pc.plan_covers(pc.walk_library(str(tmp_path)))
    (folder / "Mix.jpg").write_bytes(b"late")
    copied, existed, failed = pc.copy_covers(plan.to_copy)
    assert (copied, existed, failed) == ([], plan.to_copy, [])
    assert (folder / "Mix.jpg").read_bytes() == b"late"


def test_late_image_is_reported_under_its_playlist(tmp_path, monkeypatch, capsys):
    folder = make_album(tmp_path, "A")
    real = pc.walk_library

    def walk_then_image_appears(root):
        library = real(root)
        (folder / "Mix.jpg").write_bytes(b"late")
        return library

    monkeypatch.setattr(pc, "walk_library", walk_then_image_appears)
    assert run(tmp_path, "--apply") == 0
    out = capsys.readouterr().out.replace(os.sep, "/")
    assert "1 already has an image (kept)\n  A/Mix.m3u\n" in out


def test_missing_music_dir(tmp_path, capsys):
    missing = tmp_path / "nope"
    assert run(missing) == 1
    assert f"✗ Music folder not found: {missing}" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# plan_covers (hand-built listings, so they don't depend on the filesystem)
# ---------------------------------------------------------------------------

def listing(*paths, playlists=()):
    return Library(flacs=[], playlists=list(playlists), files=set(), paths=sorted(paths))


def test_plan_sorts_each_playlist_into_one_group(tmp_path):
    make_album(tmp_path, "A")
    b = make_album(tmp_path, "B")
    (b / "Mix.jpg").write_bytes(b"mine")
    make_album(tmp_path, "C", cover=None)
    plan = pc.plan_covers(pc.walk_library(str(tmp_path)))
    assert plan.to_copy == [tuple(str(tmp_path / "A" / n) for n in ("cover.jpg", "Mix.jpg", "Mix.m3u"))]
    assert plan.has_image == [str(tmp_path / "B" / "Mix.m3u")]
    assert plan.no_cover == [str(tmp_path / "C" / "Mix.m3u")]


def test_plan_matches_existing_image_ignoring_case():
    lib = listing("/m/MIX.JPG", "/m/cover.jpg", "/m/Mix.m3u", playlists=["/m/Mix.m3u"])
    plan = pc.plan_covers(lib)
    assert (plan.to_copy, plan.has_image) == ([], ["/m/Mix.m3u"])


def test_plan_matches_existing_image_ignoring_accent_encoding():
    nfc, nfd = "Caf\u00e9", "Cafe\u0301"
    lib = listing(f"/m/{nfd}.jpg", "/m/cover.jpg", f"/m/{nfc}.m3u", playlists=[f"/m/{nfc}.m3u"])
    plan = pc.plan_covers(lib)
    assert (plan.to_copy, plan.has_image) == ([], [f"/m/{nfc}.m3u"])


def test_plan_m3u_and_m3u8_share_one_entry():
    lib = listing("/m/cover.jpg", "/m/Mix.m3u", "/m/Mix.m3u8", playlists=["/m/Mix.m3u", "/m/Mix.m3u8"])
    assert pc.plan_covers(lib).to_copy == [("/m/cover.jpg", "/m/Mix.jpg", "/m/Mix.m3u")]


def test_plan_prefers_exact_cover_name_listed_after_another_case():
    lib = listing("/m/COVER.JPG", "/m/Mix.m3u", "/m/cover.jpg", playlists=["/m/Mix.m3u"])
    assert pc.plan_covers(lib).to_copy == [("/m/cover.jpg", "/m/Mix.jpg", "/m/Mix.m3u")]


# ---------------------------------------------------------------------------
# failures: leftovers and interrupts
# ---------------------------------------------------------------------------

def half_copy(src, dst, *a):
    dst.write(b"partial")
    raise OSError("disk full")


def test_failed_copy_with_failed_cleanup_says_partial_image_left(tmp_path, monkeypatch, capsys):
    folder = make_album(tmp_path, "A")
    monkeypatch.setattr(pc.shutil, "copyfileobj", half_copy)

    def no_remove(path):
        raise PermissionError("denied")

    monkeypatch.setattr(pc.os, "remove", no_remove)
    assert run(tmp_path, "--apply") == 1
    out = capsys.readouterr().out
    assert "disk full" in out
    assert f"partial image left at {folder / 'Mix.jpg'}" in out
    assert "delete it by hand" in out
    assert (folder / "Mix.jpg").read_bytes() == b"partial"


def test_failed_copy_whose_partial_is_already_gone_gives_no_warning(tmp_path, monkeypatch, capsys):
    make_album(tmp_path, "A")
    monkeypatch.setattr(pc.shutil, "copyfileobj", half_copy)

    def gone(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr(pc.os, "remove", gone)
    assert run(tmp_path, "--apply") == 1
    out = capsys.readouterr().out
    assert "disk full" in out
    assert "partial image" not in out


def interrupt_copy(src, dst, *a):
    dst.write(b"partial")
    raise KeyboardInterrupt


def test_interrupt_removes_partial_and_propagates(tmp_path, monkeypatch, capsys):
    folder = make_album(tmp_path, "A")
    monkeypatch.setattr(pc.shutil, "copyfileobj", interrupt_copy)
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, "--apply")
    assert not (folder / "Mix.jpg").exists()
    assert "partial image" not in capsys.readouterr().out


def test_interrupt_with_failed_cleanup_warns_before_propagating(tmp_path, monkeypatch, capsys):
    folder = make_album(tmp_path, "A")
    monkeypatch.setattr(pc.shutil, "copyfileobj", interrupt_copy)

    def no_remove(path):
        raise PermissionError("denied")

    monkeypatch.setattr(pc.os, "remove", no_remove)
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, "--apply")
    out = capsys.readouterr().out
    assert f"partial image left at {folder / 'Mix.jpg'}" in out
    assert "delete it by hand" in out


# ---------------------------------------------------------------------------
# progress: each copy is printed as it happens
# ---------------------------------------------------------------------------

def test_interrupted_run_still_shows_what_was_copied(tmp_path, monkeypatch, capsys):
    a = make_album(tmp_path, "A")
    make_album(tmp_path, "B")
    real = pc.shutil.copyfileobj

    def interrupt_on_b(src, dst, *x):
        if os.path.basename(os.path.dirname(dst.name)) == "B":
            raise KeyboardInterrupt
        return real(src, dst, *x)

    monkeypatch.setattr(pc.shutil, "copyfileobj", interrupt_on_b)
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, "--apply")
    out = capsys.readouterr().out.replace(os.sep, "/")
    assert "A/Mix.jpg" in out
    assert "B/Mix.jpg" not in out
    assert (a / "Mix.jpg").read_bytes() == COVER


def test_apply_lists_each_copy_once_and_counts(tmp_path, capsys):
    make_album(tmp_path, "A")
    make_album(tmp_path, "B")
    assert run(tmp_path, "--apply") == 0
    out = capsys.readouterr().out.replace(os.sep, "/")
    assert out.count("A/Mix.jpg") == 1
    assert out.count("B/Mix.jpg") == 1
    assert "2 copied" in out


# ---------------------------------------------------------------------------
# names are untrusted: nothing a file name holds may reach the terminal as a control code
# ---------------------------------------------------------------------------

EVIL = "x\x1b[31m\nFORGED"  # an escape sequence and a newline in a name


def assert_clean(out):
    assert "\x1b" not in out
    assert not [l for l in out.splitlines() if l.strip().startswith("FORGED")]


def test_preview_cleans_names_in_every_section(tmp_path, capsys):
    make_album(tmp_path, "A", playlists=(f"{EVIL}.m3u",))
    make_album(tmp_path, "B", playlists=(f"{EVIL}b.m3u",), cover=None)
    c = make_album(tmp_path, "C", playlists=(f"{EVIL}c.m3u",))
    (c / f"{EVIL}c.jpg").write_bytes(b"mine")
    assert run(tmp_path) == 0
    out = capsys.readouterr().out
    assert_clean(out)
    assert out.count("x?[31m?FORGED") == 3  # still shown, defanged


def test_apply_cleans_the_copy_line_and_copies_under_the_real_name(tmp_path, capsys):
    folder = make_album(tmp_path, "A", playlists=(f"{EVIL}.m3u",))
    assert run(tmp_path, "--apply") == 0
    assert_clean(capsys.readouterr().out)
    assert (folder / f"{EVIL}.jpg").read_bytes() == COVER


def test_failure_line_cleans_the_name_and_the_error(tmp_path, monkeypatch, capsys):
    make_album(tmp_path, "A", playlists=(f"{EVIL}.m3u",))

    def fail(src, dst, *a):
        raise OSError(f"bad {dst.name}")

    monkeypatch.setattr(pc.shutil, "copyfileobj", fail)
    assert run(tmp_path, "--apply") == 1
    assert_clean(capsys.readouterr().out)


@pytest.mark.parametrize("error", [OSError("disk full"), KeyboardInterrupt()])
def test_partial_image_warning_is_cleaned(tmp_path, monkeypatch, capsys, error):
    make_album(tmp_path, "A", playlists=(f"{EVIL}.m3u",))

    def half(src, dst, *a):
        dst.write(b"partial")
        raise error

    def no_remove(path):
        raise PermissionError("denied")

    monkeypatch.setattr(pc.shutil, "copyfileobj", half)
    monkeypatch.setattr(pc.os, "remove", no_remove)
    try:
        run(tmp_path, "--apply")
    except KeyboardInterrupt:
        pass
    out = capsys.readouterr().out
    assert "partial image left at" in out
    assert_clean(out)
