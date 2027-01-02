"""Batched GitHub PR lookup via gh CLI (optional, graceful fallback)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Optional

from .git_ops import run_git
from .models import PRInfo

_GITHUB_REMOTE_RE = re.compile(r"github\.com[:/](?P<owner>[^/]+)/(?P<repo>[^/.]+?)(?:\.git)?$")


def parse_github_repo(cwd: Optional[str] = None) -> Optional[tuple[str, str]]:
    """Extract (owner, repo) from origin remote URL if it points to GitHub."""
    res = run_git(["remote", "get-url", "origin"], cwd=cwd, check=False)
    if res.returncode != 0:
        return None
    url = res.stdout.strip()
    m = _GITHUB_REMOTE_RE.search(url)
    if not m:
        return None
    return (m.group("owner"), m.group("repo"))


def fetch_pr_states(
    branch_names: list[str],
    cwd: Optional[str] = None,
) -> dict[str, PRInfo]:
    """Fetch PR states for candidate branches in a single batched GraphQL call.

    Returns an empty dict if gh CLI is missing, unauthenticated, offline, or not a GitHub repo.
    """
    if not branch_names or shutil.which("gh") is None:
        return {}

    repo_ids = parse_github_repo(cwd=cwd)
    if repo_ids is None:
        return {}

    owner, repo = repo_ids
    # Fetch up to 100 most recently updated PRs in one GraphQL call (O(1) API roundtrip)
    query = """
    query($owner: String!, $repo: String!) {
      repository(owner: $owner, name: $repo) {
        pullRequests(first: 100, orderBy: {field: UPDATED_AT, direction: DESC}) {
          nodes {
            number
            state
            headRefName
            headRefOid
            baseRefName
            mergeCommit { oid }
            url
          }
        }
      }
    }
    """
    proc = subprocess.run(
        [
            "gh",
            "api",
            "graphql",
            "-f",
            f"query={query}",
            "-f",
            f"owner={owner}",
            "-f",
            f"repo={repo}",
        ],
        cwd=cwd,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
    )
    if proc.returncode != 0:
        return {}

    try:
        data = json.loads(proc.stdout)
        nodes = data["data"]["repository"]["pullRequests"]["nodes"]
    except (KeyError, TypeError, json.JSONDecodeError):
        return {}

    wanted = set(branch_names)
    pr_map: dict[str, PRInfo] = {}
    for node in nodes:
        head_ref = node.get("headRefName")
        if not head_ref or head_ref not in wanted:
            continue
        # Keep the most recent PR per branch (nodes are ordered DESC by UPDATED_AT)
        if head_ref not in pr_map:
            pr_map[head_ref] = PRInfo(
                number=int(node["number"]),
                state=str(node["state"]),
                head_ref=head_ref,
                url=str(node.get("url", "")),
                head_sha=str(node.get("headRefOid") or ""),
                base_ref=str(node.get("baseRefName") or ""),
                merge_sha=str((node.get("mergeCommit") or {}).get("oid") or ""),
            )
    return pr_map
