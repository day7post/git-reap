"""Property-based tests for git-reap planning invariants."""

from __future__ import annotations

import random

from git_reap.models import BranchEvidence, BranchRef, PRInfo
from git_reap.planner import build_reap_plan, is_protected


def _gen_random_case(rng: random.Random) -> tuple[
    str,
    list[BranchRef],
    dict[str, BranchEvidence],
    tuple[str, ...],
    bool,
    bool,
    bool,
]:
    names = ["main", "master", "develop", "release/v1", "feat/a", "feat/b", "fix/c", "wip/d"]
    n = rng.randint(1, len(names))
    chosen = rng.sample(names, n)
    head_idx = rng.randrange(n)
    base_branch = chosen[0]

    branches: list[BranchRef] = []
    evidence: dict[str, BranchEvidence] = {}
    for idx, name in enumerate(chosen):
        has_wt = rng.random() < 0.35
        dirty_wt = has_wt and (rng.random() < 0.5)
        branches.append(
            BranchRef(
                name=name,
                sha=f"{idx:040x}",
                upstream=f"origin/{name}" if rng.random() < 0.6 else None,
                upstream_gone=rng.random() < 0.5,
                is_head=(idx == head_idx),
                worktree_path=f"/tmp/wt-{idx}" if has_wt else None,
                worktree_dirty=dirty_wt,
            )
        )
        pr_state = rng.choice([None, "OPEN", "CLOSED", "MERGED"])
        pr_info = PRInfo(number=idx + 1, state=pr_state, head_ref=name, head_sha=f"{idx:040x}", base_ref=base_branch, merge_sha="a" * 40) if pr_state else None
        evidence[name] = BranchEvidence(
            is_ancestor=rng.random() < 0.25,
            is_squash_merged=rng.random() < 0.25,
            is_rebase_merged=rng.random() < 0.25,
            pr_info=pr_info,
        )

    protected = ("main", "master", "develop", "release/*")
    return (
        base_branch,
        branches,
        evidence,
        protected,
        rng.random() < 0.3,  # include_closed
        rng.random() < 0.5,  # remove_worktrees
        rng.random() < 0.2,  # force_worktrees
    )


def test_planner_safety_invariants_forall() -> None:
    """Verify all safety & partition invariants across 500 randomized repo states."""
    rng = random.Random(20261230)
    for _ in range(500):
        (
            base_branch,
            branches,
            evidence,
            protected,
            include_closed,
            remove_worktrees,
            force_worktrees,
        ) = _gen_random_case(rng)

        plan = build_reap_plan(
            base_branch=base_branch,
            branches=branches,
            evidence_map=evidence,
            protected_patterns=protected,
            include_closed=include_closed,
            remove_worktrees=remove_worktrees,
            force_worktrees=force_worktrees,
        )

        del_names = {a.branch.name for a in plan.to_delete}
        keep_names = {a.branch.name for a in plan.to_keep}
        all_names = {b.name for b in branches}

        # Partition completeness & disjointness
        assert del_names.isdisjoint(keep_names)
        assert del_names | keep_names == all_names

        for action in plan.to_delete:
            b = action.branch
            ev = evidence[b.name]
            # Invariant 1: HEAD never deleted
            assert not b.is_head
            # Invariant 2: Base branch never deleted
            assert b.name != base_branch
            # Invariant 3: Protected patterns never deleted
            assert not is_protected(b.name, protected)
            # Invariant 4: Worktree safety
            if b.worktree_path:
                assert remove_worktrees
                if b.worktree_dirty:
                    assert force_worktrees
            # Invariant 5: Positive merge proof required unless include_closed + gone + CLOSED
            has_merge_proof = (
                ev.is_ancestor
                or ev.is_squash_merged
                or ev.is_rebase_merged
                or (ev.pr_info is not None and ev.pr_info.state == "MERGED")
            )
            if not has_merge_proof:
                assert include_closed and b.upstream_gone and ev.pr_info is not None and ev.pr_info.state == "CLOSED"


def test_pr_name_alone_cannot_reap_new_commit_or_wrong_target() -> None:
    branch = BranchRef(name="feat/reused", sha="b" * 40, upstream_gone=True)
    for state in ("MERGED", "CLOSED"):
        for head, base in (("a" * 40, "main"), (branch.sha, "develop")):
            pr = PRInfo(number=1, state=state, head_ref=branch.name, head_sha=head, base_ref=base, merge_sha="c" * 40)
            plan = build_reap_plan("main", [branch], {branch.name: BranchEvidence(pr_info=pr)}, (), include_closed=True)
            assert not plan.to_delete and plan.to_keep
