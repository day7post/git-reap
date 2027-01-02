"""End-to-end integration tests using real temporary Git repositories."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from git_reap.cli import main


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=repo,
        text=True,
        capture_output=True,
        check=True,
    )
    return res.stdout.strip()


@pytest.fixture()
def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    return repo


def test_reaps_regular_squash_and_rebase_merged_and_keeps_unmerged(git_repo: Path) -> None:
    # 1. Regular merge branch
    _git(git_repo, "checkout", "-b", "feat/regular")
    (git_repo / "regular.txt").write_text("regular\n", encoding="utf-8")
    _git(git_repo, "add", "regular.txt")
    _git(git_repo, "commit", "-m", "feat: regular")
    _git(git_repo, "checkout", "main")
    _git(git_repo, "merge", "--no-ff", "feat/regular", "-m", "Merge feat/regular")

    # 2. Squash-merged branch (the classic git branch --merged blind spot!)
    _git(git_repo, "checkout", "-b", "feat/squash")
    (git_repo / "squash.txt").write_text("part1\n", encoding="utf-8")
    _git(git_repo, "add", "squash.txt")
    _git(git_repo, "commit", "-m", "wip 1")
    (git_repo / "squash.txt").write_text("part1\npart2\n", encoding="utf-8")
    _git(git_repo, "add", "squash.txt")
    _git(git_repo, "commit", "-m", "wip 2")
    _git(git_repo, "checkout", "main")
    _git(git_repo, "merge", "--squash", "feat/squash")
    _git(git_repo, "commit", "-m", "feat: squash (#42)")

    # 3. Rebase / cherry-pick merged branch
    _git(git_repo, "checkout", "-b", "feat/rebase")
    (git_repo / "rebase.txt").write_text("rebased\n", encoding="utf-8")
    _git(git_repo, "add", "rebase.txt")
    _git(git_repo, "commit", "-m", "feat: rebase")
    rebase_sha = _git(git_repo, "rev-parse", "HEAD")
    _git(git_repo, "checkout", "main")
    _git(git_repo, "cherry-pick", rebase_sha)

    # 4. Unmerged branch (MUST be kept!)
    _git(git_repo, "checkout", "-b", "feat/unmerged")
    (git_repo / "unmerged.txt").write_text("keep me\n", encoding="utf-8")
    _git(git_repo, "add", "unmerged.txt")
    _git(git_repo, "commit", "-m", "wip: unmerged")

    # 5. Protected branch (even if merged, MUST be kept!)
    _git(git_repo, "checkout", "main")
    _git(git_repo, "branch", "develop")

    # Dry-run first
    rc = main(["--offline", "--json", "-C", str(git_repo)])
    assert rc == 0

    # Apply
    rc = main(["--offline", "--apply", "-C", str(git_repo)])
    assert rc == 0

    remaining = set(_git(git_repo, "branch", "--format=%(refname:short)").splitlines())
    assert remaining == {"main", "develop", "feat/unmerged"}

    # Undo restores all 3 reaped branches
    rc = main(["undo", "-C", str(git_repo)])
    assert rc == 0
    restored = set(_git(git_repo, "branch", "--format=%(refname:short)").splitlines())
    assert restored == {"main", "develop", "feat/unmerged", "feat/regular", "feat/squash", "feat/rebase"}


def test_worktree_safety_clean_vs_dirty(git_repo: Path, tmp_path: Path) -> None:
    wt_clean = tmp_path / "wt-clean"
    wt_dirty = tmp_path / "wt-dirty"

    _git(git_repo, "checkout", "-b", "feat/wt-clean")
    (git_repo / "wt1.txt").write_text("wt1\n", encoding="utf-8")
    _git(git_repo, "add", "wt1.txt")
    _git(git_repo, "commit", "-m", "wt1")
    _git(git_repo, "checkout", "main")
    _git(git_repo, "merge", "--squash", "feat/wt-clean")
    _git(git_repo, "commit", "-m", "squash wt1")
    _git(git_repo, "worktree", "add", str(wt_clean), "feat/wt-clean")

    _git(git_repo, "checkout", "-b", "feat/wt-dirty")
    (git_repo / "wt2.txt").write_text("wt2\n", encoding="utf-8")
    _git(git_repo, "add", "wt2.txt")
    _git(git_repo, "commit", "-m", "wt2")
    _git(git_repo, "checkout", "main")
    _git(git_repo, "merge", "--squash", "feat/wt-dirty")
    _git(git_repo, "commit", "-m", "squash wt2")
    _git(git_repo, "worktree", "add", str(wt_dirty), "feat/wt-dirty")
    (wt_dirty / "uncommitted.txt").write_text("dirty\n", encoding="utf-8")

    # With --worktrees, clean worktree is removed, dirty worktree is spared
    rc = main(["--offline", "--worktrees", "--apply", "-C", str(git_repo)])
    assert rc == 0

    remaining = set(_git(git_repo, "branch", "--format=%(refname:short)").splitlines())
    assert "feat/wt-clean" not in remaining
    assert "feat/wt-dirty" in remaining
    assert not wt_clean.exists()
    assert wt_dirty.exists()


def test_changed_branch_ref_is_not_deleted(git_repo: Path) -> None:
    from git_reap.git_ops import list_branches, execute_reap
    _git(git_repo, "branch", "feat/reused")
    branch = next(b for b in list_branches(str(git_repo)) if b.name == "feat/reused")
    _git(git_repo, "checkout", "feat/reused")
    _git(git_repo, "commit", "--allow-empty", "-m", "new unreviewed work")
    new_sha = _git(git_repo, "rev-parse", "HEAD")
    _git(git_repo, "checkout", "main")
    deleted, errors = execute_reap([(branch, False)], str(git_repo))
    assert not deleted and "changed since planning" in errors[0]
    assert _git(git_repo, "rev-parse", "feat/reused") == new_sha


def test_merged_pr_requires_merge_commit_in_local_base(git_repo: Path) -> None:
    from git_reap.git_ops import list_branches, collect_evidence
    from git_reap.models import PRInfo
    _git(git_repo, "checkout", "-b", "feat/pr")
    _git(git_repo, "commit", "--allow-empty", "-m", "new work")
    _git(git_repo, "checkout", "main")
    branches = list_branches(str(git_repo))
    branch = next(b for b in branches if b.name == "feat/pr")
    pr = PRInfo(1, "MERGED", branch.name, head_sha=branch.sha, base_ref="main", merge_sha=branch.sha)
    evidence = collect_evidence("main", branches, {"main"}, {branch.name: pr}, str(git_repo))
    assert evidence[branch.name].pr_info is None
    _git(git_repo, "merge", "--ff-only", "feat/pr")
    evidence = collect_evidence("main", branches, {"main"}, {branch.name: pr}, str(git_repo))
    assert evidence[branch.name].pr_info == pr
