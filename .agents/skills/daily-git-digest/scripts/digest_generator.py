#!/usr/bin/env python3
"""
Daily Git & Project Digest Generator
Audits one or more Git repositories, categorizes commits, computes diff churn & hygiene,
optionally fetches GitHub PR/issue activity, renders Markdown/JSON/HTML/Webhook digests,
updates rolling release notes cleanly, and persists incremental state.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from analyzer import (  # noqa: E402
    categorize_commits,
    fetch_github_activity,
    filter_commits,
    run_self_audit,
)
from git_utils import (  # noqa: E402
    commit_exists,
    discover_git_repos,
    fetch_commits,
    fetch_diff_and_churn_metrics,
    get_current_branch,
    get_head_hash,
    get_latest_tag,
    get_remote_web_url,
    get_repo_health,
    get_repo_name,
    get_tags_in_range,
    is_git_repo,
    scan_diff_hygiene,
)
from renderers import (  # noqa: E402
    DEFAULT_RELEASE_NOTES,
    build_webhook_payload,
    render_html_digest,
    render_json_digest,
    render_markdown_digest,
    send_webhook,
    update_release_notes,
)

STATE_FILE = ".digest_state.json"
CONFIG_FILE = ".digest_config.json"
DEFAULT_REPORTS_DIR = "reports"

DEFAULT_CONFIG_TEMPLATE: Dict[str, Any] = {
    "repos": ["."],
    "output_dir": "reports",
    "formats": ["markdown"],
    "skip_automated": True,
    "skip_if_empty": False,
    "merge_same_day": True,
    "update_release_notes": False,
    "audit_health": False,
    "scan_diffs": False,
    "include_github": False,
    "exclude_authors": [],
    "exclude_subjects": [],
    "top_files": 10,
    "timezone": "local",
}


def load_json_file(path: str) -> Dict[str, Any]:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_json_file(path: str, data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def current_now(tz_mode: str) -> datetime.datetime:
    if tz_mode == "utc":
        return datetime.datetime.now(datetime.timezone.utc)
    return datetime.datetime.now().astimezone()


def resolve_window(
    repo_path: str,
    repo_state: Dict[str, Any],
    args: argparse.Namespace,
    now_dt: datetime.datetime,
) -> Tuple[Optional[str], Optional[str], Optional[str], bool]:
    """Return (rev_range, since_iso, until_iso, no_new_commits) for a repository."""
    if args.range:
        return args.range, None, args.until, False

    if args.since_tag:
        tag = get_latest_tag(repo_path, args.branch or "HEAD")
        if tag:
            target = args.branch or "HEAD"
            return f"{tag}..{target}", None, args.until, False

    explicit_time = bool(args.since or args.until or args.days is not None or args.weekly)
    use_state = bool(args.since_last_run) and not explicit_time

    if use_state:
        last_hash = repo_state.get("last_commit_hash")
        if last_hash and commit_exists(repo_path, last_hash):
            head_hash = get_head_hash(repo_path, args.branch or "HEAD")
            if last_hash == head_hash:
                return None, None, None, True
            target = args.branch or "HEAD"
            return f"{last_hash}..{target}", None, None, False

    if args.since:
        return None, args.since, args.until, False

    lookback_days = 7 if args.weekly else (args.days if args.days is not None else 1)
    since_dt = (now_dt - datetime.timedelta(days=lookback_days)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return None, since_dt.isoformat(), args.until, False


def _prune_daily_commits(daily_map: Dict[str, List[str]], keep_days: int = 14) -> Dict[str, List[str]]:
    keys = sorted(daily_map.keys())
    if len(keys) <= keep_days:
        return daily_map
    trimmed = keys[-keep_days:]
    return {k: daily_map[k] for k in trimmed}


def audit_single_repository(
    repo_path: str,
    state: Dict[str, Any],
    is_single_repo: bool,
    args: argparse.Namespace,
    now_dt: datetime.datetime,
    date_str: str,
) -> Dict[str, Any]:
    """Audit a single git repository and return its structured report dict."""
    repo_abs = os.path.abspath(repo_path)
    repo_name = get_repo_name(repo_abs)
    branch = args.branch or get_current_branch(repo_abs)
    head_hash = get_head_hash(repo_abs, args.branch or "HEAD")
    remote_url = get_remote_web_url(repo_abs)

    repo_key = repo_abs
    if is_single_repo:
        repo_state = state
    else:
        repo_state = (state.get("repos") or {}).get(repo_key, {})

    rev_range, since_iso, until_iso, no_new = resolve_window(repo_abs, repo_state, args, now_dt)

    skipped_commits: List[Dict[str, Any]] = []
    if no_new:
        raw_commits: List[Dict[str, Any]] = []
    else:
        raw_commits = fetch_commits(
            repo_abs,
            rev_range=rev_range,
            since_iso=since_iso,
            until_iso=until_iso,
            branch=args.branch,
            all_branches=args.all_branches,
        )

    kept_commits, skipped_commits = filter_commits(
        raw_commits,
        skip_automated=args.skip_automated,
        exclude_authors=args.exclude_author,
        exclude_subjects=args.exclude_subject,
    )

    # Optionally merge earlier commits already audited on the same date during incremental runs
    merged_with_earlier = False
    is_incremental = (
        bool(args.since_last_run)
        and not args.range
        and not args.since
        and not args.until
        and args.days is None
        and not args.weekly
        and not args.since_tag
    )
    if args.merge_same_day and is_incremental and kept_commits:
        prior_hashes = (repo_state.get("daily_commits") or {}).get(date_str, [])
        if prior_hashes:
            existing_set = {c["full_hash"] for c in kept_commits}
            missing_prior = [h for h in prior_hashes if h not in existing_set and commit_exists(repo_abs, h)]
            if missing_prior:
                prior_commits = fetch_commits(repo_abs, hashes=missing_prior)
                prior_kept, _ = filter_commits(
                    prior_commits,
                    skip_automated=args.skip_automated,
                    exclude_authors=args.exclude_author,
                    exclude_subjects=args.exclude_subject,
                )
                combined_hashes = []
                seen_h = set()
                for c in kept_commits + prior_kept:
                    if c["full_hash"] not in seen_h:
                        seen_h.add(c["full_hash"])
                        combined_hashes.append(c["full_hash"])
                # Re-fetch combined hashes in commit-date descending order
                kept_commits = fetch_commits(repo_abs, hashes=combined_hashes)
                kept_commits.sort(key=lambda c: c.get("date", ""), reverse=True)
                merged_with_earlier = True

    categorized, other, breaking = categorize_commits(kept_commits)

    use_net_range = not skipped_commits and not merged_with_earlier and not args.all_branches
    metrics = fetch_diff_and_churn_metrics(
        repo_abs,
        kept_commits,
        rev_range=rev_range if use_net_range else None,
        use_net_range=use_net_range,
        top_n_files=args.top_files,
    )

    tags = get_tags_in_range(repo_abs, [c["full_hash"] for c in kept_commits])
    self_audit = run_self_audit(repo_abs, kept_commits, categorized, other)
    health = get_repo_health(repo_abs) if args.audit_health else None
    diff_hygiene = scan_diff_hygiene(repo_abs, kept_commits) if args.scan_diffs else None

    gh_since = since_iso
    if not gh_since and kept_commits:
        gh_since = kept_commits[-1].get("date")
    elif not gh_since:
        gh_since = (now_dt - datetime.timedelta(days=1)).isoformat()
    github = fetch_github_activity(remote_url, gh_since) if args.github else None

    return {
        "repo_path": repo_abs,
        "repo_name": repo_name,
        "branch": branch,
        "head_hash": head_hash,
        "remote_url": remote_url,
        "rev_range": rev_range,
        "since_iso": since_iso,
        "no_new_commits": no_new,
        "commits": kept_commits,
        "skipped_commits": skipped_commits,
        "categorized": categorized,
        "other": other,
        "breaking": breaking,
        "metrics": metrics,
        "tags": tags,
        "health": health,
        "diff_hygiene": diff_hygiene,
        "github": github,
        "self_audit": self_audit,
    }


def build_bundle(
    reports: List[Dict[str, Any]],
    date_str: str,
    now_dt: datetime.datetime,
    period_label: str,
) -> Dict[str, Any]:
    """Assemble multi-repository aggregate summary and report bundle."""
    all_authors = set()
    total_commits = 0
    total_files = 0
    total_ins = 0
    total_dels = 0
    total_breaking = 0
    all_audits_passed = True

    for r in reports:
        total_commits += len(r["commits"])
        st = r["metrics"]
        total_files += st["files_changed"]
        total_ins += st["insertions"]
        total_dels += st["deletions"]
        total_breaking += len(r["breaking"])
        for c in r["commits"]:
            all_authors.add(c["author"])
        if not r["self_audit"]["passed"]:
            all_audits_passed = False

    return {
        "schema_version": 2,
        "generated_at": now_dt.isoformat(),
        "date": date_str,
        "period_label": period_label,
        "summary": {
            "repositories_count": len(reports),
            "total_commits": total_commits,
            "unique_contributors": len(all_authors),
            "contributors": sorted(all_authors),
            "total_files_changed": total_files,
            "total_insertions": total_ins,
            "total_deletions": total_dels,
            "total_breaking": total_breaking,
            "all_audits_passed": all_audits_passed,
        },
        "repositories": reports,
    }


def _update_state_after_run(
    state: Dict[str, Any],
    reports: List[Dict[str, Any]],
    date_str: str,
    now_dt: datetime.datetime,
) -> Dict[str, Any]:
    updated = dict(state)
    updated["last_run_timestamp"] = now_dt.isoformat()
    updated["digests_generated_count"] = updated.get("digests_generated_count", 0) + 1

    if len(reports) == 1:
        r = reports[0]
        updated["last_commit_hash"] = r["head_hash"]
        daily = dict(updated.get("daily_commits") or {})
        daily[date_str] = [c["full_hash"] for c in r["commits"]]
        updated["daily_commits"] = _prune_daily_commits(daily)
    else:
        repos_map = dict(updated.get("repos") or {})
        for r in reports:
            prev = dict(repos_map.get(r["repo_path"]) or {})
            daily = dict(prev.get("daily_commits") or {})
            daily[date_str] = [c["full_hash"] for c in r["commits"]]
            prev["last_commit_hash"] = r["head_hash"]
            prev["daily_commits"] = _prune_daily_commits(daily)
            repos_map[r["repo_path"]] = prev
        updated["repos"] = repos_map
        if reports:
            updated["last_commit_hash"] = reports[0]["head_hash"]

    return updated


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Audit one or more Git repositories and generate daily/weekly digests & release notes."
    )
    parser.add_argument("--repo-path", nargs="+", default=None, help="One or more paths to git repositories.")
    parser.add_argument("--scan-dir", default=None, help="Parent directory to scan for git repositories.")
    parser.add_argument("--scan-depth", type=int, default=2, help="Directory depth for --scan-dir (default: 2).")
    parser.add_argument("--config", default=None, help="Path to JSON configuration file (.digest_config.json).")
    parser.add_argument("--init-config", action="store_true", help="Write a starter .digest_config.json and exit.")

    parser.add_argument("--output-dir", default=None, help="Directory to save digest reports (default: reports).")
    parser.add_argument("--state-file", default=None, help="Custom path to state JSON file.")
    parser.add_argument("--days", type=int, default=None, help="Explicit lookback window in days.")
    parser.add_argument("--since", default=None, help="Explicit start date/timestamp for git log.")
    parser.add_argument("--until", default=None, help="Explicit end date/timestamp for git log.")
    parser.add_argument("--range", default=None, help="Explicit git revision range (e.g. v1.0.0..HEAD).")
    parser.add_argument("--since-tag", action="store_true", help="Audit commits since latest reachable git tag.")
    parser.add_argument("--weekly", action="store_true", help="Generate a 7-day weekly rollup digest.")
    parser.add_argument("--branch", default=None, help="Specific branch/ref to audit.")
    parser.add_argument("--all-branches", action="store_true", help="Include commits across all branches.")

    parser.add_argument("--since-last-run", dest="since_last_run", action="store_true", default=None)
    parser.add_argument("--no-since-last-run", dest="since_last_run", action="store_false")
    parser.add_argument("--skip-automated", dest="skip_automated", action="store_true", default=None)
    parser.add_argument("--no-skip-automated", dest="skip_automated", action="store_false")
    parser.add_argument("--skip-if-empty", dest="skip_if_empty", action="store_true", default=None)
    parser.add_argument("--merge-same-day", dest="merge_same_day", action="store_true", default=None)
    parser.add_argument("--no-merge-same-day", dest="merge_same_day", action="store_false")

    parser.add_argument("--exclude-author", action="append", default=None, help="Exclude author name (repeatable).")
    parser.add_argument("--exclude-subject", action="append", default=None, help="Exclude subject regex (repeatable).")

    parser.add_argument("--update-release-notes", dest="update_release_notes", action="store_true", default=None)
    parser.add_argument("--release-notes-file", default=None, help="Custom RELEASE_NOTES.md path.")
    parser.add_argument("--release-version", default=None, help="Version heading for release notes (e.g. v1.2.0).")

    parser.add_argument(
        "--format",
        nargs="+",
        choices=["markdown", "json", "html", "slack", "discord", "all"],
        default=None,
        help="Output formats to generate (default: markdown).",
    )
    parser.add_argument("--top-files", type=int, default=None, help="Max hotspot files in churn table (default: 10).")
    parser.add_argument("--github", dest="github", action="store_true", default=None, help="Fetch GitHub PR/issue activity.")
    parser.add_argument("--audit-health", dest="audit_health", action="store_true", default=None, help="Include repo health summary.")
    parser.add_argument("--scan-diffs", dest="scan_diffs", action="store_true", default=None, help="Scan added diff lines for TODOs, secrets, and large files.")
    parser.add_argument("--webhook-url", default=None, help="Slack or Discord webhook URL to post summary.")
    parser.add_argument("--webhook-kind", choices=["auto", "slack", "discord"], default="auto")

    parser.add_argument("--timezone", choices=["local", "utc"], default=None, help="Clock timezone (local or utc).")
    parser.add_argument("--date", default=None, help="Override report date (YYYY-MM-DD).")
    parser.add_argument("--save-state", dest="save_state", action="store_true", default=True)
    parser.add_argument("--no-save-state", dest="save_state", action="store_false")
    parser.add_argument("--strict-audit", action="store_true", help="Exit 2 if self-audit fails or secrets are detected.")
    parser.add_argument("--dry-run", action="store_true", help="Print output to stdout without writing files.")
    return parser.parse_args(argv)


def _apply_config_defaults(args: argparse.Namespace) -> None:
    cfg_path = args.config
    if not cfg_path and os.path.exists(CONFIG_FILE):
        cfg_path = CONFIG_FILE
    elif not cfg_path and args.repo_path and len(args.repo_path) == 1:
        candidate = os.path.join(args.repo_path[0], CONFIG_FILE)
        if os.path.exists(candidate):
            cfg_path = candidate

    cfg = load_json_file(cfg_path) if cfg_path else {}

    if args.repo_path is None and not args.scan_dir:
        args.repo_path = cfg.get("repos") or ["."]
    if args.output_dir is None:
        args.output_dir = cfg.get("output_dir", DEFAULT_REPORTS_DIR)
    if args.since_last_run is None:
        args.since_last_run = cfg.get("since_last_run", True)
    if args.skip_automated is None:
        args.skip_automated = cfg.get("skip_automated", False)
    if args.skip_if_empty is None:
        args.skip_if_empty = cfg.get("skip_if_empty", False)
    if args.merge_same_day is None:
        args.merge_same_day = cfg.get("merge_same_day", True)
    if args.update_release_notes is None:
        args.update_release_notes = cfg.get("update_release_notes", False)
    if args.format is None:
        args.format = cfg.get("formats", ["markdown"])
    if args.top_files is None:
        args.top_files = int(cfg.get("top_files", 10))
    if args.github is None:
        args.github = bool(cfg.get("include_github", False))
    if args.audit_health is None:
        args.audit_health = bool(cfg.get("audit_health", False))
    if args.scan_diffs is None:
        args.scan_diffs = bool(cfg.get("scan_diffs", False))
    if args.timezone is None:
        args.timezone = cfg.get("timezone", "utc" if os.environ.get("CI") else "local")
    if args.exclude_author is None:
        args.exclude_author = list(cfg.get("exclude_authors", []))
    else:
        args.exclude_author = list(cfg.get("exclude_authors", [])) + list(args.exclude_author)
    if args.exclude_subject is None:
        args.exclude_subject = list(cfg.get("exclude_subjects", []))
    else:
        args.exclude_subject = list(cfg.get("exclude_subjects", [])) + list(args.exclude_subject)


def main(argv: Optional[List[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    args = parse_args(argv)

    if args.init_config:
        target_cfg = args.config or CONFIG_FILE
        save_json_file(target_cfg, DEFAULT_CONFIG_TEMPLATE)
        print(f"Created configuration file: {os.path.abspath(target_cfg)}")
        return 0

    _apply_config_defaults(args)

    target_repos: List[str] = []
    if args.scan_dir:
        discovered = discover_git_repos(args.scan_dir, max_depth=args.scan_depth)
        if not discovered:
            print(f"Error: No git repositories found under '{args.scan_dir}'.", file=sys.stderr)
            return 1
        target_repos.extend(discovered)
    if args.repo_path:
        for rp in args.repo_path:
            abs_rp = os.path.abspath(rp)
            if abs_rp not in target_repos:
                target_repos.append(abs_rp)

    valid_repos: List[str] = []
    for rp in target_repos:
        if not is_git_repo(rp):
            print(f"Error: '{rp}' is not a valid git repository.", file=sys.stderr)
            return 1
        valid_repos.append(rp)

    now_dt = current_now(args.timezone)
    date_str = args.date or now_dt.strftime("%Y-%m-%d")

    primary_repo = valid_repos[0]
    state_path = args.state_file or os.path.join(
        primary_repo if len(valid_repos) == 1 else os.getcwd(), STATE_FILE
    )
    state = load_json_file(state_path)

    reports = [
        audit_single_repository(rp, state, len(valid_repos) == 1, args, now_dt, date_str)
        for rp in valid_repos
    ]

    all_no_new = all(r["no_new_commits"] for r in reports)
    total_commits = sum(len(r["commits"]) for r in reports)
    total_skipped = sum(len(r["skipped_commits"]) for r in reports)

    if all_no_new and not args.weekly and not args.since_tag and not args.range and not args.since:
        print(
            f"Notice: No new commits since last digest run ({reports[0]['head_hash'][:8]})."
        )
        return 0

    if args.skip_if_empty and total_commits == 0:
        print(
            f"Notice: No substantive commits to report ({total_skipped} automated/excluded commit(s) skipped)."
        )
        return 0

    period_label = "Weekly" if args.weekly else "Daily"
    bundle = build_bundle(reports, date_str, now_dt, period_label)

    formats = set(args.format)
    if "all" in formats:
        formats = {"markdown", "json", "html", "slack"}

    md_content = render_markdown_digest(bundle) if "markdown" in formats else None
    json_content = render_json_digest(bundle) if "json" in formats else None
    html_content = render_html_digest(bundle) if "html" in formats else None

    webhook_kind = args.webhook_kind
    if webhook_kind == "auto":
        w_url = args.webhook_url or os.environ.get("DIGEST_WEBHOOK_URL", "")
        webhook_kind = "discord" if "discord.com" in w_url else "slack"

    if args.dry_run:
        if md_content is not None:
            print(md_content)
        elif json_content is not None:
            print(json_content)
        elif html_content is not None:
            print(html_content)
        elif "slack" in formats or "discord" in formats:
            kind = "discord" if "discord" in formats else "slack"
            print(json.dumps(build_webhook_payload(bundle, kind), indent=2))
        return 0

    base_out = args.output_dir
    if not os.path.isabs(base_out):
        base_out = os.path.join(primary_repo if len(valid_repos) == 1 else os.getcwd(), base_out)
    os.makedirs(base_out, exist_ok=True)

    prefix = "weekly-digest" if args.weekly else "daily-digest"
    if md_content is not None:
        md_path = os.path.join(base_out, f"{prefix}-{date_str}.md")
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(md_content)
        print(f"Generated markdown digest: {md_path}")

    if json_content is not None:
        json_path = os.path.join(base_out, f"{prefix}-{date_str}.json")
        with open(json_path, "w", encoding="utf-8") as f:
            f.write(json_content)
        print(f"Generated JSON digest: {json_path}")

    if html_content is not None:
        html_path = os.path.join(base_out, f"{prefix}-{date_str}.html")
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        print(f"Generated HTML digest: {html_path}")

    webhook_url = args.webhook_url or os.environ.get("DIGEST_WEBHOOK_URL")
    if webhook_url:
        payload = build_webhook_payload(bundle, webhook_kind)
        ok, info = send_webhook(webhook_url, payload)
        print(f"Webhook notification ({webhook_kind}): {'sent' if ok else 'failed'} ({info})")

    if args.update_release_notes:
        rn_target = args.release_notes_file or os.path.join(
            primary_repo if len(valid_repos) == 1 else os.getcwd(),
            DEFAULT_RELEASE_NOTES,
        )
        changed = update_release_notes(
            primary_repo,
            date_str,
            reports,
            release_notes_path=rn_target,
            release_version=args.release_version,
        )
        if changed:
            print(f"Updated release notes: {rn_target}")
        else:
            print(f"Notice: Release notes unchanged (no new features/fixes/breaking/security entries).")

    explicit_static = bool(args.range or args.since or args.until or args.days is not None or args.weekly or args.since_tag)
    if args.save_state and not explicit_static:
        new_state = _update_state_after_run(state, reports, date_str, now_dt)
        save_json_file(state_path, new_state)
        print(f"State persisted to {state_path}")

    if args.strict_audit:
        has_secrets = any(
            (r.get("diff_hygiene") or {}).get("potential_secrets") for r in reports
        )
        if not bundle["summary"]["all_audits_passed"] or has_secrets:
            print("Error: Strict audit failed (self-audit or secret check triggered).", file=sys.stderr)
            return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
