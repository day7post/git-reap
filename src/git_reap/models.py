"""Data models for git-reap."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class ReapReason(str, Enum):
    MERGED_ANCESTRY = "merged-ancestry"
    SQUASH_MERGED = "squash-merged"
    REBASE_MERGED = "rebase-merged"
    PR_MERGED = "pr-merged"
    PR_CLOSED_GONE = "pr-closed-gone"


class KeepReason(str, Enum):
    CURRENT_BRANCH = "current-branch"
    BASE_BRANCH = "base-branch"
    PROTECTED_PATTERN = "protected-pattern"
    DIRTY_WORKTREE = "dirty-worktree"
    UNMERGED = "unmerged"
    CLOSED_UNMERGED = "closed-unmerged"


@dataclass(frozen=True)
class BranchRef:
    name: str
    sha: str
    upstream: Optional[str] = None
    upstream_gone: bool = False
    is_head: bool = False
    worktree_path: Optional[str] = None
    worktree_dirty: bool = False


@dataclass(frozen=True)
class PRInfo:
    number: int
    state: str  # "MERGED", "CLOSED", "OPEN"
    head_ref: str
    url: str = ""
    head_sha: str = ""
    base_ref: str = ""
    merge_sha: str = ""


@dataclass(frozen=True)
class BranchEvidence:
    is_ancestor: bool = False
    is_squash_merged: bool = False
    is_rebase_merged: bool = False
    pr_info: Optional[PRInfo] = None


@dataclass(frozen=True)
class PlannedAction:
    branch: BranchRef
    delete: bool
    reason: str
    remove_worktree: bool = False
    pr_url: Optional[str] = None


@dataclass
class ReapPlan:
    base_branch: str
    to_delete: list[PlannedAction] = field(default_factory=list)
    to_keep: list[PlannedAction] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
