#!/usr/bin/env python3
"""Track 02 Interactive CLI Agent: Flagsmith Reaper.

Connects to Flagsmith via Flagsmith CLI v2 (`--json --jq`), scans a target
directory for `flagsmith.hasFeature(...)` / `isFeatureEnabled(...)` checks,
generates clean code patches (using OpenAI/Anthropic if an API key is configured,
or a deterministic AST/brace-aware JS rewriter with `--offline-llm`), displays a
rich terminal summary + unified diff, pauses for human approval, applies the
patch, optionally opens a GitHub PR via `gh pr create`, and archives reaped
flags with `flagsmith feature update <name> --archive`.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
SCAN_EXTENSIONS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}

FLAG_JQ_FILTER = "[.[] | {name: .feature, enabled: .enabled, value: .value}]"
FEATURE_JQ_FILTER = "[.[] | {id: .id, name: .name, description: .description, is_archived: .is_archived}]"

FLAG_CHECK_RE = re.compile(
    r"flagsmith\.(hasFeature|isFeatureEnabled|getValue)\(\s*(['\"])([a-zA-Z0-9_.-]+)\2\s*\)"
)

LEGACY_KEYWORDS = ("legacy", "deprecated", "abandoned", "remove", "cleanup", "retired", "100%", "permanent")
PROTECT_KEYWORDS = ("do not remove", "gradual rollout", "progressive rollout", "active rollout", "keep active")
ACTIVE_KEYWORDS = ("rollout", "gradual", "experiment", "active", "keep")


class Ansi:
    """Minimal ANSI color helper (disabled automatically on non-TTY)."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text

    def bold(self, text: str) -> str:
        return self.wrap("1", text)

    def cyan(self, text: str) -> str:
        return self.wrap("36", text)

    def green(self, text: str) -> str:
        return self.wrap("32", text)

    def yellow(self, text: str) -> str:
        return self.wrap("33", text)

    def red(self, text: str) -> str:
        return self.wrap("31", text)

    def dim(self, text: str) -> str:
        return self.wrap("2", text)


@dataclass
class FlagCandidate:
    feature_id: int | None
    name: str
    enabled: bool
    value: Any
    description: str
    is_archived: bool
    action: str  # keep_enabled | remove_dead_branch | archive_only | keep_active | review
    reason: str
    references: list[dict[str, Any]]


def find_flagsmith_root(start_dir: Path) -> Path:
    """Locate nearest directory containing `flagsmith.json`."""
    for candidate in (start_dir.resolve(), *start_dir.resolve().parents, Path.cwd().resolve()):
        if (candidate / "flagsmith.json").is_file():
            return candidate
    return Path.cwd().resolve()


def run_flagsmith_jq(subcommand: list[str], jq_expr: str, root: Path) -> list[dict[str, Any]]:
    """Run `flagsmith <subcommand> --json --jq <expr>` and parse compact JSON."""
    binary = shutil.which("flagsmith")
    if not binary:
        raise RuntimeError(
            "`flagsmith` CLI not found on PATH. Install @flagsmith/flagsmith-cli "
            "and authenticate, or pass --demo for offline simulation."
        )
    cmd = [binary, *subcommand, "--json", "--jq", jq_expr]
    proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"Flagsmith CLI failed ({' '.join(cmd)}): {detail}")
    data = json.loads(proc.stdout)
    if not isinstance(data, list):
        raise RuntimeError(f"Expected JSON list from Flagsmith CLI, got {type(data).__name__}")
    return data


def demo_compact_data() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return compact `--json --jq` Flagsmith payloads for offline demo mode."""
    flags = [
        {"name": "legacy_checkout_v1", "enabled": True, "value": None},
        {"name": "dark_mode_beta", "enabled": False, "value": None},
        {"name": "ai_search_rollout", "enabled": True, "value": "2.0"},
    ]
    features = [
        {
            "id": 104201,
            "name": "legacy_checkout_v1",
            "description": "Legacy v1 checkout flow at 100% rollout. Safe to remove conditional and keep enabled branch.",
            "is_archived": False,
        },
        {
            "id": 104202,
            "name": "dark_mode_beta",
            "description": "Abandoned dark mode beta experiment (disabled globally). Remove dead branch.",
            "is_archived": False,
        },
        {
            "id": 104203,
            "name": "ai_search_rollout",
            "description": "Active gradual rollout for semantic AI search ranking boost. Do not remove.",
            "is_archived": False,
        },
    ]
    return flags, features


def scan_codebase(target_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Scan JS/TS files in `target_dir` for Flagsmith flag checks."""
    refs_by_flag: dict[str, list[dict[str, Any]]] = {}
    for root, dirs, files in os.walk(target_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fname in sorted(files):
            fpath = Path(root) / fname
            if fpath.suffix.lower() not in SCAN_EXTENSIONS:
                continue
            try:
                content = fpath.read_text(encoding="utf-8")
            except OSError:
                continue
            for lineno, line in enumerate(content.splitlines(), start=1):
                for match in FLAG_CHECK_RE.finditer(line):
                    method, _, flag_name = match.groups()
                    refs_by_flag.setdefault(flag_name, []).append(
                        {
                            "file": str(fpath),
                            "line": lineno,
                            "method": method,
                            "text": line.strip(),
                        }
                    )
    return refs_by_flag


def classify_candidate(
    flag: dict[str, Any],
    feature: dict[str, Any],
    refs: list[dict[str, Any]],
) -> FlagCandidate:
    """Determine whether a flag should be reaped (and how) or kept untouched."""
    name = str(flag.get("name", ""))
    enabled = bool(flag.get("enabled", False))
    value = flag.get("value")
    description = str(feature.get("description") or "")
    is_archived = bool(feature.get("is_archived", False))
    haystack = f"{name} {description}".lower()

    if is_archived:
        action, reason = "keep_active", "Already archived in Flagsmith."
    elif any(kw in haystack for kw in PROTECT_KEYWORDS):
        action, reason = "keep_active", "Active rollout/experiment; leave untouched."
    elif any(kw in haystack for kw in LEGACY_KEYWORDS) or ("beta" in name.lower() and not enabled):
        if enabled:
            action = "keep_enabled"
            reason = "100% rolled-out / legacy flag is enabled; keep enabled path and drop fallback."
        else:
            action = "remove_dead_branch"
            reason = "Disabled / abandoned flag; remove dead branch and keep fallback."
    elif any(kw in haystack for kw in ACTIVE_KEYWORDS):
        action, reason = "keep_active", "Active rollout/experiment; leave untouched."
    elif not refs:
        action, reason = "archive_only", "Orphaned flag (0 code references); safe to archive."
    elif value is not None:
        action, reason = "keep_active", "Dynamic config value without deprecation markers."
    else:
        action = "keep_enabled" if enabled else "remove_dead_branch"
        reason = "Stale static flag; inspect diff carefully before approving."

    return FlagCandidate(
        feature_id=feature.get("id"),
        name=name,
        enabled=enabled,
        value=value,
        description=description,
        is_archived=is_archived,
        action=action,
        reason=reason,
        references=refs,
    )


def find_matching_brace(text: str, open_idx: int) -> int:
    """Find the closing `}` matching `{` at `open_idx`, respecting strings and comments."""
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        # Line comment
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        # Block comment
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        # String or template literal
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("Unbalanced braces while parsing conditional block")


def strip_unused_flagsmith_import(source: str) -> str:
    """Remove `flagsmith` import/require if no `flagsmith.` references remain."""
    if re.search(r"\bflagsmith\.", source):
        return source
    lines = source.splitlines(keepends=True)
    cleaned: list[str] = []
    for line in lines:
        if re.match(
            r"^\s*(?:const|let|var)\s+flagsmith\s*=\s*require\(\s*['\"]@flagsmith/flagsmith['\"]\s*\)\s*;?\s*$",
            line.strip("\r\n"),
        ):
            continue
        if re.match(
            r"^\s*import\s+flagsmith\s+from\s+['\"]@flagsmith/flagsmith['\"]\s*;?\s*$",
            line.strip("\r\n"),
        ):
            continue
        cleaned.append(line)
    result = "".join(cleaned)
    return re.sub(r"^\n+", "", result)


def dedent_block(block: str, target_indent: str) -> str:
    """Dedent a `{ ... }` inner block and re-indent cleanly to `target_indent`."""
    raw_lines = block.splitlines()
    while raw_lines and not raw_lines[0].strip():
        raw_lines.pop(0)
    while raw_lines and not raw_lines[-1].strip():
        raw_lines.pop()
    if not raw_lines:
        return ""
    dedented = textwrap.dedent("\n".join(raw_lines))
    return "\n".join((f"{target_indent}{ln}" if ln.strip() else "") for ln in dedented.splitlines())


def deterministic_rewrite_js(source: str, candidate: FlagCandidate) -> str:
    """Deterministically remove a Flagsmith `if/else` conditional from JS source."""
    pattern = re.compile(
        rf"([ \t]*)if\s*\(\s*flagsmith\.(?:hasFeature|isFeatureEnabled)\(\s*(['\"]){re.escape(candidate.name)}\2\s*\)\s*\)\s*\{{"
    )
    updated = source
    while True:
        match = pattern.search(updated)
        if not match:
            break
        line_start = updated.rfind("\n", 0, match.start()) + 1
        indent = match.group(1)
        open_brace = match.end() - 1
        close_brace = find_matching_brace(updated, open_brace)
        if_body = updated[open_brace + 1 : close_brace]

        after = updated[close_brace + 1 :]
        else_match = re.match(r"\s*else\s*\{", after)
        if else_match:
            else_open = close_brace + 1 + else_match.end() - 1
            else_close = find_matching_brace(updated, else_open)
            else_body = updated[else_open + 1 : else_close]
            stmt_end = else_close + 1
        else:
            else_body = ""
            stmt_end = close_brace + 1

        if candidate.action == "keep_enabled":
            replacement_body = dedent_block(if_body, indent)
        elif candidate.action == "remove_dead_branch":
            replacement_body = dedent_block(else_body, indent) if else_body.strip() else ""
        else:
            break

        trailing = updated[stmt_end:]
        if not replacement_body and trailing.startswith("\n"):
            trailing = trailing[1:]

        updated = updated[:line_start] + replacement_body + trailing

    updated = strip_unused_flagsmith_import(updated)
    updated = re.sub(r"\n{3,}", "\n\n", updated)
    return updated


def call_llm_rewrite(source: str, file_path: str, candidate: FlagCandidate) -> str | None:
    """Use OpenAI or Anthropic via HTTPS if API key env var is set; return None on skip/failure."""
    openai_key = os.environ.get("OPENAI_API_KEY")
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY")
    if not openai_key and not anthropic_key:
        return None

    directive = (
        "Keep ONLY the enabled (`if`) branch and remove the `else`/fallback branch."
        if candidate.action == "keep_enabled"
        else "Remove the dead `if` branch and keep ONLY the `else`/fallback branch."
    )
    prompt = (
        f"Refactor `{file_path}` to remove the stale Flagsmith feature flag `{candidate.name}`.\n"
        f"Rule: {directive}\n"
        f"Remove the `@flagsmith/flagsmith` import/require if `flagsmith` is no longer used in the file.\n"
        f"Preserve all comments/behavior of the surviving branch. Return ONLY the complete updated file content "
        f"with no markdown fences.\n\n"
        f"--- FILE START ---\n{source}\n--- FILE END ---"
    )

    try:
        if openai_key:
            model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
            body = json.dumps(
                {
                    "model": model,
                    "temperature": 0,
                    "messages": [
                        {"role": "system", "content": "You are a precise code refactoring assistant."},
                        {"role": "user", "content": prompt},
                    ],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {openai_key}",
                },
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            text = payload["choices"][0]["message"]["content"]
        else:
            model = os.environ.get("ANTHROPIC_MODEL", "claude-3-5-sonnet-latest")
            body = json.dumps(
                {
                    "model": model,
                    "max_tokens": 4096,
                    "temperature": 0,
                    "messages": [{"role": "user", "content": prompt}],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/messages",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "x-api-key": anthropic_key or "",
                    "anthropic-version": "2023-06-01",
                },
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            text = payload["content"][0]["text"]

        cleaned = re.sub(r"^```[a-zA-Z]*\n|\n```$", "", text.strip()) + "\n"
        if candidate.name in cleaned:
            return None
        return cleaned
    except (urllib.error.URLError, KeyError, IndexError, json.JSONDecodeError, TimeoutError):
        return None


def generate_patches(
    candidates: list[FlagCandidate],
    offline_llm: bool,
) -> tuple[dict[Path, tuple[str, str]], str]:
    """Generate `{path: (original_text, updated_text)}` and return engine label."""
    patches: dict[Path, tuple[str, str]] = {}
    used_llm = False

    for cand in candidates:
        if cand.action not in {"keep_enabled", "remove_dead_branch"}:
            continue
        files_to_edit = sorted({Path(ref["file"]) for ref in cand.references})
        for fpath in files_to_edit:
            original = patches[fpath][0] if fpath in patches else fpath.read_text(encoding="utf-8")
            current = patches[fpath][1] if fpath in patches else original

            rewritten: str | None = None
            if not offline_llm:
                rewritten = call_llm_rewrite(current, str(fpath), cand)
                if rewritten is not None:
                    used_llm = True

            if rewritten is None:
                rewritten = deterministic_rewrite_js(current, cand)

            if rewritten != original:
                patches[fpath] = (original, rewritten)

    engine = "llm-api" if used_llm else "deterministic-offline-rewriter"
    return patches, engine


def print_summary(
    ansi: Ansi,
    candidates: list[FlagCandidate],
    patches: dict[Path, tuple[str, str]],
    engine: str,
    demo: bool,
) -> None:
    """Render terminal summary table and colored unified diff."""
    print()
    print(ansi.bold("=== Flagsmith Reaper — Audit & Cleanup Plan ==="))
    print(ansi.dim(f"Flagsmith source: {'demo payloads' if demo else 'flagsmith CLI (--json --jq)'} | Patch engine: {engine}"))
    print()

    header = f"{'FLAG':<24} {'ENABLED':<9} {'REFS':<6} {'ACTION':<20} {'RATIONALE'}"
    print(ansi.bold(header))
    print("-" * 92)
    for c in candidates:
        action_label = c.action
        if c.action in {"keep_enabled", "remove_dead_branch", "archive_only"}:
            action_colored = ansi.yellow(f"{action_label:<20}")
        else:
            action_colored = ansi.green(f"{action_label:<20}")
        print(
            f"{c.name:<24} {str(c.enabled):<9} {len(c.references):<6} {action_colored} {c.reason}"
        )

    print()
    if not patches:
        print(ansi.dim("No code patches needed."))
        return

    print(ansi.bold("--- Proposed Unified Diff ---"))
    for fpath, (before, after) in patches.items():
        rel = str(fpath).replace("\\", "/")
        diff_lines = difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
        )
        for line in diff_lines:
            stripped = line.rstrip("\n")
            if stripped.startswith("+++") or stripped.startswith("---"):
                print(ansi.bold(stripped))
            elif stripped.startswith("@@"):
                print(ansi.cyan(stripped))
            elif stripped.startswith("+"):
                print(ansi.green(stripped))
            elif stripped.startswith("-"):
                print(ansi.red(stripped))
            else:
                print(stripped)
    print()


def archive_flag(flag_name: str, root: Path, demo: bool, ansi: Ansi) -> None:
    """Archive a reaped feature via `flagsmith feature update <name> --archive`."""
    if demo:
        print(ansi.green(f"[demo] Would run: flagsmith feature update {flag_name} --archive"))
        return
    binary = shutil.which("flagsmith")
    if not binary:
        raise RuntimeError("`flagsmith` CLI not found on PATH; cannot archive flag.")
    cmd = [binary, "feature", "update", flag_name, "--archive"]
    proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"Failed to archive `{flag_name}`: {detail}")
    print(ansi.green(f"Archived feature in Flagsmith: {flag_name}"))


def maybe_create_branch_and_pr(
    patched_files: list[Path],
    reaped_names: list[str],
    repo_root: Path,
    ansi: Ansi,
) -> None:
    """Create a git branch, commit patched files, and open a PR if `origin` + `gh` exist."""
    if not shutil.which("git"):
        print(ansi.yellow("`git` not found; skipping branch/commit step."))
        return

    in_repo = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if in_repo.returncode != 0:
        print(ansi.yellow("Not inside a git repository; skipping branch/PR step."))
        return

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    branch_name = f"chore/reap-flags-{stamp}"
    subprocess.run(["git", "checkout", "-b", branch_name], cwd=str(repo_root), check=True)
    subprocess.run(["git", "add", *[str(p) for p in patched_files]], cwd=str(repo_root), check=True)
    commit_msg = f"chore: reap stale feature flags ({', '.join(reaped_names)})"
    subprocess.run(["git", "commit", "-m", commit_msg], cwd=str(repo_root), check=True)
    print(ansi.green(f"Committed cleanup on branch `{branch_name}`."))

    remote = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if remote.returncode != 0 or not remote.stdout.strip():
        print(ansi.dim("No `origin` git remote configured; skipping `gh pr create`."))
        return

    if not shutil.which("gh"):
        print(ansi.yellow("`gh` CLI not found; skipping `gh pr create`."))
        return

    pr_body = (
        "Automated stale feature flag cleanup via `flagsmith-reaper`.\n\n"
        f"Reaped flags: {', '.join(f'`{n}`' for n in reaped_names)}\n"
    )
    subprocess.run(["git", "push", "-u", "origin", branch_name], cwd=str(repo_root), check=True)
    pr_proc = subprocess.run(
        ["gh", "pr", "create", "--title", commit_msg, "--body", pr_body],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if pr_proc.returncode == 0:
        print(ansi.green(f"Opened PR: {pr_proc.stdout.strip()}"))
    else:
        print(ansi.yellow(f"Skipped PR creation: {pr_proc.stderr.strip() or pr_proc.stdout.strip()}"))


def run_post_patch_tests(target_dir: Path, ansi: Ansi) -> bool:
    """Run `node <target_dir>/test.js` if present."""
    test_file = target_dir / "test.js"
    if not test_file.is_file() or not shutil.which("node"):
        return True
    proc = subprocess.run(["node", str(test_file)], capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        print(ansi.green(f"Verification passed: node {test_file} -> {proc.stdout.strip()}"))
        return True
    print(ansi.red(f"Verification FAILED: {proc.stderr.strip() or proc.stdout.strip()}"))
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Interactive Flagsmith Reaper CLI Agent (Track 02).")
    parser.add_argument("--target", default="./sample-app", help="Target codebase directory to scan and clean.")
    parser.add_argument(
        "--offline-llm",
        action="store_true",
        help="Force deterministic AST/regex patch generation without calling OpenAI/Anthropic.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Use offline Flagsmith CLI v2 demo payloads instead of calling the `flagsmith` binary.",
    )
    parser.add_argument(
        "--no-git",
        action="store_true",
        help="Apply patches locally without creating a git branch/commit/PR.",
    )
    args = parser.parse_args(argv)

    ansi = Ansi(enabled=sys.stdout.isatty())
    target_dir = Path(args.target)
    if not target_dir.exists():
        print(ansi.red(f"Error: target directory not found: {target_dir}"), file=sys.stderr)
        return 1

    flagsmith_root = find_flagsmith_root(target_dir)

    try:
        if args.demo:
            flags, features = demo_compact_data()
        else:
            flags = run_flagsmith_jq(["flag", "list"], FLAG_JQ_FILTER, flagsmith_root)
            features = run_flagsmith_jq(["feature", "list"], FEATURE_JQ_FILTER, flagsmith_root)
    except RuntimeError as exc:
        print(ansi.red(f"Error: {exc}"), file=sys.stderr)
        return 1

    feature_by_name = {f.get("name"): f for f in features if f.get("name")}
    refs_by_flag = scan_codebase(target_dir)

    candidates = [
        classify_candidate(flag, feature_by_name.get(flag.get("name"), {}), refs_by_flag.get(flag.get("name"), []))
        for flag in flags
    ]

    reap_candidates = [c for c in candidates if c.action in {"keep_enabled", "remove_dead_branch", "archive_only"}]
    patches, engine = generate_patches(candidates, offline_llm=args.offline_llm)

    print_summary(ansi, candidates, patches, engine=engine, demo=args.demo)

    if not reap_candidates:
        print(ansi.green("No stale flags to reap. Everything looks clean!"))
        return 0

    try:
        answer = input(
            ansi.bold("Approve code cleanup, git branch/PR creation, and Flagsmith flag archival? [y/N] ")
        ).strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = ""
        print()

    if answer not in {"y", "yes"}:
        print(ansi.yellow("Aborted by user. No files, git branches, or Flagsmith flags were modified."))
        return 0

    # Apply patches safely (keep backups for rollback if tests fail)
    backups = {fpath: before for fpath, (before, _) in patches.items()}
    try:
        for fpath, (_, after) in patches.items():
            fpath.write_text(after, encoding="utf-8")
            print(ansi.green(f"Updated {fpath}"))

        if not run_post_patch_tests(target_dir, ansi):
            for fpath, before in backups.items():
                fpath.write_text(before, encoding="utf-8")
            print(ansi.red("Rolled back code changes because verification tests failed."))
            return 1

        reaped_names = [c.name for c in reap_candidates]
        if patches and not args.no_git:
            maybe_create_branch_and_pr(list(patches.keys()), reaped_names, flagsmith_root, ansi)

        for name in reaped_names:
            archive_flag(name, flagsmith_root, demo=args.demo, ansi=ansi)

    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        print(ansi.red(f"Execution error: {exc}"), file=sys.stderr)
        return 1

    print(ansi.bold(ansi.green("\nFlagsmith Reaper completed successfully!")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
