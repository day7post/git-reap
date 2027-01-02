"""Pure, deterministic planning engine for git-reap."""

from __future__ import annotations

import fnmatch
from typing import Iterable

from .models import (
    BranchEvidence,
    BranchRef,
    KeepReason,
    PlannedAction,
    ReapPlan,
    ReapReason,
)


def is_protected(branch_name: str, patterns: Iterable[str]) -> bool:
    """Return True if branch_name matches any glob pattern."""
    return any(fnmatch.fnmatchcase(branch_name, pat) for pat in patterns)


def build_reap_plan(
    base_branch: str,
    branches: list[BranchRef],
    evidence_map: dict[str, BranchEvidence],
    protected_patterns: Iterable[str],
    include_closed: bool = False,
    remove_worktrees: bool = False,
    force_worktrees: bool = False,
) -> ReapPlan:
    """Classify every local branch into delete vs keep with explicit safety invariants."""
    plan = ReapPlan(base_branch=base_branch)
    patterns = tuple(protected_patterns)

    for b in branches:
        # Invariant 1: Never delete HEAD
        if b.is_head:
            plan.to_keep.append(PlannedAction(branch=b, delete=False, reason=KeepReason.CURRENT_BRANCH.value))
            continue

        # Invariant 2: Never delete base branch
        if b.name == base_branch:
            plan.to_keep.append(PlannedAction(branch=b, delete=False, reason=KeepReason.BASE_BRANCH.value))
            continue

        # Invariant 3: Never delete protected branches
        if is_protected(b.name, patterns):
            plan.to_keep.append(PlannedAction(branch=b, delete=False, reason=KeepReason.PROTECTED_PATTERN.value))
            continue

        ev = evidence_map.get(b.name, BranchEvidence())
        pr_url = ev.pr_info.url if ev.pr_info else None
        # A reused branch name is not merge proof. The published PR must describe this exact tip and target.
        pr_matches_tip = bool(ev.pr_info and ev.pr_info.head_sha == b.sha and ev.pr_info.base_ref == base_branch)

        # Determine merge proof
        reap_reason: ReapReason | None = None
        if ev.is_ancestor:
            reap_reason = ReapReason.MERGED_ANCESTRY
        elif ev.is_squash_merged:
            reap_reason = ReapReason.SQUASH_MERGED
        elif ev.is_rebase_merged:
            reap_reason = ReapReason.REBASE_MERGED
        elif pr_matches_tip and ev.pr_info and ev.pr_info.state == "MERGED" and ev.pr_info.merge_sha:
            reap_reason = ReapReason.PR_MERGED
        elif include_closed and b.upstream_gone and pr_matches_tip and ev.pr_info and ev.pr_info.state == "CLOSED":
            reap_reason = ReapReason.PR_CLOSED_GONE

        if reap_reason is None:
            if b.upstream_gone and ev.pr_info and ev.pr_info.state == "CLOSED":
                plan.to_keep.append(
                    PlannedAction(
                        branch=b,
                        delete=False,
                        reason=KeepReason.CLOSED_UNMERGED.value,
                        pr_url=pr_url,
                    )
                )
                plan.warnings.append(
                    f"Branch '{b.name}' has a closed unmerged PR (#{ev.pr_info.number}); pass --include-closed to reap."
                )
            else:
                plan.to_keep.append(
                    PlannedAction(
                        branch=b,
                        delete=False,
                        reason=KeepReason.UNMERGED.value,
                        pr_url=pr_url,
                    )
                )
            continue

        # Invariant 4: Worktree safety
        if b.worktree_path:
            if not remove_worktrees:
                plan.to_keep.append(
                    PlannedAction(
                        branch=b,
                        delete=False,
                        reason=KeepReason.DIRTY_WORKTREE.value if b.worktree_dirty else "active-worktree",
                        pr_url=pr_url,
                    )
                )
                plan.warnings.append(
                    f"Branch '{b.name}' is checked out in worktree '{b.worktree_path}'; pass --worktrees to remove."
                )
                continue
            if b.worktree_dirty and not force_worktrees:
                plan.to_keep.append(
                    PlannedAction(
                        branch=b,
                        delete=False,
                        reason=KeepReason.DIRTY_WORKTREE.value,
                        pr_url=pr_url,
                    )
                )
                plan.warnings.append(
                    f"Worktree '{b.worktree_path}' for '{b.name}' has uncommitted changes; skipping."
                )
                continue

        plan.to_delete.append(
            PlannedAction(
                branch=b,
                delete=True,
                reason=reap_reason.value,
                remove_worktree=bool(b.worktree_path and remove_worktrees),
                pr_url=pr_url,
            )
        )

    return plan
