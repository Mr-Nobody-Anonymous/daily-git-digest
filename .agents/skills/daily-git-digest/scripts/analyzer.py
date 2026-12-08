"""Commit analysis, Conventional Commits parsing, self-audit checks, and optional GitHub activity."""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from git_utils import commit_exists, parse_github_owner_repo

CATEGORIES: List[Tuple[str, str, List[str]]] = [
    ("features", "🚀 Features & Enhancements", [r"^(?:feat|feature)(?:\([^)\r\n]+\))?!?:"]),
    ("fixes", "🐛 Bug Fixes", [r"^(?:fix|bugfix|hotfix)(?:\([^)\r\n]+\))?!?:"]),
    ("security", "🔒 Security", [r"^(?:sec|security)(?:\([^)\r\n]+\))?!?:"]),
    ("reverts", "⏪ Reverts", [r"^revert(?:\([^)\r\n]+\))?!?:", r'^Revert\s+"']),
    ("refactor", "♻️ Refactoring & Performance", [r"^(?:refactor|perf|style)(?:\([^)\r\n]+\))?!?:"]),
    ("tests", "🧪 Tests & Coverage", [r"^tests?(?:\([^)\r\n]+\))?!?:"]),
    ("docs", "📚 Documentation & Guides", [r"^docs?(?:\([^)\r\n]+\))?!?:"]),
    ("chores", "🔧 Maintenance & Chores", [r"^(?:chore|build|ci|deps|ops)(?:\([^)\r\n]+\))?!?:"]),
    ("merges", "🔀 Merges & Pull Requests", [r"^Merge\s+(?:pull\s+request|branch|remote-tracking\s+branch|tag)\b"]),
]

_CONVENTIONAL_RE = re.compile(
    r"^(?P<type>[a-zA-Z][a-zA-Z0-9_-]*)(?:\((?P<scope>[^)\r\n]+)\))?(?P<bang>!)?:\s*(?P<desc>.+)$"
)
_BREAKING_FOOTER_RE = re.compile(r"^BREAKING[ -]CHANGE:\s*(.+)$", re.MULTILINE)
_PR_MERGE_RE = re.compile(r"^Merge pull request #(\d+)\s+from\s+(\S+)", re.IGNORECASE)
_SQUASH_PR_RE = re.compile(r"\(#(\d+)\)\s*$")
_CLOSES_ISSUE_RE = re.compile(
    r"\b(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)\s+(?:#|GH-)(\d+)\b",
    re.IGNORECASE,
)
_HASH_REF_RE = re.compile(r"(?<![A-Za-z0-9/])(?:#|GH-)(\d+)\b")
_JIRA_REF_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,9}-\d+)\b")
_WIP_FIXUP_RE = re.compile(r"^(?:WIP\b|fixup!|squash!|amend!)", re.IGNORECASE)

_AUTOMATED_SUBJECT_PATTERNS = [
    re.compile(r"^docs:\s+update daily git digest(?:\s+and release notes)?\s*(?:\[skip ci\])?$", re.IGNORECASE),
    re.compile(r"\[skip digest\]", re.IGNORECASE),
]


def is_automated_digest_commit(commit: Dict[str, Any]) -> bool:
    """Return True if commit is a bot/automated daily-git-digest commit."""
    subj = commit.get("subject", "")
    author = commit.get("author", "").lower()
    if "[skip digest]" in subj.lower():
        return True
    for pat in _AUTOMATED_SUBJECT_PATTERNS:
        if pat.search(subj):
            if author in {"github-actions[bot]", "daily-git-digest", "actions-user"} or "[skip ci]" in subj.lower():
                return True
    return False


def filter_commits(
    commits: List[Dict[str, Any]],
    skip_automated: bool = False,
    exclude_authors: Optional[List[str]] = None,
    exclude_subjects: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Filter out automated digest or explicitly ignored commits."""
    author_set = {
        part.strip().lower()
        for entry in (exclude_authors or [])
        for part in entry.split(",")
        if part.strip()
    }
    subj_regexes = [re.compile(p, re.IGNORECASE) for p in (exclude_subjects or []) if p.strip()]

    kept: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []

    for c in commits:
        if skip_automated and is_automated_digest_commit(c):
            skipped.append(c)
            continue
        if c.get("author", "").lower() in author_set:
            skipped.append(c)
            continue
        if any(rx.search(c.get("subject", "")) for rx in subj_regexes):
            skipped.append(c)
            continue
        kept.append(c)

    return kept, skipped


def enrich_commit(commit: Dict[str, Any]) -> Dict[str, Any]:
    """Parse conventional metadata, breaking changes, PRs, and issue/ticket references."""
    subj = commit.get("subject", "")
    body = commit.get("body", "")
    full_text = f"{subj}\n{body}".strip()

    conv_match = _CONVENTIONAL_RE.match(subj)
    conv_type: Optional[str] = None
    scope: Optional[str] = None
    has_bang = False
    clean_desc = subj

    if conv_match:
        conv_type = conv_match.group("type").lower()
        scope = conv_match.group("scope")
        has_bang = bool(conv_match.group("bang"))
        clean_desc = conv_match.group("desc").strip()

    breaking_footer = _BREAKING_FOOTER_RE.search(body)
    is_breaking = has_bang or bool(breaking_footer)
    breaking_note = breaking_footer.group(1).strip() if breaking_footer else (clean_desc if has_bang else "")

    pr_numbers: List[str] = []
    merge_pr_m = _PR_MERGE_RE.match(subj)
    if merge_pr_m:
        pr_numbers.append(merge_pr_m.group(1))
    squash_pr_m = _SQUASH_PR_RE.search(subj)
    if squash_pr_m and squash_pr_m.group(1) not in pr_numbers:
        pr_numbers.append(squash_pr_m.group(1))

    closed_issues = sorted(set(_CLOSES_ISSUE_RE.findall(full_text)), key=int)
    hash_refs = sorted(set(_HASH_REF_RE.findall(full_text)), key=int)
    jira_refs = sorted(set(_JIRA_REF_RE.findall(full_text)))

    enriched = dict(commit)
    enriched.update(
        {
            "conv_type": conv_type,
            "scope": scope,
            "clean_subject": clean_desc,
            "is_conventional": conv_match is not None,
            "is_breaking": is_breaking,
            "breaking_note": breaking_note,
            "pr_numbers": pr_numbers,
            "closed_issues": closed_issues,
            "ticket_refs": [f"#{n}" for n in hash_refs] + jira_refs,
            "is_wip": bool(_WIP_FIXUP_RE.match(subj)),
        }
    )
    return enriched


def categorize_commits(
    commits: List[Dict[str, Any]],
) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Enrich and group commits by category while collecting breaking changes."""
    categorized: Dict[str, List[Dict[str, Any]]] = {cat[0]: [] for cat in CATEGORIES}
    other_commits: List[Dict[str, Any]] = []
    breaking_commits: List[Dict[str, Any]] = []

    for raw in commits:
        c = enrich_commit(raw)
        if c["is_breaking"]:
            breaking_commits.append(c)

        subj = c["subject"]
        matched = False
        for cat_key, _, patterns in CATEGORIES:
            for pattern in patterns:
                if re.search(pattern, subj, re.IGNORECASE):
                    categorized[cat_key].append(c)
                    matched = True
                    break
            if matched:
                break
        if not matched:
            other_commits.append(c)

    return categorized, other_commits, breaking_commits


def run_self_audit(
    repo_path: str,
    commits: List[Dict[str, Any]],
    categorized: Dict[str, List[Dict[str, Any]]],
    other: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Run gapless verification, git ODB hash checks, and commit hygiene metrics."""
    cat_total = sum(len(items) for items in categorized.values()) + len(other)
    gapless_ok = cat_total == len(commits)

    missing_hashes = [
        c["short_hash"] for c in commits if not commit_exists(repo_path, c["full_hash"])
    ]
    wip_commits = [c["short_hash"] for c in commits if c.get("is_wip")]

    all_enriched = [c for items in categorized.values() for c in items] + other
    conventional_count = sum(1 for c in all_enriched if c.get("is_conventional") or c.get("is_merge"))
    ticketed_count = sum(1 for c in all_enriched if c.get("ticket_refs") or c.get("pr_numbers"))

    total = len(commits)
    conventional_pct = round(100.0 * conventional_count / total, 1) if total else 100.0
    ticket_pct = round(100.0 * ticketed_count / total, 1) if total else 0.0

    warnings: List[str] = []
    if not gapless_ok:
        warnings.append(f"Categorized count ({cat_total}) differs from fetched commits ({total}).")
    if missing_hashes:
        warnings.append(f"Unresolvable commit hashes in git ODB: {', '.join(missing_hashes)}.")
    if wip_commits:
        warnings.append(f"WIP/fixup commits detected: {', '.join(wip_commits)}.")

    return {
        "passed": gapless_ok and not missing_hashes,
        "gapless_verified": gapless_ok,
        "hashes_verified": len(missing_hashes) == 0,
        "missing_hashes": missing_hashes,
        "wip_commits": wip_commits,
        "conventional_count": conventional_count,
        "conventional_pct": conventional_pct,
        "ticketed_count": ticketed_count,
        "ticket_pct": ticket_pct,
        "warnings": warnings,
    }


def _resolve_github_token() -> Optional[str]:
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _gh_get_json(url: str, token: Optional[str]) -> Tuple[Optional[Any], Optional[str]]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "daily-git-digest",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace")), None
    except urllib.error.HTTPError as exc:
        return None, f"GitHub API HTTP {exc.code}"
    except Exception as exc:
        return None, f"GitHub API unavailable ({exc})"


def fetch_github_activity(
    remote_web_url: Optional[str],
    since_iso: Optional[str],
    token: Optional[str] = None,
) -> Dict[str, Any]:
    """Query GitHub REST API for recent merged PRs, open PRs, issues, and workflow runs."""
    owner_repo = parse_github_owner_repo(remote_web_url)
    if not owner_repo:
        return {"enabled": False, "reason": "Remote origin is not a GitHub repository."}

    owner, repo = owner_repo
    tok = token if token is not None else _resolve_github_token()
    api_base = f"https://api.github.com/repos/{owner}/{repo}"

    since_dt: Optional[datetime.datetime] = None
    if since_iso:
        try:
            since_dt = datetime.datetime.fromisoformat(since_iso.replace("Z", "+00:00"))
            if since_dt.tzinfo is None:
                since_dt = since_dt.replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            since_dt = None

    errors: List[str] = []

    open_prs_raw, err1 = _gh_get_json(f"{api_base}/pulls?state=open&per_page=20", tok)
    if err1:
        errors.append(err1)
    open_prs = []
    if isinstance(open_prs_raw, list):
        for pr in open_prs_raw:
            open_prs.append(
                {
                    "number": pr.get("number"),
                    "title": pr.get("title", ""),
                    "author": (pr.get("user") or {}).get("login", "unknown"),
                    "draft": bool(pr.get("draft")),
                    "url": pr.get("html_url", ""),
                    "updated_at": pr.get("updated_at", ""),
                }
            )

    closed_prs_raw, err2 = _gh_get_json(
        f"{api_base}/pulls?state=closed&sort=updated&direction=desc&per_page=30", tok
    )
    if err2 and err2 not in errors:
        errors.append(err2)
    merged_prs = []
    if isinstance(closed_prs_raw, list):
        for pr in closed_prs_raw:
            merged_at = pr.get("merged_at")
            if not merged_at:
                continue
            if since_dt:
                try:
                    mdt = datetime.datetime.fromisoformat(merged_at.replace("Z", "+00:00"))
                    if mdt < since_dt:
                        continue
                except ValueError:
                    pass
            merged_prs.append(
                {
                    "number": pr.get("number"),
                    "title": pr.get("title", ""),
                    "author": (pr.get("user") or {}).get("login", "unknown"),
                    "url": pr.get("html_url", ""),
                    "merged_at": merged_at,
                }
            )

    issues_url = f"{api_base}/issues?state=all&per_page=30"
    if since_dt:
        issues_url += f"&since={since_dt.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}"
    issues_raw, err3 = _gh_get_json(issues_url, tok)
    if err3 and err3 not in errors:
        errors.append(err3)
    issues = []
    if isinstance(issues_raw, list):
        for item in issues_raw:
            if "pull_request" in item:
                continue
            issues.append(
                {
                    "number": item.get("number"),
                    "title": item.get("title", ""),
                    "state": item.get("state", ""),
                    "author": (item.get("user") or {}).get("login", "unknown"),
                    "url": item.get("html_url", ""),
                }
            )

    runs_raw, err4 = _gh_get_json(f"{api_base}/actions/runs?per_page=5", tok)
    if err4 and err4 not in errors:
        errors.append(err4)
    workflow_runs = []
    if isinstance(runs_raw, dict):
        for r in runs_raw.get("workflow_runs", [])[:5]:
            workflow_runs.append(
                {
                    "name": r.get("name", ""),
                    "status": r.get("status", ""),
                    "conclusion": r.get("conclusion") or "pending",
                    "url": r.get("html_url", ""),
                }
            )

    return {
        "enabled": True,
        "owner": owner,
        "repo": repo,
        "open_prs": open_prs,
        "merged_prs": merged_prs,
        "issues": issues,
        "workflow_runs": workflow_runs,
        "errors": errors,
    }
