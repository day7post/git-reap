# git-reap

[简体中文](./README.zh-CN.md)

**Safely reap local Git branches and worktrees after Squash, Rebase, or regular PR merges.**

Built to solve the long-standing Git + GitHub workflow pain point ([`cli/cli#380`](https://github.com/cli/cli/issues/380)): `git branch --merged` cannot detect **Squash & Merge** or **Rebase & Merge** PRs, while naive `[gone]` cleaners can delete unpushed work.

## Key Features

- **3-Tier Merge Detection**:
  1. **Ancestry (`merged-ancestry`)**: Single-pass `git branch --merged` check.
  2. **Offline Squash Patch-ID (`squash-merged`)**: Synthesizes a virtual squash commit (`git commit-tree`) from `merge-base..branch` and verifies exact patch equivalence via `git cherry` — **100% offline, no API needed**.
  3. **Offline Rebase Patch-ID (`rebase-merged`)**: Verifies all branch commits were cherry-picked/rebased onto the base branch via `git cherry`.
  4. **Batched GitHub PR Check (`pr-merged`)**: Single `O(1)` GraphQL call via `gh api graphql` (skip with `--offline`). A PR is merge evidence only when its exact head SHA and base branch match the local branch and its merge commit is already an ancestor of the local base. A reused branch name is not proof.
- **Worktree-Aware**: Detects branches checked out in `git worktree`s; skips dirty worktrees by default and removes clean ones only when `--worktrees` is passed.
- **Safety-First & Reversible**:
  - Dry-run by default (`--apply` to delete).
  - Never deletes `HEAD`, base branch (`main`/`master`), or protected globs (`develop`, `release/*`, `--protect`).
  - Saves `.git/git-reap-undo.json` on every `--apply` so `git-reap undo` restores deleted branches in one command.
- **Zero Runtime Dependencies**: Pure Python 3.10+ stdlib. Also works as a `gh` CLI extension (`gh reap`).

## Installation

```bash
# Run directly with uvx
uvx git-reap

# Or install with pip
pip install git-reap

# Or install as a GitHub CLI extension
gh extension install day7post/git-reap
```

## Usage

```bash
# Dry-run scan (default, safe)
git-reap

# Delete merged/squashed/rebased branches
git-reap --apply

# Also remove clean git worktrees for reaped branches
git-reap --worktrees --apply

# Pure offline mode (no GitHub API calls)
git-reap --offline --apply

# Undo the last reap
git-reap undo

# Machine-readable JSON output
git-reap --json
```

## License

MIT
