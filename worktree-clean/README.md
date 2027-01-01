# worktree-clean

Finds the git worktrees of every repo under a folder, says which ones are already
merged (squash merges included), and removes those if you ask it to.

## Requirements

- Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)
- `git`, and [`gh`](https://cli.github.com) logged in

## Install

```bash
cd worktree-clean
uv tool install .
```

## Usage

```bash
worktree-clean ~/dev            # list only, deletes nothing
worktree-clean ~/dev --delete   # list, ask once, then remove the merged ones
worktree-clean ~/dev --delete --discard .superpowers
```

`--delete` removes the worktree folder and its local branch. Main checkouts and branches
on GitHub are never touched.

## What counts as merged

GitHub says a pull request for the branch was merged, **and** that pull request includes
the worktree's current commit. Commits made after the merge keep the worktree.

| State | Meaning |
|---|---|
| `merged` | as above |
| `open` | the branch has an open pull request |
| `unknown` | no pull request, closed unmerged, extra commits, no branch, or GitHub couldn't be asked |

## What is always kept

- Anything that isn't `merged`.
- Worktrees with uncommitted or untracked files, locked ones, the one you are in, and
  any on the default branch.
- Worktrees with files Git was told not to check (`assume-unchanged`, `skip-worktree`).
- Worktrees with ignored files that can't be rebuilt, such as `.env`. Dependencies and
  build output (`node_modules`, `.venv`, `dist`, …) don't count. Use `--discard NAME`
  for others you don't need.

Each worktree, and its pull request, is checked again right before it is removed. If a
commit still slips in, its branch is kept.

## Tests

```bash
cd worktree-clean && uv run pytest
```
