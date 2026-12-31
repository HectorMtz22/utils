import json
import subprocess
from importlib.metadata import version
from pathlib import Path

import pytest

import worktree_clean as wc


def git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(cwd, name):
    (Path(cwd) / name).write_text(name)
    git(cwd, "add", name)
    git(cwd, "commit", "-qm", name)
    return git(cwd, "rev-parse", "HEAD")


@pytest.fixture(autouse=True)
def isolated_git(monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "t")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@example.com")
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "dev" / "app"
    path.mkdir(parents=True)
    git(path, "init", "-qb", "main")
    (path / ".gitignore").write_text(".worktrees/\nnode_modules/\n.env\nscratch/\n")
    git(path, "add", ".")
    git(path, "commit", "-qm", "init")
    return path


@pytest.fixture
def worktree(repo):
    path = repo / ".worktrees" / "one"
    git(repo, "worktree", "add", "-qb", "feat/one", str(path))
    commit(path, "one.txt")
    return path


@pytest.fixture
def prs(monkeypatch):
    """Fake GitHub: branch -> PRs, each {number, state, headRefOid, commits: [oid]}."""
    data = {}

    def gh(cwd, *args):
        if args[:2] == ("pr", "list"):
            limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 30
            return json.dumps(data.get(args[args.index("--head") + 1], [])[:limit])
        number = int(args[2])
        pr = next(p for branch in data.values() for p in branch if p["number"] == number)
        return json.dumps({"commits": [{"oid": oid} for oid in pr["commits"]]})

    monkeypatch.setattr(wc, "gh", gh)
    return data


def pr(state, *commits, number=1):
    return {"number": number, "state": state, "headRefOid": commits[-1], "commits": commits}


def scan(root):
    return wc.scan(root)


def only(root):
    [found] = scan(root)
    return found


def test_squash_merged_pr_is_merged(repo, worktree, prs):
    prs["feat/one"] = [pr("MERGED", git(worktree, "rev-parse", "HEAD"))]
    found = only(repo.parent)
    assert (found.state, found.removable) == ("merged", True)
    assert "#1" in found.reason


def test_finds_nested_repos_but_never_the_main_checkout(repo, worktree, prs):
    nested = repo.parent / "group" / "lib"
    nested.mkdir(parents=True)
    git(nested, "init", "-qb", "main")
    commit(nested, "a")
    git(nested, "worktree", "add", "-qb", "x", str(repo.parent / "elsewhere"))
    assert {w.path.name for w in scan(repo.parent)} == {"one", "elsewhere"}


def test_works_from_inside_a_worktree(repo, worktree, prs):
    assert only(worktree).path == worktree.resolve()


def test_local_branch_behind_the_merged_pr_is_merged(repo, worktree, prs):
    prs["feat/one"] = [pr("MERGED", git(worktree, "rev-parse", "HEAD"), "f" * 40)]
    assert only(repo).removable


def test_commit_made_after_the_merge_is_kept(repo, worktree, prs):
    merged = git(worktree, "rev-parse", "HEAD")
    commit(worktree, "later.txt")
    prs["feat/one"] = [pr("MERGED", merged)]
    found = only(repo)
    assert (found.state, found.removable) == ("unknown", False)
    assert "not in" in found.reason


def test_open_pr_is_kept_even_if_an_older_one_merged(repo, worktree, prs):
    head = git(worktree, "rev-parse", "HEAD")
    prs["feat/one"] = [pr("MERGED", head), pr("OPEN", head, number=2)]
    found = only(repo)
    assert (found.state, found.removable) == ("open", False)
    assert "#2" in found.reason


def test_open_pr_behind_many_newer_ones_is_found(repo, worktree, prs):
    head = git(worktree, "rev-parse", "HEAD")
    newer = [pr("MERGED", head, number=n) for n in range(100, 60, -1)]
    prs["feat/one"] = [*newer, pr("OPEN", head, number=2)]
    assert only(repo).state == "open"


@pytest.mark.parametrize("found_prs", [[], [pr("CLOSED", "a" * 40)]])
def test_without_a_merged_pr_it_is_unknown(repo, worktree, prs, found_prs):
    prs["feat/one"] = found_prs
    found = only(repo)
    assert (found.state, found.removable) == ("unknown", False)


def test_github_failure_is_unknown(repo, worktree, monkeypatch):
    def fail(*_):
        raise wc.CommandError("not logged in")

    monkeypatch.setattr(wc, "gh", fail)
    found = only(repo)
    assert (found.state, found.removable) == ("unknown", False)
    assert "not logged in" in found.reason


def merged(worktree, prs):
    prs["feat/one"] = [pr("MERGED", git(worktree, "rev-parse", "HEAD"))]


def test_modified_and_untracked_files_are_kept(repo, worktree, prs):
    merged(worktree, prs)
    (worktree / "new.txt").write_text("x")
    # A user setting must not hide untracked files from the check.
    git(repo, "config", "status.showUntrackedFiles", "no")
    found = only(repo)
    assert (found.state, found.removable) == ("merged", False)
    assert "uncommitted" in found.reason


def test_ignored_dependencies_do_not_matter(repo, worktree, prs):
    merged(worktree, prs)
    (worktree / "pkg" / "node_modules" / "x").mkdir(parents=True)
    (worktree / "pkg" / "node_modules" / "x" / "i.js").write_text("x")
    assert only(repo).removable


def test_files_inside_a_rebuildable_folder_do_not_matter(repo, worktree, prs):
    # husky's folder ignores its own content, so git names each file in it.
    merged(worktree, prs)
    (worktree / ".husky" / "_").mkdir(parents=True)
    (worktree / ".husky" / "_" / ".gitignore").write_text("*")
    (worktree / ".husky" / "_" / "pre-commit").write_text("x")
    assert only(repo).removable


def test_other_ignored_files_are_kept_and_named(repo, worktree, prs):
    merged(worktree, prs)
    (worktree / ".env").write_text("SECRET=1")
    found = only(repo)
    assert not found.removable
    assert ".env" in found.reason


def test_discard_allows_named_ignored_files(repo, worktree, prs):
    merged(worktree, prs)
    (worktree / "scratch").mkdir()
    (worktree / "scratch" / "notes").write_text("x")
    assert not only(repo).removable
    [found] = wc.scan(repo, discard=["scratch"])
    assert found.removable


def test_locked_worktree_is_kept(repo, worktree, prs):
    merged(worktree, prs)
    git(repo, "worktree", "lock", str(worktree))
    found = only(repo)
    assert not found.removable
    assert "locked" in found.reason


def test_current_folder_is_kept(repo, worktree, prs, monkeypatch):
    merged(worktree, prs)
    monkeypatch.chdir(worktree)
    assert not only(repo).removable


def test_detached_and_missing_worktrees_are_unknown(repo, worktree, prs):
    git(worktree, "checkout", "-q", "--detach")
    assert "no branch" in only(repo).reason
    subprocess.run(["rm", "-rf", str(worktree)], check=True)
    assert "missing" in only(repo).reason


def test_default_branch_is_kept(repo, worktree, prs):
    git(repo, "checkout", "-qb", "side")
    git(repo, "worktree", "add", "-q", str(repo / ".worktrees" / "main"), "main")
    prs["main"] = [pr("MERGED", git(repo, "rev-parse", "main"))]
    found = next(w for w in scan(repo) if w.branch == "main")
    assert not found.removable


def run(monkeypatch, answer, *args):
    asked = []
    monkeypatch.setattr("builtins.input", lambda text="": asked.append(text) or answer)
    return wc.run([str(a) for a in args]), asked


def test_listing_deletes_nothing(repo, worktree, prs, monkeypatch, capsys):
    merged(worktree, prs)
    code, asked = run(monkeypatch, "y", repo)
    assert (code, asked) == (0, [])
    assert worktree.exists()
    assert "feat/one" in capsys.readouterr().out


def test_delete_removes_worktree_and_branch(repo, worktree, prs, monkeypatch):
    merged(worktree, prs)
    (worktree / "node_modules").mkdir()
    (worktree / "node_modules" / "i.js").write_text("x")
    git(repo, "worktree", "add", "-qb", "feat/two", str(repo / ".worktrees" / "two"))
    code, asked = run(monkeypatch, "y", repo, "--delete")
    assert (code, len(asked)) == (0, 1)
    assert not worktree.exists()
    assert git(repo, "branch", "--format=%(refname:short)").split() == ["feat/two", "main"]
    assert (repo / ".worktrees" / "two").exists()


@pytest.mark.parametrize("answer", ["", "n"])
def test_delete_needs_a_yes(repo, worktree, prs, monkeypatch, answer):
    merged(worktree, prs)
    run(monkeypatch, answer, repo, "--delete")
    assert worktree.exists()


def test_delete_with_nothing_to_remove_does_not_ask(repo, worktree, prs, monkeypatch):
    assert run(monkeypatch, "y", repo, "--delete") == (0, [])


def test_work_done_while_the_question_waits_is_kept(repo, worktree, prs, monkeypatch):
    merged(worktree, prs)

    def answer(_=""):
        commit(worktree, "late.txt")
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    assert wc.run([str(repo), "--delete"]) == 1
    assert worktree.exists()


def test_pr_opened_while_the_question_waits_is_kept(repo, worktree, prs, monkeypatch, capsys):
    merged(worktree, prs)

    def answer(_=""):
        prs["feat/one"].append(pr("OPEN", git(worktree, "rev-parse", "HEAD"), number=2))
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    assert wc.run([str(repo), "--delete"]) == 1
    assert worktree.exists()
    assert "PR #2 is open" in capsys.readouterr().err


def test_unreadable_github_answer_during_delete_keeps_the_worktree(
    repo, worktree, prs, monkeypatch
):
    merged(worktree, prs)

    def answer(_=""):
        monkeypatch.setattr(wc, "gh", lambda *_: "not json")
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    assert wc.run([str(repo), "--delete"]) == 1
    assert worktree.exists()


def test_git_errors_cannot_control_the_terminal(repo, prs, monkeypatch, capsys):
    def fail(_):
        raise wc.CommandError("bad \x1b[31mname")

    monkeypatch.setattr(wc, "linked_worktrees", fail)
    scan(repo)
    err = capsys.readouterr().err
    assert "bad" in err
    assert "\x1b" not in err


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as done:
        wc.run(["--version"])
    assert done.value.code == 0
    assert capsys.readouterr().out == f"worktree-clean {version('worktree-clean')}\n"


def test_a_path_that_is_not_a_folder_is_an_error(tmp_path, prs):
    with pytest.raises(SystemExit) as error:
        wc.run([str(tmp_path / "nope")])
    assert error.value.code == 2
