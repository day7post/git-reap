"""CLI entrypoint for git-reap."""

from __future__ import annotations

from dataclasses import replace
import argparse
import json
import os
import sys
from typing import Optional

from . import __version__
from .git_ops import (
    DEFAULT_PROTECTED_PATTERNS,
    GitError,
    collect_evidence,
    detect_base_branch,
    execute_reap,
    is_worktree_dirty,
    list_branches,
    undo_last_reap,
)
from .github_ops import fetch_pr_states
from .models import BranchRef, ReapPlan
from .planner import build_reap_plan, is_protected


def _use_color() -> bool:
    return sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def _style(text: str, code: str, enabled: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if enabled else text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="git-reap",
        description="Safely reap local Git branches & worktrees after squash, rebase, or regular PR merges.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("command", nargs="?", choices=["scan", "undo"], default="scan", help="Action to run (default: scan)")
    parser.add_argument("--apply", action="store_true", help="Actually delete branches/worktrees (default is dry-run)")
    parser.add_argument("--base", help="Base branch to compare against (auto-detected if omitted)")
    parser.add_argument("--offline", action="store_true", help="Skip GitHub PR lookup; use local git ancestry & patch-id only")
    parser.add_argument("--worktrees", action="store_true", help="Also remove clean git worktrees of reaped branches")
    parser.add_argument("--force-worktrees", action="store_true", help="Allow removing dirty worktrees (use with --worktrees)")
    parser.add_argument("--include-closed", action="store_true", help="Also reap [gone] branches whose GitHub PR was closed without merge")
    parser.add_argument("--protect", action="append", default=[], help="Additional glob pattern of branches to protect (repeatable)")
    parser.add_argument("--json", action="store_true", dest="json_output", help="Emit machine-readable JSON output")
    parser.add_argument("-C", "--cwd", dest="cwd", help="Run as if git was started in this directory")
    return parser


def _plan_to_dict(plan: ReapPlan, applied: bool, deleted: list[str], errors: list[str]) -> dict:
    return {
        "base_branch": plan.base_branch,
        "applied": applied,
        "to_delete": [
            {
                "name": a.branch.name,
                "sha": a.branch.sha,
                "reason": a.reason,
                "remove_worktree": a.remove_worktree,
                "worktree_path": a.branch.worktree_path,
                "pr_url": a.pr_url,
            }
            for a in plan.to_delete
        ],
        "to_keep": [
            {
                "name": a.branch.name,
                "reason": a.reason,
                "pr_url": a.pr_url,
            }
            for a in plan.to_keep
        ],
        "warnings": plan.warnings,
        "deleted": deleted,
        "errors": errors,
    }


def _print_human(plan: ReapPlan, applied: bool, deleted: list[str], errors: list[str]) -> None:
    color = _use_color()
    mode = _style("APPLY", "31;1", color) if applied else _style("DRY-RUN", "36;1", color)
    print(f"[{mode}] Base branch: {_style(plan.base_branch, '1', color)}")

    if not plan.to_delete:
        print(_style("No merged branches to reap.", "32", color))
    else:
        print(f"\nReapable branches ({len(plan.to_delete)}):")
        for action in plan.to_delete:
            wt = f" [worktree: {action.branch.worktree_path}]" if action.remove_worktree else ""
            pr = f" ({action.pr_url})" if action.pr_url else ""
            tag = _style(action.reason, "33", color)
            print(f"  - {action.branch.name}  [{tag}]{wt}{pr}")

    if plan.warnings:
        print("\nWarnings:")
        for w in plan.warnings:
            print(f"  ! {_style(w, '33', color)}")

    if applied:
        print(f"\nDeleted {len(deleted)} branch(es). Run `git-reap undo` to restore.")
        for err in errors:
            print(f"  ERROR: {_style(err, '31', color)}", file=sys.stderr)
    elif plan.to_delete:
        print("\nRun with --apply to delete these branches.")


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "undo":
            restored, errors = undo_last_reap(cwd=args.cwd)
            if args.json_output:
                print(json.dumps({"restored": restored, "errors": errors}, indent=2))
            else:
                if restored:
                    print(f"Restored {len(restored)} branch(es): {', '.join(restored)}")
                for err in errors:
                    print(f"ERROR: {err}", file=sys.stderr)
            return 1 if errors else 0

        branches = list_branches(cwd=args.cwd)
        base_branch = args.base or detect_base_branch(branches, cwd=args.cwd)
        protected = (*DEFAULT_PROTECTED_PATTERNS, *args.protect)

        skip_names = {
            b.name
            for b in branches
            if b.is_head or b.name == base_branch or is_protected(b.name, protected)
        }
        candidate_names = [b.name for b in branches if b.name not in skip_names]

        # Lazy dirty-worktree check only on candidate branches that have a worktree
        if args.worktrees and not args.force_worktrees:
            branches = [
                replace(b, worktree_dirty=True)
                if b.worktree_path and b.name not in skip_names and is_worktree_dirty(b.worktree_path)
                else b
                for b in branches
            ]

        pr_map = {} if args.offline else fetch_pr_states(candidate_names, cwd=args.cwd)
        evidence_map = collect_evidence(base_branch, branches, skip_names, pr_map, cwd=args.cwd)

        plan = build_reap_plan(
            base_branch=base_branch,
            branches=branches,
            evidence_map=evidence_map,
            protected_patterns=protected,
            include_closed=args.include_closed,
            remove_worktrees=args.worktrees,
            force_worktrees=args.force_worktrees,
        )

        deleted: list[str] = []
        errors: list[str] = []
        if args.apply and plan.to_delete:
            deletions = [(a.branch, a.remove_worktree) for a in plan.to_delete]
            deleted, errors = execute_reap(deletions, cwd=args.cwd)

        if args.json_output:
            print(json.dumps(_plan_to_dict(plan, args.apply, deleted, errors), indent=2))
        else:
            _print_human(plan, args.apply, deleted, errors)

        return 1 if errors else 0
    except GitError as exc:
        if args.json_output:
            print(json.dumps({"error": str(exc)}))
        else:
            print(f"git-reap error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
