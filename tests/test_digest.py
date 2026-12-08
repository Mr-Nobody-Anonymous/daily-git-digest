"""Unit and end-to-end tests for daily-git-digest."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / ".agents" / "skills" / "daily-git-digest" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import analyzer  # noqa: E402
import digest_generator  # noqa: E402
import git_utils  # noqa: E402
import renderers  # noqa: E402


def _git(repo: Path, *args: str, author: str = "Alice", email: str = "alice@example.com") -> str:
    env = os.environ.copy()
    env["GIT_AUTHOR_NAME"] = author
    env["GIT_AUTHOR_EMAIL"] = email
    env["GIT_COMMITTER_NAME"] = author
    env["GIT_COMMITTER_EMAIL"] = email
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(path: Path, remote_url: str | None = None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Alice")
    _git(path, "config", "user.email", "alice@example.com")
    if remote_url:
        _git(path, "remote", "add", "origin", remote_url)
    return path


def _commit_file(
    repo: Path,
    rel_path: str,
    content: str,
    message: str,
    author: str = "Alice",
    email: str = "alice@example.com",
) -> str:
    p = repo / rel_path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    _git(repo, "add", rel_path, author=author, email=email)
    _git(repo, "commit", "-m", message, author=author, email=email)
    return _git(repo, "rev-parse", "HEAD")


class DailyGitDigestTests(unittest.TestCase):
    def test_root_commit_and_since_date_diff_stats(self) -> None:
        """Initial commits without reflogs still report exact file and LOC metrics."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "alpha")
            _commit_file(repo, "src/app.py", "print('hello')\nprint('world')\n", "feat(core): initial release")

            rc = digest_generator.main(
                [
                    "--repo-path",
                    str(repo),
                    "--output-dir",
                    "reports",
                    "--days",
                    "2",
                    "--date",
                    "2026-12-08",
                    "--format",
                    "markdown",
                    "json",
                ]
            )
            self.assertEqual(rc, 0)

            json_data = json.loads((repo / "reports" / "daily-digest-2026-12-08.json").read_text(encoding="utf-8"))
            r = json_data["repositories"][0]
            self.assertEqual(len(r["commits"]), 1)
            self.assertEqual(r["metrics"]["files_changed"], 1)
            self.assertEqual(r["metrics"]["insertions"], 2)
            self.assertEqual(r["metrics"]["deletions"], 0)

    def test_breaking_changes_bang_and_footer(self) -> None:
        """Both '!:' subjects and BREAKING CHANGE footers trigger warnings cleanly."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "api", "git@github.com:org/api.git")
            _commit_file(repo, "v1.py", "x = 1\n", "feat(v1)!: drop legacy endpoints (#12)")
            c2_file = repo / "v2.py"
            c2_file.write_text("y = 2\n", encoding="utf-8")
            _git(repo, "add", "v2.py")
            _git(repo, "commit", "-m", "fix: validate payload", "-m", "BREAKING CHANGE: reject null body\nCloses #15")

            rc = digest_generator.main(
                [
                    "--repo-path",
                    str(repo),
                    "--days",
                    "1",
                    "--date",
                    "2026-12-08",
                    "--update-release-notes",
                ]
            )
            self.assertEqual(rc, 0)

            md = (repo / "reports" / "daily-digest-2026-12-08.md").read_text(encoding="utf-8")
            self.assertIn("> [!WARNING]", md)
            self.assertIn("**Breaking Changes Detected:**", md)
            self.assertIn("https://github.com/org/api/commit/", md)
            self.assertIn("[#12](https://github.com/org/api/issues/12)", md)
            self.assertIn("[#15](https://github.com/org/api/issues/15)", md)
            self.assertIn("### 🚀 Features & Enhancements", md)
            self.assertIn("### 🐛 Bug Fixes", md)

            rn = (repo / "RELEASE_NOTES.md").read_text(encoding="utf-8")
            self.assertIn("#### Breaking Changes", rn)
            self.assertIn("drop legacy endpoints", rn)

    def test_skip_automated_breaks_self_audit_loop(self) -> None:
        """Bot-only runs with --skip-automated --skip-if-empty do not create spam reports."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "loop")
            h1 = _commit_file(repo, "a.txt", "1\n", "feat: first feature")
            # Initial digest state recorded at h1
            (repo / ".digest_state.json").write_text(
                json.dumps({"last_commit_hash": h1, "digests_generated_count": 1}),
                encoding="utf-8",
            )
            # Bot commit follows
            _commit_file(
                repo,
                "reports/daily-digest-2026-12-07.md",
                "# digest\n",
                "docs: update daily git digest and release notes [skip ci]",
                author="github-actions[bot]",
                email="github-actions[bot]@users.noreply.github.com",
            )

            rc = digest_generator.main(
                [
                    "--repo-path",
                    str(repo),
                    "--skip-automated",
                    "--skip-if-empty",
                    "--date",
                    "2026-12-08",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertFalse((repo / "reports" / "daily-digest-2026-12-08.md").exists())
            state_after_skip = json.loads((repo / ".digest_state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_after_skip["last_commit_hash"], h1)

            # Now a human commit lands after the bot commit
            h2 = _commit_file(repo, "b.txt", "2\n", "fix: real bugfix", author="Bob", email="bob@example.com")
            rc2 = digest_generator.main(
                [
                    "--repo-path",
                    str(repo),
                    "--skip-automated",
                    "--skip-if-empty",
                    "--date",
                    "2026-12-08",
                    "--format",
                    "markdown",
                    "json",
                ]
            )
            self.assertEqual(rc2, 0)
            json_data = json.loads((repo / "reports" / "daily-digest-2026-12-08.json").read_text(encoding="utf-8"))
            r = json_data["repositories"][0]
            self.assertEqual([c["full_hash"] for c in r["commits"]], [h2])
            self.assertEqual(len(r["skipped_commits"]), 1)
            # Filtered bot commit diff in reports/ does not pollute LOC count
            self.assertEqual(r["metrics"]["commit_insertions"], 1)
            self.assertEqual(r["metrics"]["files_changed"], 1)

    def test_same_day_merge_and_release_notes_dedup(self) -> None:
        """Multiple runs on the same day retain earlier commits and deduplicate RELEASE_NOTES.md."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "sameday")
            (repo / "RELEASE_NOTES.md").write_text(
                "# Release Notes\n\n### [Unreleased]\n*(Pending items)*\n",
                encoding="utf-8",
            )
            c1 = _commit_file(repo, "f1.py", "a=1\n", "feat: morning work")
            self.assertEqual(
                digest_generator.main(
                    ["--repo-path", str(repo), "--date", "2026-12-08", "--update-release-notes"]
                ),
                0,
            )
            c2 = _commit_file(repo, "f2.py", "b=2\n", "fix: afternoon fix")
            self.assertEqual(
                digest_generator.main(
                    ["--repo-path", str(repo), "--date", "2026-12-08", "--update-release-notes", "--format", "json", "markdown"]
                ),
                0,
            )

            json_data = json.loads((repo / "reports" / "daily-digest-2026-12-08.json").read_text(encoding="utf-8"))
            hashes = {c["full_hash"] for c in json_data["repositories"][0]["commits"]}
            self.assertEqual(hashes, {c1, c2})

            rn = (repo / "RELEASE_NOTES.md").read_text(encoding="utf-8")
            self.assertEqual(rn.count("### [2026-12-08] Daily Rollup"), 1)
            self.assertIn("morning work", rn)
            self.assertIn("afternoon fix", rn)

    def test_explicit_days_overrides_state_and_since_tag_works(self) -> None:
        """--days and --since-tag override saved HEAD state without clobbering incremental cursor."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "tagged")
            c1 = _commit_file(repo, "x.py", "v=1\n", "feat: v1 base")
            _git(repo, "tag", "v1.0.0")
            c2 = _commit_file(repo, "y.py", "v=2\n", "sec: harden parser")

            # Initial run locks state to c2
            self.assertEqual(digest_generator.main(["--repo-path", str(repo), "--date", "2026-12-08"]), 0)
            # Incremental run skips
            self.assertEqual(digest_generator.main(["--repo-path", str(repo), "--date", "2026-12-08"]), 0)

            # --since-tag still audits v1.0.0..HEAD
            self.assertEqual(
                digest_generator.main(
                    ["--repo-path", str(repo), "--since-tag", "--date", "2026-12-08", "--format", "json"]
                ),
                0,
            )
            j1 = json.loads((repo / "reports" / "daily-digest-2026-12-08.json").read_text(encoding="utf-8"))
            self.assertEqual([c["full_hash"] for c in j1["repositories"][0]["commits"]], [c2])
            self.assertEqual(len(j1["repositories"][0]["categorized"]["security"]), 1)

            # --days overrides state and returns both c2 and c1
            self.assertEqual(
                digest_generator.main(
                    ["--repo-path", str(repo), "--days", "1", "--date", "2026-12-08", "--format", "json"]
                ),
                0,
            )
            j2 = json.loads((repo / "reports" / "daily-digest-2026-12-08.json").read_text(encoding="utf-8"))
            self.assertEqual({c["full_hash"] for c in j2["repositories"][0]["commits"]}, {c1, c2})

    def test_multi_repo_scan_and_config_and_all_formats(self) -> None:
        """Scan multiple repos cleanly and render Markdown, JSON, and escaped HTML."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            r1 = _init_repo(root / "workspace" / "repo-a", "https://github.com/org/repo-a.git")
            r2 = _init_repo(root / "workspace" / "repo-b", "https://github.com/org/repo-b.git")
            _commit_file(r1, "lib.rs", "fn a() {}\n", "feat: add <script>alert(1)</script> sanitizer")
            _commit_file(r2, "index.ts", "export const x = 1;\n", "perf: speed up lookup", author="Bob", email="b@example.com")

            cfg_path = root / "digest.config.json"
            self.assertEqual(digest_generator.main(["--init-config", "--config", str(cfg_path)]), 0)
            self.assertTrue(cfg_path.exists())

            out_dir = root / "portfolio_reports"
            state_path = root / "portfolio_state.json"
            rc = digest_generator.main(
                [
                    "--scan-dir",
                    str(root / "workspace"),
                    "--output-dir",
                    str(out_dir),
                    "--state-file",
                    str(state_path),
                    "--days",
                    "1",
                    "--date",
                    "2026-12-08",
                    "--format",
                    "all",
                ]
            )
            self.assertEqual(rc, 0)
            md = (out_dir / "daily-digest-2026-12-08.md").read_text(encoding="utf-8")
            html_out = (out_dir / "daily-digest-2026-12-08.html").read_text(encoding="utf-8")
            json_out = json.loads((out_dir / "daily-digest-2026-12-08.json").read_text(encoding="utf-8"))

            self.assertIn("Executive Portfolio Summary", md)
            self.assertEqual(json_out["summary"]["repositories_count"], 2)
            self.assertEqual(json_out["summary"]["total_commits"], 2)
            self.assertEqual(json_out["summary"]["unique_contributors"], 2)
            # Confirm HTML escaped script tag safely
            self.assertNotIn("<script>alert(1)</script>", html_out)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)

    def test_health_porcelain_leading_space_and_diff_hygiene_strict(self) -> None:
        """Detects unstaged leading-space status, TODOs, and redacts secret patterns under strict audit."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "hygiene")
            fake_tok = "ghp_" + "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6"
            _commit_file(
                repo,
                "cfg.py",
                f"# TODO: replace key\nTOKEN = '{fake_tok}'\n",
                "chore: add config",
            )
            # Modify tracked file WITHOUT staging (' M cfg.py' -> leading space!)
            (repo / "cfg.py").write_text("TOKEN = 'safe'\n", encoding="utf-8")
            (repo / "notes.tmp").write_text("temp\n", encoding="utf-8")

            health = git_utils.get_repo_health(str(repo))
            self.assertFalse(health["clean"])
            self.assertEqual(health["staged"], 0)
            self.assertEqual(health["modified"], 1)
            self.assertEqual(health["untracked"], 1)

            rc = digest_generator.main(
                [
                    "--repo-path",
                    str(repo),
                    "--days",
                    "1",
                    "--date",
                    "2026-12-08",
                    "--audit-health",
                    "--scan-diffs",
                    "--strict-audit",
                    "--format",
                    "markdown",
                    "json",
                ]
            )
            self.assertEqual(rc, 2)
            md = (repo / "reports" / "daily-digest-2026-12-08.md").read_text(encoding="utf-8")
            self.assertNotIn(fake_tok, md)
            self.assertIn("ghp_...O5P6", md)
            self.assertIn("TODO: replace key", md)

    def test_github_activity_with_mock_api(self) -> None:
        """fetch_github_activity gracefully parses mocked GitHub REST API responses."""

        class MockHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                body: object = []
                if "/pulls?state=open" in self.path:
                    body = [{"number": 10, "title": "Open PR", "user": {"login": "dev"}, "draft": False, "html_url": "https://github.com/o/r/pull/10", "updated_at": "2026-12-08T10:00:00Z"}]
                elif "/pulls?state=closed" in self.path:
                    body = [{"number": 9, "title": "Merged PR", "user": {"login": "dev"}, "merged_at": "2026-12-08T08:00:00Z", "html_url": "https://github.com/o/r/pull/9"}]
                elif "/issues?" in self.path:
                    body = [
                        {"number": 9, "title": "Merged PR", "pull_request": {}, "state": "closed", "user": {"login": "dev"}, "html_url": "u"},
                        {"number": 4, "title": "Bug Report", "state": "open", "user": {"login": "user2"}, "html_url": "https://github.com/o/r/issues/4"},
                    ]
                elif "/actions/runs" in self.path:
                    body = {"workflow_runs": [{"name": "Tests", "status": "completed", "conclusion": "success", "html_url": "https://github.com/o/r/actions/runs/1"}]}
                raw = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address
            orig_get = analyzer._gh_get_json

            def local_get(url: str, token: str | None):
                rewritten = url.replace("https://api.github.com", f"http://{host}:{port}")
                return orig_get(rewritten, token)

            # Clear container HTTP proxy so loopback succeeds
            with mock.patch.dict(os.environ, {"HTTP_PROXY": "", "HTTPS_PROXY": "", "http_proxy": "", "https_proxy": ""}):
                with mock.patch.object(analyzer, "_gh_get_json", side_effect=local_get):
                    gh = analyzer.fetch_github_activity(
                        "https://github.com/o/r",
                        "2026-12-08T00:00:00+00:00",
                        token="test",
                    )
            self.assertTrue(gh["enabled"])
            self.assertEqual(len(gh["open_prs"]), 1)
            self.assertEqual(len(gh["merged_prs"]), 1)
            self.assertEqual(len(gh["issues"]), 1)
            self.assertEqual(gh["issues"][0]["number"], 4)
            self.assertEqual(gh["workflow_runs"][0]["conclusion"], "success")
        finally:
            server.shutdown()
            server.server_close()

    def test_weekly_release_version_webhook_and_filters(self) -> None:
        """Verify --weekly filenames, --release-version, --no-since-last-run, filters, and webhooks."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp) / "rel")
            _commit_file(repo, "a.py", "a = 1\n", "feat: core module", author="Alice", email="a@example.com")
            _commit_file(repo, "b.py", "b = 1\n", "fix: patch bug", author="Bob", email="b@example.com")
            _commit_file(repo, "c.py", "c = 1\n", "chore: noisy deps", author="Dependabot", email="d@example.com")

            # Seed state at HEAD so incremental run sees nothing unless --weekly or --no-since-last-run
            head = git_utils.get_head_hash(str(repo))
            (repo / ".digest_state.json").write_text(json.dumps({"last_commit_hash": head}), encoding="utf-8")

            rc = digest_generator.main(
                [
                    "--repo-path",
                    str(repo),
                    "--weekly",
                    "--date",
                    "2026-12-08",
                    "--exclude-author",
                    "Dependabot,Ghost",
                    "--exclude-subject",
                    "noisy",
                    "--format",
                    "markdown",
                    "json",
                    "--update-release-notes",
                    "--release-version",
                    "v2.0.0",
                ]
            )
            self.assertEqual(rc, 0)
            weekly_md = repo / "reports" / "weekly-digest-2026-12-08.md"
            self.assertTrue(weekly_md.exists())
            weekly_json = json.loads((repo / "reports" / "weekly-digest-2026-12-08.json").read_text(encoding="utf-8"))
            self.assertEqual(weekly_json["period_label"], "Weekly")
            self.assertEqual(len(weekly_json["repositories"][0]["commits"]), 2)

            rn = (repo / "RELEASE_NOTES.md").read_text(encoding="utf-8")
            self.assertIn("### [v2.0.0] - 2026-12-08", rn)

            # --no-since-last-run also bypasses incremental HEAD lock
            rc2 = digest_generator.main(
                [
                    "--repo-path",
                    str(repo),
                    "--no-since-last-run",
                    "--days",
                    "1",
                    "--date",
                    "2026-12-08",
                    "--format",
                    "slack",
                    "--dry-run",
                ]
            )
            self.assertEqual(rc2, 0)

            slack_payload = renderers.build_webhook_payload(weekly_json, "slack")
            discord_payload = renderers.build_webhook_payload(weekly_json, "discord")
            self.assertIn("Weekly Git Digest", slack_payload["text"])
            self.assertIn("Weekly Git Digest", discord_payload["content"])


if __name__ == "__main__":
    unittest.main()
