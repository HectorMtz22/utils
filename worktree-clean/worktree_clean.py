"""Find git worktrees across repos and remove the ones already merged."""

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fnmatch import fnmatch
from importlib.metadata import version
from itertools import groupby
from pathlib import Path

# Never worth walking into when looking for repos.
SKIP_DIRS = {"node_modules", ".venv", "venv"}

# Ignored files that can be rebuilt. Any other ignored file (.env, notes) keeps its worktree.
# These count wherever they are in a path: tools fill them, and some ignore their own content,
# so git names each file inside.
TOOL_FILES = [
    "node_modules", ".venv", "__pycache__", "*.pyc", "*.egg-info", ".pytest_cache",
    ".ruff_cache", ".mypy_cache", "*.tsbuildinfo", ".eslintcache", ".husky/_", ".DS_Store",
]  # fmt: skip
# These count only when the whole folder is ignored: a tracked build/ may hold a .env.
BUILD_OUTPUT = ["dist", "build", "coverage", "storybook-static", "venv"]

# Would point every command at one repo: git sets the first ones when it runs a hook.
LOCATION_VARS = {
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX", "GH_REPO",
}  # fmt: skip


class CommandError(Exception):
    pass


@dataclass
class Worktree:
    repo: Path
    path: Path
    head: str
    branch: str | None = None
    locked: bool = False
    missing: bool = False
    state: str = "unknown"  # merged | open | unknown
    reason: str = ""
    removable: bool = False


def _run(cwd: Path, *command: str, timeout: float | None = 60) -> str:
    env = {k: v for k, v in os.environ.items() if k not in LOCATION_VARS}
    try:
        done = subprocess.run(
            command, cwd=cwd, env=env, capture_output=True, text=True,
            errors="surrogateescape", stdin=subprocess.DEVNULL, timeout=timeout,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CommandError(str(e)) from e
    if done.returncode:
        lines = done.stderr.strip().splitlines()
        raise CommandError(lines[0] if lines else f"{command[0]} exited {done.returncode}")
    return done.stdout


def git(cwd: Path, *args: str, timeout: float | None = 60) -> str:
    # A repo's own config can name an fsmonitor program; don't run it just for looking.
    return _run(cwd, "git", "-c", "core.fsmonitor=false", *args, timeout=timeout)


def gh(cwd: Path, *args: str) -> str:
    return _run(cwd, "gh", *args)


def find_git_folders(root: Path) -> Iterator[Path]:
    """Folders to ask for worktrees: root, which may be inside a repo, and every repo under it."""
    yield root
    for folder, dirs, files in os.walk(root):
        if ".git" in files:  # a linked worktree or submodule; its repo lists it
            dirs.clear()
            continue
        if ".git" in dirs:
            yield Path(folder)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d != ".git"]


def linked_worktrees(folder: Path) -> list[Worktree]:
    """The worktrees of the repo that folder is in, without its main checkout."""
    listing = git(folder, "worktree", "list", "--porcelain", "-z")
    records = [
        dict(line.partition(" ")[::2] for line in record.split("\0") if line)
        for record in listing.split("\0\0")
        if record
    ]
    repo = Path(records[0]["worktree"])  # the main checkout always comes first
    return [
        Worktree(
            repo=repo,
            path=Path(fields["worktree"]),
            head=fields.get("HEAD", ""),
            branch=fields["branch"].removeprefix("refs/heads/") if "branch" in fields else None,
            locked="locked" in fields,
            missing="prunable" in fields or not Path(fields["worktree"]).is_dir(),
        )
        for fields in records[1:]
    ]


def pr_state(tree: Worktree) -> tuple[str, str]:
    """(state, reason) from the pull requests of the worktree's branch."""
    prs = json.loads(
        gh(
            tree.repo, "pr", "list", "--head", tree.branch or "", "--state", "all",
            "--limit", "1000", "--json", "number,state,headRefOid",
        )
    )  # fmt: skip
    for pr in prs:
        if pr["state"] == "OPEN":
            return "open", f"PR #{pr['number']} is open"
    merged = [pr for pr in prs if pr["state"] == "MERGED"]
    for pr in merged:
        # A squash merge leaves no trace of these commits on main, so ask the PR for them.
        if pr["headRefOid"] == tree.head or tree.head in pr_commits(tree.repo, pr["number"]):
            return "merged", f"PR #{pr['number']} was merged"
    if merged:
        return "unknown", f"has commits that are not in merged PR #{merged[0]['number']}"
    if prs:
        return "unknown", f"PR #{prs[0]['number']} was closed without merging"
    return "unknown", "no pull request"


def pr_commits(repo: Path, number: int) -> list[str]:
    data = json.loads(gh(repo, "pr", "view", str(number), "--json", "commits"))
    return [commit["oid"] for commit in data["commits"]]


def default_branches(repo: Path) -> set[str]:
    try:
        head = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").strip()
        return {"main", "master", head.removeprefix("origin/")}
    except CommandError:
        return {"main", "master"}


def is_disposable(path: str, discard: Iterable[str]) -> bool:
    """Whether an ignored path can be rebuilt, or the user said it is fine to lose."""
    path = path.rstrip("/")
    parts = path.split("/")
    path_and_folders = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    anywhere = [*TOOL_FILES, *(name.rstrip("/") for name in discard)]
    return _matches(path, BUILD_OUTPUT) or any(_matches(p, anywhere) for p in path_and_folders)


def _matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch(path, p) or fnmatch(path, f"*/{p}") for p in patterns)


def hidden_files(tree: Worktree) -> list[str]:
    """Files git was told not to check (assume-unchanged, skip-worktree), so edits don't show."""
    entries = [e for e in git(tree.path, "ls-files", "-v", "-z").split("\0") if e]
    flagged = [e[2:] for e in entries if e[0] == "S" or e[0].islower()]
    # A sparse checkout flags the files it leaves out; those aren't there to lose.
    return [name for name in flagged if os.path.lexists(tree.path / name)]


def reason_to_keep(tree: Worktree, discard: Iterable[str]) -> str | None:
    """Why a merged worktree must stay, or None when nothing would be lost."""
    if tree.branch in default_branches(tree.repo):
        return "it is the default branch"
    if tree.locked:
        return "it is locked"
    if Path.cwd().resolve().is_relative_to(tree.path.resolve()):
        return "you are in it"
    # Explicit flags, so the user's git config can't hide anything. "matching" names the ignored
    # path itself, not a parent folder that happens to hold nothing else.
    status = git(
        tree.path, "status", "--porcelain", "-z", "--untracked-files=normal", "--ignored=matching"
    )
    entries = [entry for entry in status.split("\0") if entry]
    if any(not entry.startswith("!! ") for entry in entries):
        return "it has uncommitted files"
    if precious := [e[3:] for e in entries if not is_disposable(e[3:], discard)]:
        return f"it has ignored files: {_sample(precious)}"
    if hidden := hidden_files(tree):
        return f"git was told not to check: {_sample(hidden)}"
    return None


def _sample(names: list[str]) -> str:
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return ", ".join(names[:3]) + more


def classify(tree: Worktree, discard: Iterable[str]) -> Worktree:
    if tree.missing:
        tree.reason = "its folder is missing or broken (see git worktree prune)"
        return tree
    if not tree.branch:
        tree.reason = "no branch checked out"
        return tree
    try:
        tree.state, tree.reason = pr_state(tree)
        if tree.state == "merged":
            keep = reason_to_keep(tree, discard)
            tree.removable = keep is None
            if keep:
                tree.reason += f", but {keep}"
    except (CommandError, ValueError) as e:
        tree.reason = f"could not check: {e}"
    return tree


def scan(root: Path, discard: Iterable[str] = ()) -> list[Worktree]:
    root = Path(root).resolve()
    found: dict[Path, Worktree] = {}
    for folder in find_git_folders(root):
        try:
            for tree in linked_worktrees(folder):
                found.setdefault(tree.path, tree)
        except CommandError as e:
            if folder != root or (root / ".git").exists():
                print(f"warning: skipped {printable(folder)}: {printable(e)}", file=sys.stderr)
    trees = sorted(found.values(), key=lambda tree: (tree.repo, tree.path))
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(lambda tree: classify(tree, discard), trees))


def remove(tree: Worktree, discard: Iterable[str]) -> None:
    """Remove the worktree and its branch, unless something changed since the scan."""
    # GitHub first: it is slow, and the local checks must be the last thing before removing.
    state, reason = pr_state(tree)
    if state != "merged":
        raise CommandError(f"kept: {reason}")
    if keep := reason_to_keep(tree, discard):
        raise CommandError(f"kept: {keep}")
    if git(tree.path, "symbolic-ref", "--short", "HEAD").strip() != tree.branch:
        raise CommandError("kept: it switched branch")
    if git(tree.path, "rev-parse", "HEAD").strip() != tree.head:
        raise CommandError("kept: it has new commits")
    # No --force: git does its own check for uncommitted files too. No time limit: stopping
    # halfway through a big folder would leave it broken.
    git(tree.repo, "worktree", "remove", "--", str(tree.path), timeout=None)
    try:
        if git(tree.repo, "rev-parse", f"refs/heads/{tree.branch}").strip() != tree.head:
            raise CommandError("it has new commits")
        # -D because git doesn't recognise a squash merge.
        git(tree.repo, "branch", "-D", "--", tree.branch or "")
    except CommandError as e:
        raise CommandError(f"worktree removed, but its branch was kept: {e}") from e


def printable(value: object) -> str:
    """File names can hold control characters; don't send them to the terminal."""
    return "".join(c if c.isprintable() else "?" for c in str(value))


def show(trees: list[Worktree]) -> None:
    for repo, group in groupby(trees, key=lambda tree: tree.repo):
        print(printable(repo))
        for tree in group:
            mark = "remove" if tree.removable else "keep"
            path = tree.path.relative_to(repo) if tree.path.is_relative_to(repo) else tree.path
            print(f"  {mark:<6}  {tree.state:<7}  {printable(tree.branch or '(detached)')}")
            print(f"                   {printable(path)}: {printable(tree.reason)}")
        print()


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="worktree-clean", description=__doc__)
    parser.add_argument("path", nargs="?", default=".", type=Path, help="folder to search (default: .)")
    parser.add_argument(
        "--delete", action="store_true", help="after asking, remove the merged worktrees and branches"
    )
    parser.add_argument(
        "--discard", action="append", default=[], metavar="NAME",
        help="ignored file or folder that is fine to lose, e.g. .superpowers (repeatable)",
    )  # fmt: skip
    parser.add_argument(
        "--version", action="version", version=f"worktree-clean {version('worktree-clean')}"
    )
    args = parser.parse_args(argv)
    if not args.path.is_dir():
        parser.error(f"not a folder: {args.path}")

    trees = scan(args.path, args.discard)
    if not trees:
        print("No worktrees found.")
        return 0
    show(trees)
    stale = [tree for tree in trees if tree.removable]
    print(f"{len(stale)} of {len(trees)} can be removed.")
    if not stale:
        return 0
    if not args.delete:
        print("Nothing was deleted. Run again with --delete to remove them.")
        return 0

    try:
        answer = input(f"Remove {len(stale)} worktrees and their local branches? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        print("Nothing was deleted.")
        return 0
    failed = 0
    for tree in stale:
        try:
            remove(tree, args.discard)
            print(f"removed {printable(tree.path)}")
        except (CommandError, ValueError) as e:
            failed += 1
            print(f"{printable(tree.path)}: {printable(e)}", file=sys.stderr)
    return 1 if failed else 0


def main() -> None:
    try:
        raise SystemExit(run(sys.argv[1:]))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
