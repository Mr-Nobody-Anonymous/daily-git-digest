# Daily Project & Git Digest (`daily-git-digest`)

An Antigravity skill and multi-repository Git auditing CLI that tracks commits, PRs, code churn, repository health, and diff hygiene, outputs Markdown/JSON/HTML/Webhook digests, and maintains deduplicated rolling release notes.

---

## Project Structure

```text
daily-git-digest/
├── SKILL.md                               # Root copy of skill specification
├── README.md                              # Documentation and CLI reference
├── .digest_state.json                     # Incremental high-water marks and same-day merge cache
├── .github/
│   └── workflows/
│       ├── daily-digest.yml               # Scheduled midnight UTC digest pipeline
│       └── tests.yml                      # Automated Python 3.10 / 3.12 test suite
├── .agents/
│   └── skills/
│       └── daily-git-digest/
│           ├── SKILL.md                   # Skill specification for Antigravity discovery
│           ├── scripts/
│           │   ├── digest_generator.py    # CLI orchestrator & config manager
│           │   ├── git_utils.py           # Git extraction, numstat churn, health & diff scan
│           │   ├── analyzer.py            # Conventional Commits parser, self-audit & GitHub API
│           │   ├── renderers.py           # Markdown, JSON, HTML, Webhook & RELEASE_NOTES merger
│           │   └── schedule_task.ps1      # Windows Task Scheduler automation script
│           ├── resources/                 # Digest & release notes templates
│           └── references/                # Pipeline architecture docs
├── tests/
│   └── test_digest.py                     # End-to-end unit & CLI test suite
├── reports/                               # Generated digest outputs
└── RELEASE_NOTES.md                       # Deduplicated rolling release notes
```

---

## Key Capabilities

- **Multi-Repository & Config-Driven Audits**: Audit one repo (`--repo-path .`), explicit repo lists (`--repo-path repo1 repo2`), auto-discovered folders (`--scan-dir C:\workspace`), or `.digest_config.json` (`--init-config`).
- **Full Conventional Commits & Breaking Change Detection**: Detects `feat`, `fix`, `security`, `revert`, `refactor`, `perf`, `style`, `test`, `docs`, `chore`, `build`, `ci`, `Merge` PRs, `!:` subject markers, and `BREAKING CHANGE:` footers, elevating breaking changes into a top warning banner and `RELEASE_NOTES.md`.
- **Self-Audit Loop Prevention & Same-Day Lossless Merging**: `--skip-automated --skip-if-empty` prevents CI workflows from auditing their own `[skip ci]` commits indefinitely. Same-day incremental runs merge earlier commits cleanly rather than overwriting morning reports.
- **Accurate Diff Churn & File Hotspots**: Uses commit-parent and empty-tree resolution (`git log --numstat`) rather than reflog `@{date}` syntax, generating per-contributor leaderboards, top modified files, and file-type breakdowns.
- **Ticket / PR Cross-Referencing & Optional GitHub Activity**: Links commit hashes and `#123` / `GH-123` references from subjects and commit bodies automatically from `origin`, and with `--github` pulls merged/open PRs, updated issues, and recent GitHub Actions workflow runs.
- **Repository Health & Diff Hygiene Scanner**: `--audit-health` checks dirty working tree state, stashes, upstream ahead/behind divergence, and merged stale branches; `--scan-diffs` detects newly added `TODO`/`FIXME` markers, large files, and redacted credential patterns (exiting `2` under `--strict-audit`).
- **Multi-Format Exports**: Outputs Markdown (`.md`), machine-readable JSON (`.json`), interactive standalone HTML dashboards (`.html`), and Slack/Discord webhook notifications (`--webhook-url` / `DIGEST_WEBHOOK_URL`).
- **Deduplicated Rolling Release Notes**: Updates `RELEASE_NOTES.md` without duplicating headings or commit entries on repeated runs, and supports versioned releases via `--release-version vX.Y.Z`.

---

## Quick Start

```powershell
# Single repository with full health checks, diff hygiene scan, and JSON + HTML + Markdown
python .agents/skills/daily-git-digest/scripts/digest_generator.py `
  --repo-path "." --output-dir "reports" --skip-automated --audit-health --scan-diffs `
  --format markdown json html --update-release-notes

# Scan an entire folder of Git repositories
python .agents/skills/daily-git-digest/scripts/digest_generator.py `
  --scan-dir "C:\Users\hp\Desktop" --days 1 --format markdown html --dry-run

# Generate a starter .digest_config.json
python .agents/skills/daily-git-digest/scripts/digest_generator.py --init-config

# Audit since the latest git tag
python .agents/skills/daily-git-digest/scripts/digest_generator.py --since-tag --dry-run

# Generate a 7-day weekly rollup
python .agents/skills/daily-git-digest/scripts/digest_generator.py --weekly --format markdown html
```

### CLI Options Summary
* `--repo-path <path...>`: One or more target git repositories.
* `--scan-dir <path>` / `--scan-depth <int>`: Discover git repositories under a directory.
* `--config <path>` / `--init-config`: Load or initialize `.digest_config.json`.
* `--days <int>`, `--since <ts>`, `--until <ts>`, `--range <A..B>`, `--since-tag`, `--weekly`: Explicit window controls (override saved state automatically).
* `--since-last-run` / `--no-since-last-run`: Toggle incremental state mode.
* `--skip-automated` / `--skip-if-empty`: Ignore digest bot commits and skip writing empty reports.
* `--exclude-author <name>` / `--exclude-subject <regex>`: Custom commit filters.
* `--merge-same-day` / `--no-merge-same-day`: Merge commits across multiple runs on the same day.
* `--format <markdown|json|html|slack|discord|all...>`: Output formats.
* `--github`: Include GitHub PRs, issues, and workflow runs via `GITHUB_TOKEN`, `GH_TOKEN`, or `gh auth token`.
* `--audit-health`, `--scan-diffs`, `--strict-audit`: Inspect repo health, diff hygiene/TODOs/redacted secrets, and enforce non-zero exit on audit failures.
* `--update-release-notes`, `--release-version <tag>`, `--release-notes-file <path>`: Update deduplicated release notes.
* `--webhook-url <url>`, `--webhook-kind <auto|slack|discord>`: Post digest summary to chat.
* `--timezone <local|utc>`, `--date <YYYY-MM-DD>`, `--dry-run`: Clock control and stdout preview.

---

## Automated Scheduling & Testing

### Windows Task Scheduler
```powershell
powershell -ExecutionPolicy Bypass -File .agents/skills/daily-git-digest/scripts/schedule_task.ps1 `
  -Action Register -DailyTime "09:00" -UpdateReleaseNotes -AuditHealth
```
Supported actions: `Register`, `Status`, `RunNow`, `DryRun`, `Unregister`.

### Running Tests
```powershell
python -m unittest discover -s tests -v
```
