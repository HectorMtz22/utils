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
REBUILDABLE = [
    "node_modules", ".venv", "venv", "dist", "build", "coverage", "storybook-static",
    "__pycache__", "*.pyc", "*.egg-info", ".pytest_cache", ".ruff_cache", ".mypy_cache",
    "*.tsbuildinfo", ".eslintcache", ".husky/_", ".DS_Store",
]  # fmt: skip

# Set when run from a git hook; they would point every command at that one repo.
GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")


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


def _run(cwd: Path, *command: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in GIT_LOCATION_VARS}
    try:
        done = subprocess.run(
            command, cwd=cwd, env=env, capture_output=True, text=True,
            errors="surrogateescape", stdin=subprocess.DEVNULL, timeout=60,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CommandError(str(e)) from e
    if done.returncode:
        lines = done.stderr.strip().splitlines()
        raise CommandError(lines[0] if lines else f"{command[0]} exited {done.returncode}")
    return done.stdout


def git(cwd: Path, *args: str) -> str:
    return _run(cwd, "git", *args)


def gh(cwd: Path, *args: str) -> str:
    return _run(cwd, "gh", *args)


def find_repos(root: Path) -> Iterator[Path]:
    """Main checkouts under root, plus the repo root itself is in."""
    try:
        # The first worktree listed is always the main checkout.
        listing = git(root, "worktree", "list", "--porcelain", "-z")
        yield Path(listing.split("\0")[0].removeprefix("worktree ")).resolve()
    except CommandError:
        pass
    for folder, dirs, files in os.walk(root):
        if ".git" in files:  # a linked worktree or submodule; its repo lists it
            dirs.clear()
            continue
        if ".git" in dirs:
            yield Path(folder).resolve()
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d != ".git"]


def linked_worktrees(repo: Path) -> list[Worktree]:
    found = []
    records = git(repo, "worktree", "list", "--porcelain", "-z").split("\0\0")
    for record in records[1:]:  # the first is the main checkout
        fields = dict(line.partition(" ")[::2] for line in record.split("\0") if line)
        if "worktree" not in fields:
            continue
        path = Path(fields["worktree"])
        found.append(
            Worktree(
                repo=repo,
                path=path,
                head=fields.get("HEAD", ""),
                branch=fields["branch"].removeprefix("refs/heads/") if "branch" in fields else None,
                locked="locked" in fields,
                missing=not path.is_dir(),
            )
        )
    return found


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


def is_rebuildable(path: str, patterns: Iterable[str]) -> bool:
    """Whether the path, or a folder it is in, matches one of the patterns."""
    parts = Path(path).parts
    folders = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    return any(fnmatch(f, p) or fnmatch(f, f"*/{p}") for f in folders for p in patterns)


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
    patterns = [*REBUILDABLE, *discard]
    precious = [e[3:] for e in entries if not is_rebuildable(e[3:], patterns)]
    if precious:
        more = f" and {len(precious) - 3} more" if len(precious) > 3 else ""
        return f"it has ignored files: {', '.join(precious[:3])}{more}"
    return None


def classify(tree: Worktree, discard: Iterable[str]) -> Worktree:
    if tree.missing:
        tree.reason = "its folder is missing (git worktree prune clears it)"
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
    trees = []
    for repo in sorted(set(find_repos(Path(root)))):
        try:
            trees += linked_worktrees(repo)
        except CommandError as e:
            print(f"warning: skipped {printable(repo)}: {printable(e)}", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(lambda tree: classify(tree, discard), trees))


def remove(tree: Worktree, discard: Iterable[str]) -> None:
    """Remove the worktree and its branch, unless something changed since the scan."""
    if git(tree.path, "rev-parse", "HEAD").strip() != tree.head:
        raise CommandError("it has new commits")
    if git(tree.path, "symbolic-ref", "--short", "HEAD").strip() != tree.branch:
        raise CommandError("it switched branch")
    state, reason = pr_state(tree)
    if state != "merged":
        raise CommandError(reason)
    if keep := reason_to_keep(tree, discard):
        raise CommandError(keep)
    # No --force: git does its own check for uncommitted files too.
    git(tree.repo, "worktree", "remove", "--", str(tree.path))
    # -D because git doesn't recognise a squash merge.
    git(tree.repo, "branch", "-D", "--", tree.branch or "")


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
            print(f"kept {printable(tree.path)}: {printable(e)}", file=sys.stderr)
    return 1 if failed else 0


def main() -> None:
    try:
        raise SystemExit(run(sys.argv[1:]))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
