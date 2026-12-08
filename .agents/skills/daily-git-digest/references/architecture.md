# Daily Git Digest Architecture & Automation Reference

This document describes the modular pipeline architecture and state model for `daily-git-digest`.

---

## 1. Module Layout

```text
.agents/skills/daily-git-digest/scripts/
├── digest_generator.py   # CLI entrypoint, config loader, multi-repo coordinator, state manager
├── git_utils.py          # Git CLI queries, repo discovery, numstat churn, health, diff hygiene scan
├── analyzer.py           # Conventional Commits & breaking change parser, self-audit, GitHub API client
├── renderers.py          # Markdown, JSON, standalone HTML, webhook payloads, RELEASE_NOTES.md merger
└── schedule_task.ps1     # Windows Task Scheduler helper (Register, Status, RunNow, DryRun, Unregister)
```

---

## 2. Pipeline Execution Flow

```mermaid
flowchart TD
    Trigger["Trigger (CLI / Task Scheduler / GitHub Actions)"] --> Config["Load CLI Flags & .digest_config.json"]
    Config --> Discover["Resolve Repo(s) (--repo-path / --scan-dir)"]
    Discover --> Window["Resolve Commit Window (range / since-tag / state / days)"]
    Window --> Fetch["Extract Commits, Parents, Full Body & Numstat"]
    Fetch --> Filter["Filter Automated / Excluded Commits"]
    Filter --> Empty{"All repos skipped/empty?"}
    Empty -- "Yes (--skip-if-empty)" --> Skip["Exit 0 without writing spam report"]
    Empty -- "No" --> Analyze["Categorize, Extract Breaking Changes, Self-Audit & Health/Diff Scan"]
    Analyze --> Render["Render Markdown / JSON / HTML / Webhook"]
    Render --> Release["Deduplicate & Update RELEASE_NOTES.md"]
    Release --> Persist["Save .digest_state.json (per-repo hashes & same-day merge buffer)"]
```

---

## 3. Key Design Decisions

### Reliable Diff Calculation Without Reflog Fragility
Using `git diff @{date} HEAD` fails in shallow/fresh CI clones lacking reflog history. Instead, `git_utils.fetch_diff_and_churn_metrics` resolves the parent commit of the oldest audited commit (falling back to Git's empty tree hash `4b825dc642cb6eb9a060e54bf8d69288fbee4904` for root commits) and batches `--numstat` per commit in a single `git log --no-walk --stdin` invocation.

### Breaking the Automated CI Feedback Loop
Scheduled CI workflows commit generated reports (`[skip ci]`). Without filtering, the next midnight run audits that bot commit and emits another digest commit every day. Passing `--skip-automated --skip-if-empty` skips automated digest commits and avoids writing `.digest_state.json` or empty reports until a substantive commit arrives.

### Same-Day Lossless Incremental Digests
`.digest_state.json` stores `daily_commits` (pruned to the last 14 days). Subsequent incremental runs on the same day merge previously audited commits with new commits so earlier work is retained cleanly in `daily-digest-YYYY-MM-DD.*` and deduplicated by hash in `RELEASE_NOTES.md`.
