import os
import unicodedata

import pytest

import playlist_covers as pc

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
    assert "already has an image" in capsys.readouterr().out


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
    assert "no cover.jpg" in capsys.readouterr().out


def test_cover_name_any_case(tmp_path):
    folder = make_album(tmp_path, "A", cover="Cover.JPG")
    run(tmp_path, "--apply")
    assert (folder / "Mix.jpg").read_bytes() == COVER


def test_exact_cover_preferred_over_other_case(tmp_path):
    folder = make_album(tmp_path, "A", cover="cover.jpg")
    other = folder / "COVER.JPG"
    other.write_bytes(b"other")
    if len(os.listdir(folder)) == 2 + 1:  # case-sensitive filesystem: both exist
        run(tmp_path, "--apply")
        assert (folder / "Mix.jpg").read_bytes() == COVER
    else:  # case-insensitive: the write replaced the same file
        run(tmp_path, "--apply")
        assert (folder / "Mix.jpg").read_bytes() == b"other"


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


def test_missing_music_dir(tmp_path, capsys):
    missing = tmp_path / "nope"
    assert run(missing) == 1
    assert f"✗ Music folder not found: {missing}" in capsys.readouterr().out
