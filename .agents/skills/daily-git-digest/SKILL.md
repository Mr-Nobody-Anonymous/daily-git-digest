---
name: daily-git-digest
description: Automatically audit git commits, generate daily/weekly engineering digests across one or more repositories, inspect repository health and diff hygiene, and maintain deduplicated release notes. Use when the user asks to summarize git activity, generate release notes, audit repo changes or PRs, or run the daily changelog pipeline.
---

# Daily Project & Git Digest Skill

This skill guides deterministic daily and weekly audits across one or more Git repositories. It extracts commits and message bodies, classifies changes with full Conventional Commits support (including breaking changes, security, and reverts), calculates file-level churn and contributor activity, checks repository health and diff hygiene, optionally queries GitHub PR/issue activity, writes Markdown/JSON/HTML/Webhook digests, and updates deduplicated rolling release notes.

---

## 1. Operating Modes & Decision Matrix

```mermaid
flowchart TD
    Start["User Request / Scheduled Trigger"] --> CheckEnv{"Can run local scripts?"}
    CheckEnv -- Yes --> CheckPython{"Is Python 3 available?"}
    CheckPython -- Yes --> Mode1["Mode 1: Automated Pipeline (digest_generator.py)"]
    CheckPython -- No --> Mode2["Mode 2: Direct Git CLI (git log / numstat / status)"]
    CheckEnv -- No --> Mode3["Mode 3: In-Memory Log Parsing"]
    Mode1 --> Audit["Self-Audit & State Persistence"]
    Mode2 --> Audit
    Mode3 --> Formatter["Format Digest & Release Notes"]
```

### Mode 1: Automated Script Execution (Preferred)
Run the generator script across one repository, explicit repository lists, or an entire workspace folder:

```bash
# Single repository with health checks, diff scan, and deduplicated release notes
python .agents/skills/daily-git-digest/scripts/digest_generator.py \
  --repo-path "." --output-dir "reports" --skip-automated --skip-if-empty \
  --audit-health --scan-diffs --update-release-notes

# Multi-repo portfolio across Desktop or workspace folder (Markdown + JSON + HTML)
python .agents/skills/daily-git-digest/scripts/digest_generator.py \
  --scan-dir "." --output-dir "reports" --days 1 --format markdown json html

# Weekly rollup since last 7 days with GitHub PR/issue enrichment
python .agents/skills/daily-git-digest/scripts/digest_generator.py \
  --repo-path "." --weekly --github --format markdown html
```

### Mode 2: Direct Git Tool Execution (Fallback when Python is unavailable)
1. **Determine Commit Range**:
   * Inspect `.digest_state.json` for `last_commit_hash`. Verify with `git cat-file -e <hash>^{commit}`. If equal to `HEAD`, report no new commits; otherwise audit `<last_commit_hash>..HEAD`.
   * If missing or overridden, use `--since="YYYY-MM-DDT00:00:00"`.
2. **Extract Commit Records & Bodies**:
   ```bash
   git log <RANGE> --format="%h%x1f%H%x1f%an%x1f%aI%x1f%P%x1f%s%x1f%b%x1e"
   ```
3. **Compute Diff & File Churn** (avoid `git diff @{date}` reflog syntax on CI clones; resolve the parent of the oldest commit or empty tree `4b825dc642cb6eb9a060e54bf8d69288fbee4904`):
   ```bash
   git diff --shortstat <BASE>..<HEAD>
   git log --no-walk --stdin --root -m --first-parent --numstat
   ```

### Mode 3: In-Memory Conversational Parsing
When only pasted `git log` text is available, apply the Conventional Commits rules below and format the report directly in chat.

---

## 2. Conventional Commits Categorization Rules

Match commit subjects (case-insensitive) and footers against these rules:

| Category | Emoji & Title | Match Patterns |
| :--- | :--- | :--- |
| **Breaking Changes** | ⚠️ Breaking Changes | `BREAKING CHANGE:` / `BREAKING-CHANGE:` in footer, or `^[a-z0-9_-]+(\([^)\r\n]+\))?!:` in subject (elevated into top warning banner and primary category) |
| **Features** | 🚀 Features & Enhancements | `^(feat\|feature)(\([^)\r\n]+\))?!?:` |
| **Bug Fixes** | 🐛 Bug Fixes | `^(fix\|bugfix\|hotfix)(\([^)\r\n]+\))?!?:` |
| **Security** | 🔒 Security | `^(sec\|security)(\([^)\r\n]+\))?!?:` |
| **Reverts** | ⏪ Reverts | `^revert(\([^)\r\n]+\))?!?:`, `^Revert\s+"` |
| **Refactoring** | ♻️ Refactoring & Performance | `^(refactor\|perf\|style)(\([^)\r\n]+\))?!?:` |
| **Tests** | 🧪 Tests & Coverage | `^tests?(\([^)\r\n]+\))?!?:` |
| **Documentation** | 📚 Documentation & Guides | `^docs?(\([^)\r\n]+\))?!?:` |
| **Maintenance** | 🔧 Maintenance & Chores | `^(chore\|build\|ci\|deps\|ops)(\([^)\r\n]+\))?!?:` |
| **Merges** | 🔀 Merges & Pull Requests | `^Merge\s+(pull\s+request\|branch\|remote-tracking\s+branch\|tag)\b` |

Unmatched subjects go to `📦 Other Changes`.

---

## 3. Daily & Portfolio Digest Output Formats

Supported via `--format markdown json html slack discord all`:
* **Markdown** (`reports/daily-digest-YYYY-MM-DD.md` or `weekly-digest-YYYY-MM-DD.md`): executive metrics, multi-repo portfolio table (when >1 repo), `> [!WARNING]` breaking changes banner, categorized commits with linked SHAs and `#123` / `GH-123` refs (from subject and body), contributor leaderboard, collapsible top modified files & language extension churn, optional GitHub PR/issue/workflow status, optional repository health & diff hygiene alerts, and self-audit summary.
* **JSON** (`.json`): structured payload (`schema_version: 2`) containing summary totals and full per-repo data.
* **HTML** (`.html`): standalone dark-themed report with KPI cards and client-side search filter.
* **Webhook** (`--webhook-url` / `DIGEST_WEBHOOK_URL`): Slack or Discord concise notification payload.

---

## 4. Rolling Release Notes (`RELEASE_NOTES.md`)

When `--update-release-notes` is set:
1. Initializes `RELEASE_NOTES.md` if absent, or inserts cleanly under `### [Unreleased]` or `# Release Notes`.
2. Includes `Breaking Changes`, `Security`, `Features`, and `Bug Fixes`.
3. Deduplicates entries under an existing `### [YYYY-MM-DD] Daily Rollup` (or `### [<release-version>] - YYYY-MM-DD`) heading instead of stacking duplicate sections across multiple same-day runs.

---

## 5. Self-Audit, Loop Prevention & State Persistence

1. **Automated Self-Audit Loop Prevention**: Passing `--skip-automated --skip-if-empty` excludes bot digest commits (`github-actions[bot]` digest updates and `[skip digest]` markers) and exits cleanly without creating spam commits when no substantive commits landed.
2. **Same-Day Incremental Merge**: By default (`--merge-same-day`), multiple incremental runs on the same calendar day combine earlier `daily_commits` from `.digest_state.json` so morning commits are preserved alongside evening commits.
3. **Verification Checks**: Every run confirms `gapless_verified`, git ODB hash resolvability (`git cat-file -e`), conventional commit compliance %, and ticket/PR coverage %. Passing `--strict-audit` exits with code `2` if self-audit fails or diff scanning detects unredacted secret patterns.

---

## 6. Automation & Configuration

* **Config file**: Run `python .agents/skills/daily-git-digest/scripts/digest_generator.py --init-config` to generate `.digest_config.json`.
* **Windows Task Scheduler**:
  `powershell -ExecutionPolicy Bypass -File .agents/skills/daily-git-digest/scripts/schedule_task.ps1 -Action Register -DailyTime "09:00"`
* **GitHub Actions**: `.github/workflows/daily-digest.yml` (midnight UTC cron) and `.github/workflows/tests.yml` (`unittest` across Python 3.10 and 3.12).
