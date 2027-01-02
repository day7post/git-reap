"""Fast, batched Git plumbing operations for git-reap."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import time
from pathlib import Path
from typing import Iterable, Optional

from .models import BranchEvidence, BranchRef, PRInfo

DEFAULT_PROTECTED_PATTERNS = ("main", "master", "develop", "dev", "release/*", "hotfix/*")


class GitError(RuntimeError):
    """Raised when a git subprocess fails unexpectedly."""


def run_git(
    args: Iterable[str],
    cwd: Optional[str] = None,
    check: bool = True,
    input_text: Optional[str] = None,
) -> subprocess.CompletedProcess[str]:
    cmd = ["git", *args]
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        input=input_text,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        raise GitError(f"{' '.join(cmd)} failed ({proc.returncode}): {proc.stderr.strip()}")
    return proc


def get_git_dir(cwd: Optional[str] = None) -> Path:
    res = run_git(["rev-parse", "--git-common-dir"], cwd=cwd)
    p = Path(res.stdout.strip())
    if not p.is_absolute():
        base = Path(cwd) if cwd else Path.cwd()
        p = (base / p).resolve()
    return p


def detect_base_branch(branches: list[BranchRef], cwd: Optional[str] = None) -> str:
    """Detect the repository's default/base branch."""
    res = run_git(["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], cwd=cwd, check=False)
    if res.returncode == 0:
        ref = res.stdout.strip()
        prefix = "refs/remotes/origin/"
        if ref.startswith(prefix):
            candidate = ref[len(prefix) :]
            if any(b.name == candidate for b in branches):
                return candidate

    names = {b.name for b in branches}
    for candidate in ("main", "master", "trunk", "develop"):
        if candidate in names:
            return candidate

    for b in branches:
        if b.is_head:
            return b.name
    raise GitError("Could not detect base branch; specify one with --base.")


def list_branches(cwd: Optional[str] = None) -> list[BranchRef]:
    """Read all local branches and their tracking/worktree metadata in one git call."""
    fmt = "%(refname:short)%00%(objectname)%00%(upstream:short)%00%(upstream:track)%00%(HEAD)%00%(worktreepath)"
    res = run_git(["for-each-ref", f"--format={fmt}", "refs/heads"], cwd=cwd)
    branches: list[BranchRef] = []
    for line in res.stdout.splitlines():
        if not line:
            continue
        parts = line.split("\x00")
        if len(parts) < 6:
            parts.extend([""] * (6 - len(parts)))
        name, sha, upstream, track, head_mark, wt_path = parts[:6]
        branches.append(
            BranchRef(
                name=name,
                sha=sha,
                upstream=upstream or None,
                upstream_gone="[gone]" in track,
                is_head=(head_mark == "*"),
                worktree_path=wt_path or None,
            )
        )
    return branches


def get_merged_branches(base_branch: str, cwd: Optional[str] = None) -> set[str]:
    """Return all local branches whose tip is an ancestor of base_branch in one git call."""
    res = run_git(["branch", "--merged", base_branch, "--format=%(refname:short)"], cwd=cwd)
    return {line.strip() for line in res.stdout.splitlines() if line.strip()}


def is_worktree_dirty(worktree_path: str) -> bool:
    """Return True if the worktree has uncommitted or untracked changes."""
    res = run_git(["-C", worktree_path, "status", "--porcelain"], check=False)
    return bool(res.stdout.strip())


def check_patch_equivalence(base_branch: str, branch: BranchRef, cwd: Optional[str] = None) -> tuple[bool, bool]:
    """Check if branch was rebase-merged or squash-merged into base_branch offline.

    Returns (is_rebase_merged, is_squash_merged).
    """
    mb_res = run_git(["merge-base", base_branch, branch.sha], cwd=cwd, check=False)
    if mb_res.returncode != 0:
        return (False, False)
    merge_base = mb_res.stdout.strip()
    if not merge_base or merge_base == branch.sha:
        return (False, False)

    # 1. Rebase / cherry-pick check: every commit in merge_base..branch has '-' in git cherry
    cherry_res = run_git(["cherry", base_branch, branch.sha], cwd=cwd, check=False)
    if cherry_res.returncode == 0:
        lines = [ln for ln in cherry_res.stdout.splitlines() if ln.strip()]
        if lines and all(ln.startswith("- ") for ln in lines):
            return (True, False)
        # Single-commit branch already checked by git cherry; virtual squash has identical patch
        if len(lines) <= 1:
            return (False, False)

    # 2. Virtual squash commit check: commit-tree branch^{tree} -p merge_base
    tree_res = run_git(["commit-tree", f"{branch.sha}^{{tree}}", "-p", merge_base, "-m", "reap-squash-probe"], cwd=cwd, check=False)
    if tree_res.returncode != 0:
        return (False, False)
    virtual_sha = tree_res.stdout.strip()
    if not virtual_sha:
        return (False, False)

    sq_res = run_git(["cherry", base_branch, virtual_sha], cwd=cwd, check=False)
    if sq_res.returncode == 0:
        lines = [ln for ln in sq_res.stdout.splitlines() if ln.strip()]
        if len(lines) == 1 and lines[0].startswith("- "):
            return (False, True)

    return (False, False)


def collect_evidence(
    base_branch: str,
    branches: list[BranchRef],
    skip_names: set[str],
    pr_map: dict[str, PRInfo],
    cwd: Optional[str] = None,
) -> dict[str, BranchEvidence]:
    """Collect merge evidence for candidate branches using batched ancestry + parallel patch-id checks."""
    merged_set = get_merged_branches(base_branch, cwd=cwd)
    evidence: dict[str, BranchEvidence] = {}
    need_patch: list[BranchRef] = []

    def validated_pr(branch: BranchRef) -> PRInfo | None:
        pr = pr_map.get(branch.name)
        if pr is None or pr.head_sha != branch.sha or pr.base_ref != base_branch:
            return None
        if pr.state == "MERGED":
            if not pr.merge_sha or run_git(["merge-base", "--is-ancestor", pr.merge_sha, base_branch], cwd=cwd, check=False).returncode != 0:
                # Local base is stale or the merge was into unrelated history.
                return None
        return pr

    for b in branches:
        if b.name in skip_names:
            continue
        if b.name in merged_set:
            evidence[b.name] = BranchEvidence(
                is_ancestor=True,
                pr_info=validated_pr(b),
            )
        else:
            need_patch.append(b)

    if need_patch:
        workers = min(12, len(need_patch))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = pool.map(lambda br: check_patch_equivalence(base_branch, br, cwd=cwd), need_patch)
            for b, (is_reb, is_sq) in zip(need_patch, results):
                evidence[b.name] = BranchEvidence(
                    is_ancestor=False,
                    is_squash_merged=is_sq,
                    is_rebase_merged=is_reb,
                    pr_info=validated_pr(b),
                )
    return evidence


def execute_reap(
    deletions: list[tuple[BranchRef, bool]],
    cwd: Optional[str] = None,
) -> tuple[list[str], list[str]]:
    """Remove worktrees (if requested) and delete branches, saving an undo snapshot."""
    if not deletions:
        return ([], [])

    git_dir = get_git_dir(cwd=cwd)
    undo_path = git_dir / "git-reap-undo.json"
    undo_records: list[dict[str, Optional[str]]] = []
    deleted: list[str] = []
    errors: list[str] = []

    for branch, remove_wt in deletions:
        current = run_git(["rev-parse", "--verify", f"refs/heads/{branch.name}"], cwd=cwd, check=False)
        if current.returncode != 0 or current.stdout.strip() != branch.sha:
            errors.append(f"Branch {branch.name} changed since planning; skipping deletion.")
            continue
        if remove_wt and branch.worktree_path and not branch.is_head:
            wt_res = run_git(["worktree", "remove", branch.worktree_path], cwd=cwd, check=False)
            if wt_res.returncode != 0:
                errors.append(f"Failed to remove worktree {branch.worktree_path}: {wt_res.stderr.strip()}")
                continue

        del_res = run_git(["branch", "-D", branch.name], cwd=cwd, check=False)
        if del_res.returncode != 0:
            errors.append(f"Failed to delete branch {branch.name}: {del_res.stderr.strip()}")
            continue

        deleted.append(branch.name)
        undo_records.append(
            {
                "name": branch.name,
                "sha": branch.sha,
                "upstream": branch.upstream,
            }
        )

    if undo_records:
        payload = {
            "timestamp": int(time.time()),
            "branches": undo_records,
        }
        undo_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    return (deleted, errors)


def undo_last_reap(cwd: Optional[str] = None) -> tuple[list[str], list[str]]:
    """Restore branches from the most recent git-reap-undo.json snapshot."""
    git_dir = get_git_dir(cwd=cwd)
    undo_path = git_dir / "git-reap-undo.json"
    if not undo_path.exists():
        return ([], ["No undo snapshot found (.git/git-reap-undo.json)."])

    payload = json.loads(undo_path.read_text(encoding="utf-8"))
    restored: list[str] = []
    errors: list[str] = []
    for item in payload.get("branches", []):
        name = item["name"]
        sha = item["sha"]
        res = run_git(["branch", name, sha], cwd=cwd, check=False)
        if res.returncode != 0:
            errors.append(f"Could not restore {name}@{sha[:7]}: {res.stderr.strip()}")
            continue
        if item.get("upstream"):
            run_git(["branch", "--set-upstream-to", item["upstream"], name], cwd=cwd, check=False)
        restored.append(name)

    if not errors:
        undo_path.unlink(missing_ok=True)
    return (restored, errors)
