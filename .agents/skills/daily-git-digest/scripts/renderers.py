"""Output renderers (Markdown, JSON, standalone HTML, Slack/Discord) and Release Notes updater."""

from __future__ import annotations

import html
import json
import os
import re
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from analyzer import CATEGORIES

DEFAULT_RELEASE_NOTES = "RELEASE_NOTES.md"


def _format_commit_link(short_hash: str, full_hash: str, remote_url: Optional[str]) -> str:
    if remote_url and full_hash:
        base = remote_url.rstrip("/")
        if "bitbucket.org" in base:
            return f"[`{short_hash}`]({base}/commits/{full_hash})"
        return f"[`{short_hash}`]({base}/commit/{full_hash})"
    return f"`{short_hash}`"


def _link_ticket_refs(text: str, remote_url: Optional[str]) -> str:
    """Link #123 / GH-123 references to the repository issue tracker when URL is known."""
    if not remote_url:
        return text
    base = remote_url.rstrip("/")

    def _replace(match: re.Match[str]) -> str:
        prefix = match.group(1)
        num = match.group(2)
        return f"{prefix}[#{num}]({base}/issues/{num})"

    # Skip references already inside markdown links like [#12](...)
    return re.sub(r"(^|[^\[A-Za-z0-9/])(?:#|GH-)(\d+)\b(?!\])", _replace, text)


def _format_commit_line(c: Dict[str, Any], remote_url: Optional[str], bold: bool = True) -> str:
    hash_part = _format_commit_link(c["short_hash"], c.get("full_hash", ""), remote_url)
    hash_badge = hash_part if remote_url else f"[{hash_part}]"
    subj_raw = c["subject"]
    subj = _link_ticket_refs(subj_raw, remote_url)
    subj_fmt = f"**{subj}**" if bold else subj

    # Preserve and link ticket/PR references detected only in commit body/footers
    extra_refs: List[str] = []
    for ref in c.get("ticket_refs", []):
        if ref not in subj_raw and ref.lstrip("#") not in subj_raw:
            extra_refs.append(_link_ticket_refs(ref, remote_url))

    tags: List[str] = []
    if c.get("is_breaking"):
        tags.append("`BREAKING`")
    if extra_refs:
        tags.append(f"({', '.join(extra_refs)})")
    tag_suffix = f" {' '.join(tags)}" if tags else ""
    return f"- {hash_badge} {subj_fmt}{tag_suffix} - *{c['author']}*"


def _append_repo_section(
    md: List[str],
    report: Dict[str, Any],
    is_multi: bool,
    top_files_limit: int = 10,
) -> None:
    repo_name = report["repo_name"]
    branch = report["branch"]
    commits = report["commits"]
    stats = report["metrics"]
    categorized = report["categorized"]
    other = report["other"]
    breaking = report["breaking"]
    remote_url = report.get("remote_url")
    tags = report.get("tags", [])
    github = report.get("github") or {}
    health = report.get("health")
    hygiene = report.get("diff_hygiene")
    audit = report["self_audit"]

    if is_multi:
        header_label = f"[{repo_name}]({remote_url})" if remote_url else repo_name
        md.append(f"## 📦 Repository: {header_label}")
        md.append(
            f"**Branch:** `{branch}` | **Commits:** {len(commits)} | "
            f"**Files Changed:** {stats['files_changed']} | "
            f"**Diff:** +{stats['insertions']} / -{stats['deletions']}"
        )
        if report.get("rev_range"):
            md.append(f" | **Range:** `{report['rev_range']}`")
        md.append("\n")

    if tags:
        tag_str = ", ".join(f"`{t['name']}`" for t in tags)
        md.append(f"**Tags in Window:** {tag_str}\n")

    if not commits:
        md.append("> [!NOTE]\n> No commits recorded in the audited period. Repository is up to date.\n")
    else:
        if breaking:
            md.append("> [!WARNING]")
            md.append("> **Breaking Changes Detected:**")
            for b in breaking:
                md.append(f"> {_format_commit_line(b, remote_url)}")
                if b.get("breaking_note") and b["breaking_note"] != b.get("clean_subject"):
                    md.append(f">   Note: {b['breaking_note']}")
            md.append("")

        h_lvl = "####" if is_multi else "###"
        for cat_key, cat_title, _ in CATEGORIES:
            items = categorized.get(cat_key, [])
            if items:
                md.append(f"{h_lvl} {cat_title}")
                for c in items:
                    md.append(_format_commit_line(c, remote_url, bold=True))
                md.append("")

        if other:
            md.append(f"{h_lvl} 📦 Other Changes")
            for c in other:
                md.append(_format_commit_line(c, remote_url, bold=False))
            md.append("")

        contributors = stats.get("contributors", [])
        if len(contributors) > 1 or (contributors and (stats["insertions"] or stats["deletions"])):
            md.append(f"{h_lvl} 👥 Contributor Activity")
            md.append("| Author | Commits | Files Touched | +Lines | -Lines |")
            md.append("| :--- | ---: | ---: | ---: | ---: |")
            for person in contributors:
                md.append(
                    f"| {person['author']} | {person['commits']} | {person['files_touched']} "
                    f"| +{person['insertions']} | -{person['deletions']} |"
                )
            md.append("")

        top_files = stats.get("top_files", [])[:top_files_limit]
        if top_files:
            md.append("<details>")
            md.append(f"<summary>🔥 Top {len(top_files)} Modified Files & Language Churn</summary>\n")
            md.append("| File | Touches | +Lines | -Lines | Total Churn |")
            md.append("| :--- | ---: | ---: | ---: | ---: |")
            for f in top_files:
                bin_tag = " (binary)" if f.get("is_binary") else ""
                md.append(
                    f"| `{f['path']}`{bin_tag} | {f['touches']} | +{f['insertions']} "
                    f"| -{f['deletions']} | {f['churn']} |"
                )
            extensions = stats.get("extensions", [])
            if extensions:
                md.append("\n**By File Type:** " + ", ".join(
                    f"`{e['ext']}` ({e['files']} {'file' if e['files'] == 1 else 'files'}, +{e['insertions']}/-{e['deletions']})"
                    for e in extensions
                ))
            md.append("\n</details>\n")

    if github.get("enabled"):
        h_lvl = "####" if is_multi else "###"
        md.append(f"{h_lvl} 🐙 GitHub Activity (`{github.get('owner')}/{github.get('repo')}`)")
        if github.get("errors"):
            md.append(f"> [!NOTE]\n> Partial GitHub data: {'; '.join(github['errors'])}\n")
        merged_prs = github.get("merged_prs", [])
        open_prs = github.get("open_prs", [])
        issues = github.get("issues", [])
        runs = github.get("workflow_runs", [])
        md.append(
            f"- **Merged PRs:** {len(merged_prs)} | **Open PRs:** {len(open_prs)} | "
            f"**Updated Issues:** {len(issues)}"
        )
        for pr in merged_prs[:10]:
            md.append(f"  - Merged [#{pr['number']}]({pr['url']}): {pr['title']} (*{pr['author']}*)")
        for pr in open_prs[:10]:
            draft_tag = " [draft]" if pr.get("draft") else ""
            md.append(f"  - Open [#{pr['number']}]({pr['url']}){draft_tag}: {pr['title']} (*{pr['author']}*)")
        for iss in issues[:10]:
            md.append(f"  - Issue [#{iss['number']}]({iss['url']}) [{iss['state']}]: {iss['title']}")
        if runs:
            summary_runs = ", ".join(f"{r['name']} ({r['conclusion'] or r['status']})" for r in runs[:5])
            md.append(f"- **Recent Workflows:** {summary_runs}")
        md.append("")

    if health is not None:
        h_lvl = "####" if is_multi else "###"
        md.append(f"{h_lvl} 🩺 Repository Health")
        tree_state = (
            "Clean working tree"
            if health["clean"]
            else f"Dirty ({health['staged']} staged, {health['modified']} modified, {health['untracked']} untracked)"
        )
        parts = [f"Working tree: **{tree_state}**", f"Stashes: **{health['stash_count']}**"]
        if health.get("upstream"):
            parts.append(
                f"Upstream `{health['upstream']}`: +{health['ahead']} ahead / -{health['behind']} behind"
            )
        if health.get("latest_describe"):
            parts.append(f"Describe: `{health['latest_describe']}`")
        md.append("- " + " | ".join(parts))
        if health.get("stale_merged_branches"):
            md.append(
                "- Merged local branches ready to prune: "
                + ", ".join(f"`{b}`" for b in health["stale_merged_branches"])
            )
        md.append("")

    if hygiene is not None and (
        hygiene.get("potential_secrets") or hygiene.get("large_files") or hygiene.get("todos")
    ):
        h_lvl = "####" if is_multi else "###"
        md.append(f"{h_lvl} 🛡️ Diff Hygiene Alerts")
        for sec in hygiene.get("potential_secrets", []):
            md.append(
                f"- ⚠️ Potential secret (**{sec['rule']}**) in `{sec['file']}` "
                f"(`{sec['commit']}`): redacted `{sec['sample']}`"
            )
        for lf in hygiene.get("large_files", []):
            md.append(f"- 📦 Large file added in `{lf['commit']}`: `{lf['path']}` ({lf['size_kb']} KB)")
        todos = hygiene.get("todos", [])
        if todos:
            md.append(f"- 📝 Added TODO/FIXME markers ({len(todos)}):")
            for t in todos[:10]:
                md.append(f"  - `{t['file']}` (`{t['commit']}`): {t['text']}")
        md.append("")

    skipped_count = len(report.get("skipped_commits", []))
    audit_status = "PASS" if audit["passed"] else "WARN"
    audit_line = (
        f"**Self-Audit ({audit_status}):** Gapless={audit['gapless_verified']} | "
        f"Hashes Valid={audit['hashes_verified']} | "
        f"Conventional={audit['conventional_pct']}% | "
        f"Ticket/PR Refs={audit['ticket_pct']}%"
    )
    if skipped_count:
        audit_line += f" | Filtered Automated/Ignored={skipped_count}"
    md.append(audit_line)
    for w in audit.get("warnings", []):
        md.append(f"> [!CAUTION]\n> {w}")
    md.append("")


def render_markdown_digest(bundle: Dict[str, Any]) -> str:
    """Render single-repo or multi-repo digest bundle into Markdown."""
    reports = bundle["repositories"]
    summary = bundle["summary"]
    date_str = bundle["date"]
    period_label = bundle.get("period_label", "Daily")

    md: List[str] = []
    if len(reports) == 1:
        r = reports[0]
        md.append(f"# 📅 {period_label} Project & Git Digest: {r['repo_name']}")
        meta = f"**Date:** {date_str} | **Branch:** `{r['branch']}` | **Total Commits:** {len(r['commits'])}"
        if r.get("rev_range"):
            meta += f" | **Range:** `{r['rev_range']}`"
        md.append(meta + "\n")

        authors = sorted({c["author"] for c in r["commits"]})
        stats = r["metrics"]
        md.append("## 📊 Executive Metrics")
        md.append("| Metric | Count |")
        md.append("| :--- | :--- |")
        md.append(f"| **Commits Audited** | {len(r['commits'])} |")
        md.append(f"| **Active Contributors** | {len(authors)} ({', '.join(authors) if authors else 'None'}) |")
        md.append(f"| **Files Changed** | {stats['files_changed']} |")
        md.append(f"| **Lines Added / Removed** | +{stats['insertions']} / -{stats['deletions']} |")
        md.append(f"| **Breaking Changes** | {len(r['breaking'])} |")
        md.append("")
        _append_repo_section(md, r, is_multi=False)
    else:
        md.append(f"# 📅 {period_label} Multi-Repo Git Digest ({len(reports)} Repositories)")
        md.append(
            f"**Date:** {date_str} | **Total Commits:** {summary['total_commits']} | "
            f"**Contributors:** {summary['unique_contributors']}\n"
        )
        md.append("## 📊 Executive Portfolio Summary")
        md.append("| Repository | Branch | Commits | Files | Lines Added / Removed | Breaking | Status |")
        md.append("| :--- | :--- | ---: | ---: | ---: | ---: | :--- |")
        for r in reports:
            st = r["metrics"]
            audit_icon = "PASS" if r["self_audit"]["passed"] else "WARN"
            md.append(
                f"| `{r['repo_name']}` | `{r['branch']}` | {len(r['commits'])} "
                f"| {st['files_changed']} | +{st['insertions']} / -{st['deletions']} "
                f"| {len(r['breaking'])} | {audit_icon} |"
            )
        md.append(
            f"| **Total ({len(reports)} repos)** | - | **{summary['total_commits']}** "
            f"| **{summary['total_files_changed']}** | **+{summary['total_insertions']} / -{summary['total_deletions']}** "
            f"| **{summary['total_breaking']}** | - |"
        )
        md.append("")

        for r in reports:
            _append_repo_section(md, r, is_multi=True)

    md.append("---")
    md.append("*(Report automatically generated by `daily-git-digest` skill)*")
    return "\n".join(md)


def render_json_digest(bundle: Dict[str, Any]) -> str:
    """Serialize structured audit bundle cleanly to JSON."""
    return json.dumps(bundle, indent=2, default=str)


def render_html_digest(bundle: Dict[str, Any]) -> str:
    """Render a standalone, self-contained HTML dashboard digest."""
    s = bundle["summary"]
    date_str = html.escape(bundle["date"])
    period = html.escape(bundle.get("period_label", "Daily"))
    reports = bundle["repositories"]

    title_target = (
        html.escape(reports[0]["repo_name"]) if len(reports) == 1 else f"{len(reports)} Repositories"
    )

    repo_cards: List[str] = []
    for r in reports:
        rname = html.escape(r["repo_name"])
        branch = html.escape(r["branch"])
        st = r["metrics"]
        items_html: List[str] = []
        if r["breaking"]:
            b_items = "".join(
                f"<li><code>{html.escape(c['short_hash'])}</code> <strong>{html.escape(c['subject'])}</strong> - {html.escape(c['author'])}</li>"
                for c in r["breaking"]
            )
            items_html.append(f"<div class='alert warn'><strong>Breaking Changes</strong><ul>{b_items}</ul></div>")

        for cat_key, cat_title, _ in CATEGORIES:
            cat_items = r["categorized"].get(cat_key, [])
            if not cat_items:
                continue
            lis = "".join(
                f"<li><code>{html.escape(c['short_hash'])}</code> {html.escape(c['subject'])} <em>({html.escape(c['author'])})</em></li>"
                for c in cat_items
            )
            items_html.append(f"<h4>{html.escape(cat_title)} ({len(cat_items)})</h4><ul>{lis}</ul>")

        if r["other"]:
            lis = "".join(
                f"<li><code>{html.escape(c['short_hash'])}</code> {html.escape(c['subject'])} <em>({html.escape(c['author'])})</em></li>"
                for c in r["other"]
            )
            items_html.append(f"<h4>Other Changes ({len(r['other'])})</h4><ul>{lis}</ul>")

        if not r["commits"]:
            items_html.append("<p class='muted'>No commits recorded in the audited period.</p>")

        audit = r["self_audit"]
        badge = "pass" if audit["passed"] else "warn"
        repo_cards.append(
            f"""<section class="repo-card" data-repo="{rname.lower()}">
  <div class="repo-head">
    <h2>{rname} <span class="pill">{branch}</span></h2>
    <div class="meta">
      <span class="badge {badge}">Audit: {'PASS' if audit['passed'] else 'WARN'}</span>
      <span>{len(r['commits'])} commits</span>
      <span>{st['files_changed']} files</span>
      <span class="add">+{st['insertions']}</span>
      <span class="del">-{st['deletions']}</span>
      <span>Conventional: {audit['conventional_pct']}%</span>
    </div>
  </div>
  {''.join(items_html)}
</section>"""
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{period} Git Digest - {title_target} ({date_str})</title>
<style>
  :root {{ --bg:#0f172a; --card:#1e293b; --text:#e2e8f0; --muted:#94a3b8; --accent:#38bdf8; --add:#4ade80; --del:#f87171; --warn:#fbbf24; --border:#334155; }}
  body {{ font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); margin: 0; padding: 2rem; line-height: 1.5; }}
  .wrap {{ max-width: 1080px; margin: 0 auto; }}
  header {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:1rem; margin-bottom:1.5rem; }}
  .kpis {{ display:grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 0.75rem; margin-bottom: 1.5rem; }}
  .kpi {{ background: var(--card); border:1px solid var(--border); border-radius:10px; padding:1rem; }}
  .kpi .lbl {{ color:var(--muted); font-size:0.85rem; }}
  .kpi .val {{ font-size:1.6rem; font-weight:700; margin-top:0.25rem; }}
  .filter {{ padding:0.5rem 0.75rem; border-radius:8px; border:1px solid var(--border); background:var(--card); color:var(--text); min-width:220px; }}
  .repo-card {{ background: var(--card); border:1px solid var(--border); border-radius:12px; padding:1.25rem; margin-bottom:1rem; }}
  .repo-head {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:0.75rem; border-bottom:1px solid var(--border); padding-bottom:0.75rem; margin-bottom:0.75rem; }}
  .meta {{ display:flex; flex-wrap:wrap; gap:0.75rem; font-size:0.9rem; color:var(--muted); }}
  .pill, .badge {{ background:#0f172a; border:1px solid var(--border); padding:0.15rem 0.5rem; border-radius:999px; font-size:0.8rem; }}
  .badge.pass {{ color:var(--add); border-color:var(--add); }}
  .badge.warn {{ color:var(--warn); border-color:var(--warn); }}
  .add {{ color:var(--add); }} .del {{ color:var(--del); }} .muted {{ color:var(--muted); }}
  .alert.warn {{ background:rgba(251,191,36,0.12); border-left:4px solid var(--warn); padding:0.75rem 1rem; border-radius:6px; margin-bottom:1rem; }}
  code {{ background:#0f172a; padding:0.1rem 0.35rem; border-radius:4px; color:var(--accent); }}
  h1, h2, h4 {{ margin:0.25rem 0 0.5rem; }}
  ul {{ margin:0.25rem 0 0.75rem; padding-left:1.25rem; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>{period} Git Digest: {title_target}</h1>
      <div class="muted">Date: {date_str}</div>
    </div>
    <input class="filter" type="search" placeholder="Filter repositories or commits..." oninput="filterCards(this.value)">
  </header>
  <div class="kpis">
    <div class="kpi"><div class="lbl">Repositories</div><div class="val">{len(reports)}</div></div>
    <div class="kpi"><div class="lbl">Commits Audited</div><div class="val">{s['total_commits']}</div></div>
    <div class="kpi"><div class="lbl">Contributors</div><div class="val">{s['unique_contributors']}</div></div>
    <div class="kpi"><div class="lbl">Files Changed</div><div class="val">{s['total_files_changed']}</div></div>
    <div class="kpi"><div class="lbl">Lines Added</div><div class="val add">+{s['total_insertions']}</div></div>
    <div class="kpi"><div class="lbl">Lines Removed</div><div class="val del">-{s['total_deletions']}</div></div>
  </div>
  {''.join(repo_cards)}
</div>
<script>
function filterCards(q) {{
  q = q.trim().toLowerCase();
  for (const el of document.querySelectorAll('.repo-card')) {{
    el.style.display = (!q || el.textContent.toLowerCase().includes(q)) ? '' : 'none';
  }}
}}
</script>
</body>
</html>"""


def build_webhook_payload(bundle: Dict[str, Any], webhook_kind: str = "slack") -> Dict[str, Any]:
    """Build a concise Slack or Discord webhook JSON payload."""
    s = bundle["summary"]
    lines = [
        f"*{bundle.get('period_label', 'Daily')} Git Digest ({bundle['date']})*: "
        f"{s['total_commits']} commits across {len(bundle['repositories'])} repo(s), "
        f"{s['total_files_changed']} files (+{s['total_insertions']}/-{s['total_deletions']})."
    ]
    if s["total_breaking"] > 0:
        lines.append(f"WARNING: {s['total_breaking']} breaking change(s) detected.")
    for r in bundle["repositories"][:10]:
        st = r["metrics"]
        lines.append(
            f"- {r['repo_name']} ({r['branch']}): {len(r['commits'])} commits, "
            f"+{st['insertions']}/-{st['deletions']}"
        )
    text = "\n".join(lines)
    if webhook_kind == "discord":
        return {"content": text[:1900]}
    return {"text": text}


def send_webhook(webhook_url: str, payload: Dict[str, Any]) -> Tuple[bool, str]:
    """Send a JSON payload to a Slack or Discord webhook URL."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "daily-git-digest"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300, f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)


def _release_entry_seen(entry: str, section_lines: List[str], section_text: str) -> bool:
    m = re.search(r"\(([0-9a-f]{4,40})\)$", entry)
    if m:
        return f"({m.group(1)})" in section_text
    return entry.strip() in section_lines


def update_release_notes(
    repo_path: str,
    date_str: str,
    reports: List[Dict[str, Any]],
    release_notes_path: Optional[str] = None,
    release_version: Optional[str] = None,
) -> bool:
    """Update RELEASE_NOTES.md with deduplicated Breaking Changes, Security, Features, and Fixes."""
    rn_path = release_notes_path or os.path.join(repo_path, DEFAULT_RELEASE_NOTES)
    multi = len(reports) > 1

    buckets: Dict[str, List[str]] = {
        "Breaking Changes": [],
        "Security": [],
        "Features": [],
        "Bug Fixes": [],
    }

    for r in reports:
        prefix = f"[{r['repo_name']}] " if multi else ""
        seen_in_breaking = set()
        for b in r["breaking"]:
            seen_in_breaking.add(b["short_hash"])
            buckets["Breaking Changes"].append(f"- {prefix}{b['subject']} ({b['short_hash']})")
        for s in r["categorized"].get("security", []):
            if s["short_hash"] not in seen_in_breaking:
                buckets["Security"].append(f"- {prefix}{s['subject']} ({s['short_hash']})")
        for feat in r["categorized"].get("features", []):
            if feat["short_hash"] not in seen_in_breaking:
                buckets["Features"].append(f"- {prefix}{feat['subject']} ({feat['short_hash']})")
        for fix in r["categorized"].get("fixes", []):
            if fix["short_hash"] not in seen_in_breaking:
                buckets["Bug Fixes"].append(f"- {prefix}{fix['subject']} ({fix['short_hash']})")

    if not any(buckets.values()):
        return False

    heading = f"### [{release_version}] - {date_str}" if release_version else f"### [{date_str}] Daily Rollup"

    existing = ""
    if os.path.exists(rn_path):
        with open(rn_path, "r", encoding="utf-8") as f:
            existing = f.read()

    if not existing.strip():
        existing = "# Release Notes\n"

    # Merge cleanly if today's/version's heading already exists instead of creating duplicate sections
    if heading in existing:
        lines = existing.splitlines()
        h_idx = next(i for i, ln in enumerate(lines) if ln.strip() == heading)
        end_idx = len(lines)
        for i in range(h_idx + 1, len(lines)):
            if re.match(r"^#{2,3}\s+\[", lines[i].strip()):
                end_idx = i
                break

        section_lines = lines[h_idx:end_idx]
        section_text_existing = "\n".join(section_lines)
        changed = False

        for sec_title, entries in buckets.items():
            if not entries:
                continue
            new_entries = [
                e for e in entries
                if not _release_entry_seen(e, section_lines, section_text_existing)
            ]
            if not new_entries:
                continue
            sub_hdr = f"#### {sec_title}"
            if sub_hdr in section_lines:
                sub_pos = section_lines.index(sub_hdr) + 1
                while sub_pos < len(section_lines) and section_lines[sub_pos].startswith("- "):
                    sub_pos += 1
                for offset, item in enumerate(new_entries):
                    section_lines.insert(sub_pos + offset, item)
                changed = True
            else:
                if section_lines and section_lines[-1].strip() != "":
                    section_lines.append("")
                section_lines.append(sub_hdr)
                section_lines.extend(new_entries)
                changed = True

        if not changed:
            return False

        updated_lines = lines[:h_idx] + section_lines + lines[end_idx:]
        new_content = re.sub(r"\n{3,}", "\n\n", "\n".join(updated_lines).rstrip() + "\n")
    else:
        sec_parts = [heading]
        for sec_title, entries in buckets.items():
            if entries:
                sec_parts.append(f"#### {sec_title}")
                sec_parts.extend(entries)
        section_block = "\n".join(sec_parts)

        lines = existing.splitlines()
        insert_idx = 0
        unreleased_idx = None
        for i, ln in enumerate(lines):
            if re.match(r"^###\s+\[Unreleased\]", ln.strip(), re.IGNORECASE):
                unreleased_idx = i + 1
                if i + 1 < len(lines) and lines[i + 1].strip().startswith("*("):
                    unreleased_idx = i + 2
                break
        if unreleased_idx is not None:
            insert_idx = unreleased_idx
        else:
            for i, ln in enumerate(lines):
                if ln.startswith("# "):
                    insert_idx = i + 1
                    if i + 1 < len(lines) and lines[i + 1].strip() == "---":
                        insert_idx = i + 2
                    break

        before = "\n".join(lines[:insert_idx]).rstrip()
        after = "\n".join(lines[insert_idx:]).lstrip("\n")
        if before and after:
            new_content = f"{before}\n\n{section_block}\n\n{after}\n"
        elif before:
            new_content = f"{before}\n\n{section_block}\n"
        else:
            new_content = f"{section_block}\n\n{after}\n".rstrip() + "\n"
        new_content = re.sub(r"\n{3,}", "\n\n", new_content)

    os.makedirs(os.path.dirname(os.path.abspath(rn_path)), exist_ok=True)
    with open(rn_path, "w", encoding="utf-8") as f:
        f.write(new_content)
    return True
