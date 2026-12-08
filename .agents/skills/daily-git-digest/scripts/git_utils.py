"""Git extraction, diff statistics, health checks, and remote URL utilities."""

from __future__ import annotations

import os
import re
import subprocess
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

EMPTY_TREE_HASH = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

_RECORD_SEP = "\x1e"
_FIELD_SEP = "\x1f"

_SECRET_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("AWS Access Key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub Token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("Private Key Header", re.compile(r"-----BEGIN (?:RSA|EC|OPENSSH|DSA|PGP) PRIVATE KEY-----")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
]

_TODO_PATTERN = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b[:\s-]*(.*)$")


def run_git(
    args: List[str],
    cwd: str,
    input_text: Optional[str] = None,
) -> Tuple[int, str, str]:
    """Run a git command cleanly and return (returncode, stdout, stderr)."""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            input=input_text,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return proc.returncode, proc.stdout, proc.stderr
    except OSError as exc:
        return 1, "", str(exc)


def run_git_stdout(args: List[str], cwd: str) -> str:
    """Return stripped stdout when git exits 0, or empty string otherwise."""
    rc, out, _ = run_git(args, cwd)
    return out.strip() if rc == 0 else ""


def is_git_repo(repo_path: str) -> bool:
    """Return True if repo_path is inside a git work tree."""
    return run_git_stdout(["rev-parse", "--is-inside-work-tree"], repo_path) == "true"


def discover_git_repos(scan_dir: str, max_depth: int = 2) -> List[str]:
    """Discover git repository root directories under scan_dir."""
    root_abs = os.path.abspath(scan_dir)
    if not os.path.isdir(root_abs):
        return []

    found: List[str] = []
    if os.path.exists(os.path.join(root_abs, ".git")):
        found.append(root_abs)
        return found

    skip_dirs = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache"}
    base_depth = root_abs.rstrip(os.sep).count(os.sep)

    for current, dirs, _ in os.walk(root_abs):
        depth = current.rstrip(os.sep).count(os.sep) - base_depth
        if os.path.exists(os.path.join(current, ".git")):
            found.append(current)
            dirs[:] = []
            continue
        if depth >= max_depth:
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not d.startswith("."))

    return sorted(found)


def get_repo_name(repo_path: str) -> str:
    """Determine the repository folder name."""
    toplevel = run_git_stdout(["rev-parse", "--show-toplevel"], repo_path)
    if toplevel:
        return os.path.basename(os.path.abspath(toplevel))
    return os.path.basename(os.path.abspath(repo_path))


def get_current_branch(repo_path: str) -> str:
    """Return the active branch name, or a detached HEAD identifier."""
    branch = run_git_stdout(["rev-parse", "--abbrev-ref", "HEAD"], repo_path)
    if not branch or branch == "HEAD":
        short = run_git_stdout(["rev-parse", "--short", "HEAD"], repo_path)
        return f"detached@{short}" if short else "HEAD"
    return branch


def get_head_hash(repo_path: str, ref: str = "HEAD") -> str:
    """Resolve a git ref to its full commit SHA."""
    return run_git_stdout(["rev-parse", "--verify", f"{ref}^{{commit}}"], repo_path)


def commit_exists(repo_path: str, commit_hash: str) -> bool:
    """Return True if commit_hash resolves cleanly in the git object database."""
    if not commit_hash:
        return False
    rc, _, _ = run_git(["cat-file", "-e", f"{commit_hash}^{{commit}}"], repo_path)
    return rc == 0


def get_remote_web_url(repo_path: str, remote: str = "origin") -> Optional[str]:
    """Normalize a git remote URL into an HTTPS repository web URL without credentials."""
    raw = run_git_stdout(["remote", "get-url", remote], repo_path)
    if not raw:
        return None
    raw = raw.strip()
    if raw.endswith(".git"):
        raw = raw[:-4]

    # SSH scp-like syntax: git@github.com:owner/repo
    scp_match = re.match(r"^(?:[^@]+@)?([^:/]+):(.+)$", raw)
    if scp_match and "://" not in raw:
        host, path = scp_match.group(1), scp_match.group(2).lstrip("/")
        return f"https://{host}/{path}"

    # ssh:// or https:// or http:// (strip optional username/password)
    scheme_match = re.match(r"^(https?|ssh)://(?:[^@/]+@)?([^/]+)/(.+)$", raw)
    if scheme_match:
        scheme = "https" if scheme_match.group(1) == "ssh" else scheme_match.group(1)
        host = scheme_match.group(2)
        path = scheme_match.group(3).lstrip("/")
        return f"{scheme}://{host}/{path}"

    return None


def parse_github_owner_repo(web_url: Optional[str]) -> Optional[Tuple[str, str]]:
    """Extract (owner, repo) if web_url points to a GitHub repository."""
    if not web_url:
        return None
    m = re.match(r"^https?://github\.com/([^/]+)/([^/]+?)/?$", web_url)
    if not m:
        return None
    return m.group(1), m.group(2)


def get_latest_tag(repo_path: str, ref: str = "HEAD") -> Optional[str]:
    """Return the most recent reachable tag from ref, if any."""
    tag = run_git_stdout(["describe", "--tags", "--abbrev=0", ref], repo_path)
    return tag or None


def get_tags_in_range(repo_path: str, commit_hashes: List[str]) -> List[Dict[str, str]]:
    """Return tags pointing directly to any commit in commit_hashes."""
    if not commit_hashes:
        return []
    commit_set = set(commit_hashes)
    raw = run_git_stdout(
        ["for-each-ref", "--format=%(refname:short)\x1f%(objectname)\x1f%(*objectname)\x1f%(creatordate:iso-strict)", "refs/tags"],
        repo_path,
    )
    if not raw:
        return []
    tags: List[Dict[str, str]] = []
    for line in raw.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 4:
            continue
        tag_name, obj, deref, created = parts[0], parts[1], parts[2], parts[3]
        target = deref or obj
        if target in commit_set:
            tags.append({"name": tag_name, "commit": target, "date": created})
    return tags


def fetch_commits(
    repo_path: str,
    rev_range: Optional[str] = None,
    since_iso: Optional[str] = None,
    until_iso: Optional[str] = None,
    branch: Optional[str] = None,
    all_branches: bool = False,
    hashes: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Fetch commit records including parents and full message body."""
    fmt = (
        f"%h{_FIELD_SEP}%H{_FIELD_SEP}%an{_FIELD_SEP}%ae{_FIELD_SEP}"
        f"%aI{_FIELD_SEP}%P{_FIELD_SEP}%s{_FIELD_SEP}%b{_RECORD_SEP}"
    )
    args = ["log", f"--format={fmt}", "--date=iso-strict"]
    stdin_data: Optional[str] = None

    if hashes is not None:
        if not hashes:
            return []
        args.extend(["--no-walk=unsorted", "--stdin"])
        stdin_data = "\n".join(hashes) + "\n"
    else:
        if all_branches:
            args.append("--all")
        if rev_range:
            args.append(rev_range)
        elif branch:
            args.append(branch)
        if since_iso:
            args.append(f"--since={since_iso}")
        if until_iso:
            args.append(f"--until={until_iso}")

    rc, raw_output, _ = run_git(args, repo_path, input_text=stdin_data)
    if rc != 0 or not raw_output.strip():
        return []

    commits: List[Dict[str, Any]] = []
    for record in raw_output.split(_RECORD_SEP):
        record = record.strip("\r\n ")
        if not record:
            continue
        parts = record.split(_FIELD_SEP)
        if len(parts) < 7:
            continue
        parents = [p for p in parts[5].strip().split() if p]
        body = parts[7].strip() if len(parts) > 7 else ""
        commits.append(
            {
                "short_hash": parts[0].strip(),
                "full_hash": parts[1].strip(),
                "author": parts[2].strip(),
                "email": parts[3].strip(),
                "date": parts[4].strip(),
                "parents": parents,
                "is_merge": len(parents) > 1,
                "subject": parts[6].strip(),
                "body": body,
            }
        )
    return commits


def _empty_diff_metrics() -> Dict[str, Any]:
    return {
        "files_changed": 0,
        "insertions": 0,
        "deletions": 0,
        "net_files_changed": 0,
        "net_insertions": 0,
        "net_deletions": 0,
        "top_files": [],
        "extensions": [],
        "contributors": [],
        "binary_files": 0,
    }


def _parse_shortstat(stat_text: str) -> Tuple[int, int, int]:
    files = re.search(r"(\d+)\s+file", stat_text)
    ins = re.search(r"(\d+)\s+insertion", stat_text)
    dels = re.search(r"(\d+)\s+deletion", stat_text)
    return (
        int(files.group(1)) if files else 0,
        int(ins.group(1)) if ins else 0,
        int(dels.group(1)) if dels else 0,
    )


def fetch_diff_and_churn_metrics(
    repo_path: str,
    commits: List[Dict[str, Any]],
    rev_range: Optional[str] = None,
    use_net_range: bool = True,
    top_n_files: int = 10,
) -> Dict[str, Any]:
    """Compute per-commit file churn, extension breakdown, author stats, and net diff."""
    if not commits:
        return _empty_diff_metrics()

    commit_map = {c["full_hash"]: c for c in commits}
    hashes_input = "\n".join(c["full_hash"] for c in commits) + "\n"
    rc, raw_numstat, _ = run_git(
        [
            "log",
            "--no-walk=unsorted",
            "--stdin",
            "--root",
            "-m",
            "--first-parent",
            "--numstat",
            "--format=__COMMIT__:%H",
        ],
        repo_path,
        input_text=hashes_input,
    )

    file_stats: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"insertions": 0, "deletions": 0, "touches": 0, "is_binary": False}
    )
    author_stats: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"commits": 0, "insertions": 0, "deletions": 0, "files": set()}
    )
    ext_stats: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"files": set(), "insertions": 0, "deletions": 0}
    )

    for c in commits:
        author_stats[c["author"]]["commits"] += 1

    total_ins = 0
    total_dels = 0
    binary_paths = set()
    current_hash: Optional[str] = None

    if rc == 0 and raw_numstat:
        for line in raw_numstat.splitlines():
            line = line.strip("\r\n")
            if not line:
                continue
            if line.startswith("__COMMIT__:"):
                current_hash = line.split(":", 1)[1].strip()
                continue
            parts = line.split("\t", 2)
            if len(parts) != 3 or current_hash not in commit_map:
                continue
            ins_raw, del_raw, path = parts
            commit_obj = commit_map[current_hash]
            # Merge commits already bring child commits in most logs; skip double-counting
            # lines on merge commits unless there are only merge commits.
            is_merge_commit = commit_obj.get("is_merge", False)
            is_bin = ins_raw == "-" or del_raw == "-"
            ins_val = 0 if is_bin else int(ins_raw)
            del_val = 0 if is_bin else int(del_raw)

            f_entry = file_stats[path]
            f_entry["touches"] += 1
            if is_bin:
                f_entry["is_binary"] = True
                binary_paths.add(path)
            if not is_merge_commit:
                f_entry["insertions"] += ins_val
                f_entry["deletions"] += del_val
                total_ins += ins_val
                total_dels += del_val

                a_entry = author_stats[commit_obj["author"]]
                a_entry["insertions"] += ins_val
                a_entry["deletions"] += del_val
                a_entry["files"].add(path)

                _, ext = os.path.splitext(path)
                ext_label = ext.lower() if ext else "(no ext)"
                e_entry = ext_stats[ext_label]
                e_entry["files"].add(path)
                e_entry["insertions"] += ins_val
                e_entry["deletions"] += del_val
            else:
                author_stats[commit_obj["author"]]["files"].add(path)

    # Resolve net diff carefully without broken reflog @{date} syntax
    net_files = len(file_stats)
    net_ins = total_ins
    net_dels = total_dels

    if use_net_range:
        diff_range: Optional[str] = rev_range
        if not diff_range:
            oldest = commits[-1]
            newest = commits[0]
            base = oldest["parents"][0] if oldest.get("parents") else EMPTY_TREE_HASH
            diff_range = f"{base}..{newest['full_hash']}"
        elif ".." in diff_range:
            left = diff_range.split("..", 1)[0].strip()
            if left and not commit_exists(repo_path, left):
                diff_range = f"{EMPTY_TREE_HASH}..{diff_range.split('..', 1)[1].strip()}"

        if diff_range:
            if ".." in diff_range:
                a, b = diff_range.split("..", 1)
                rc_d, stat_out, _ = run_git(["diff", "--shortstat", a, b], repo_path)
            else:
                rc_d, stat_out, _ = run_git(["diff", "--shortstat", diff_range], repo_path)
            if rc_d == 0 and stat_out.strip():
                net_files, net_ins, net_dels = _parse_shortstat(stat_out)
            elif rc_d == 0 and not stat_out.strip():
                net_files, net_ins, net_dels = 0, 0, 0

    top_files = sorted(
        (
            {
                "path": p,
                "insertions": v["insertions"],
                "deletions": v["deletions"],
                "churn": v["insertions"] + v["deletions"],
                "touches": v["touches"],
                "is_binary": v["is_binary"],
            }
            for p, v in file_stats.items()
        ),
        key=lambda x: (-x["churn"], -x["touches"], x["path"]),
    )[:top_n_files]

    extensions = sorted(
        (
            {
                "ext": ext,
                "files": len(v["files"]),
                "insertions": v["insertions"],
                "deletions": v["deletions"],
            }
            for ext, v in ext_stats.items()
        ),
        key=lambda x: (-(x["insertions"] + x["deletions"]), -x["files"], x["ext"]),
    )

    contributors = sorted(
        (
            {
                "author": author,
                "commits": v["commits"],
                "insertions": v["insertions"],
                "deletions": v["deletions"],
                "files_touched": len(v["files"]),
            }
            for author, v in author_stats.items()
        ),
        key=lambda x: (-x["commits"], -(x["insertions"] + x["deletions"]), x["author"].lower()),
    )

    return {
        "files_changed": net_files,
        "insertions": net_ins,
        "deletions": net_dels,
        "commit_files_touched": len(file_stats),
        "commit_insertions": total_ins,
        "commit_deletions": total_dels,
        "top_files": top_files,
        "extensions": extensions[:10],
        "contributors": contributors,
        "binary_files": len(binary_paths),
    }


def _redact_secret(val: str) -> str:
    """Mask secret tokens while preserving short prefix/suffix hints for triage."""
    if len(val) <= 8:
        return "****"
    return f"{val[:4]}...{val[-4:]}"


def scan_diff_hygiene(
    repo_path: str,
    commits: List[Dict[str, Any]],
    large_file_bytes: int = 512 * 1024,
) -> Dict[str, Any]:
    """Scan added lines across commits for TODO/FIXME markers, secret patterns, and large files."""
    non_merge_hashes = [c["full_hash"] for c in commits if not c.get("is_merge")]
    if not non_merge_hashes:
        return {"todos": [], "potential_secrets": [], "large_files": []}

    short_by_full = {c["full_hash"]: c["short_hash"] for c in commits}
    rc, patch_out, _ = run_git(
        ["log", "--no-walk=unsorted", "--stdin", "--root", "-p", "-U0", "--format=__COMMIT__:%H"],
        repo_path,
        input_text="\n".join(non_merge_hashes) + "\n",
    )

    todos: List[Dict[str, str]] = []
    potential_secrets: List[Dict[str, str]] = []
    seen_todos = set()
    seen_secrets = set()

    if rc == 0 and patch_out:
        cur_commit = ""
        cur_file = ""
        for line in patch_out.splitlines():
            if line.startswith("__COMMIT__:"):
                cur_commit = short_by_full.get(line.split(":", 1)[1].strip(), "")
            elif line.startswith("+++ b/"):
                cur_file = line[6:].strip()
            elif line.startswith("+") and not line.startswith("+++"):
                added = line[1:]
                todo_m = _TODO_PATTERN.search(added)
                if todo_m and len(todos) < 25:
                    text = f"{todo_m.group(1)}: {todo_m.group(2).strip()}".strip(": ")
                    key = (cur_commit, cur_file, text)
                    if key not in seen_todos:
                        seen_todos.add(key)
                        todos.append({"commit": cur_commit, "file": cur_file, "text": text[:120]})

                for rule_name, pat in _SECRET_PATTERNS:
                    sec_m = pat.search(added)
                    if sec_m:
                        key = (cur_commit, cur_file, rule_name)
                        if key not in seen_secrets:
                            seen_secrets.add(key)
                            potential_secrets.append(
                                {
                                    "commit": cur_commit,
                                    "file": cur_file,
                                    "rule": rule_name,
                                    "sample": _redact_secret(sec_m.group(0)),
                                }
                            )

    # Check large blobs introduced in these commits
    large_files: List[Dict[str, Any]] = []
    seen_blobs = set()
    rc_tree, tree_out, _ = run_git(
        ["log", "--no-walk=unsorted", "--stdin", "--root", "--raw", "--format=__COMMIT__:%H"],
        repo_path,
        input_text="\n".join(non_merge_hashes) + "\n",
    )
    if rc_tree == 0 and tree_out:
        blob_entries: List[Tuple[str, str, str]] = []
        cur_c = ""
        for line in tree_out.splitlines():
            if line.startswith("__COMMIT__:"):
                cur_c = short_by_full.get(line.split(":", 1)[1].strip(), "")
            elif line.startswith(":"):
                meta_path = line.split("\t", 1)
                if len(meta_path) != 2:
                    continue
                cols = meta_path[0].split()
                if len(cols) >= 4:
                    dst_sha = cols[3]
                    if set(dst_sha) != {"0"} and dst_sha not in seen_blobs:
                        seen_blobs.add(dst_sha)
                        blob_entries.append((dst_sha, cur_c, meta_path[1]))
        if blob_entries:
            rc_sz, sz_out, _ = run_git(
                ["cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)"],
                repo_path,
                input_text="\n".join(b[0] for b in blob_entries) + "\n",
            )
            if rc_sz == 0:
                meta_map = {b[0]: (b[1], b[2]) for b in blob_entries}
                for sz_line in sz_out.splitlines():
                    sp = sz_line.split()
                    if len(sp) == 3 and sp[1] == "blob":
                        sha, size_bytes = sp[0], int(sp[2])
                        if size_bytes >= large_file_bytes:
                            c_hash, path = meta_map.get(sha, ("", ""))
                            large_files.append(
                                {
                                    "commit": c_hash,
                                    "path": path,
                                    "size_kb": round(size_bytes / 1024, 1),
                                }
                            )

    return {
        "todos": todos,
        "potential_secrets": potential_secrets,
        "large_files": sorted(large_files, key=lambda x: -x["size_kb"]),
    }


def get_repo_health(repo_path: str) -> Dict[str, Any]:
    """Inspect working tree status, stashes, upstream sync, and merged branches."""
    _, raw_porcelain, _ = run_git(["status", "--porcelain"], repo_path)
    porcelain = raw_porcelain.rstrip("\r\n")
    staged = modified = untracked = 0
    if porcelain:
        for line in porcelain.splitlines():
            if line.startswith("??"):
                untracked += 1
            else:
                if line[0] != " ":
                    staged += 1
                if len(line) > 1 and line[1] != " ":
                    modified += 1

    stashes_raw = run_git_stdout(["stash", "list"], repo_path)
    stash_count = len(stashes_raw.splitlines()) if stashes_raw else 0

    ahead = behind = None
    upstream = run_git_stdout(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], repo_path)
    if upstream:
        lr = run_git_stdout(["rev-list", "--left-right", "--count", f"{upstream}...HEAD"], repo_path)
        parts = lr.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            behind, ahead = int(parts[0]), int(parts[1])

    current_branch = get_current_branch(repo_path)
    merged_raw = run_git_stdout(["branch", "--merged"], repo_path)
    stale_merged = []
    protected = {current_branch, "main", "master", "develop"}
    if merged_raw:
        for line in merged_raw.splitlines():
            b = line.lstrip("* ").strip()
            if b and b not in protected and not b.startswith("("):
                stale_merged.append(b)

    describe = run_git_stdout(["describe", "--tags", "--long"], repo_path)
    return {
        "clean": staged == 0 and modified == 0 and untracked == 0,
        "staged": staged,
        "modified": modified,
        "untracked": untracked,
        "stash_count": stash_count,
        "upstream": upstream or None,
        "ahead": ahead,
        "behind": behind,
        "stale_merged_branches": stale_merged,
        "latest_describe": describe or None,
    }
