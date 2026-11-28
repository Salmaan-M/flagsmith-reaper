#!/usr/bin/env python3
"""Zero-dependency Flagsmith flag-debt audit & token-savings calculator.

Runs `flagsmith flag list --json` and `flagsmith feature list --json` (or uses
realistic demo payloads with `--demo`), projects them using the exact jq schemas
documented in `skills/flag-debt-reaper/SKILL.md`, measures raw vs. filtered token
estimates, cross-references code occurrences via `git grep` (with Python file
walk fallback), and prints a structured JSON report.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
TEXT_EXTENSIONS = {
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".py", ".go", ".rb", ".java", ".cs", ".php", ".rs",
}

LEGACY_KEYWORDS = ("legacy", "deprecated", "abandoned", "remove", "cleanup", "retired", "100%", "permanent")
PROTECT_KEYWORDS = ("do not remove", "gradual rollout", "progressive rollout", "active rollout", "keep active")
ACTIVE_KEYWORDS = ("rollout", "gradual", "experiment", "active", "keep")


def estimate_tokens(text: str) -> int:
    """Approximate LLM token count (~4 characters per token)."""
    if not text:
        return 0
    return math.ceil(len(text) / 4)


def compact_flags(raw_flags: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mirror: --jq '[.[] | {name: .feature, enabled: .enabled, value: .value}]'."""
    return [
        {
            "name": item.get("feature"),
            "enabled": bool(item.get("enabled", False)),
            "value": item.get("value"),
        }
        for item in raw_flags
    ]


def compact_features(raw_features: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mirror: --jq '[.[] | {id: .id, name: .name, description: .description, is_archived: .is_archived}]'."""
    return [
        {
            "id": item.get("id"),
            "name": item.get("name"),
            "description": item.get("description") or "",
            "is_archived": bool(item.get("is_archived", False)),
        }
        for item in raw_features
    ]


def demo_payloads() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return realistic raw Flagsmith CLI v2 JSON payloads for offline demos."""
    raw_flags = [
        {
            "id": 910421,
            "feature": "legacy_checkout_v1",
            "feature_id": 104201,
            "environment": 88412,
            "project": 56934,
            "enabled": True,
            "value": None,
            "feature_state_value": None,
            "multivariate_feature_state_values": [],
            "identity": None,
            "feature_segment": None,
            "created_at": "2025-03-14T09:12:44.382190Z",
            "updated_at": "2026-09-02T16:40:11.102944Z",
            "live_from": "2025-03-14T09:12:44.382190Z",
            "uuid": "5e7f1b4c-8f02-4a2a-b51b-94c8e1a21001",
            "version": 4,
            "change_request": None,
            "tags": ["checkout", "legacy", "cleanup-ready"],
        },
        {
            "id": 910422,
            "feature": "dark_mode_beta",
            "feature_id": 104202,
            "environment": 88412,
            "project": 56934,
            "enabled": False,
            "value": None,
            "feature_state_value": None,
            "multivariate_feature_state_values": [],
            "identity": None,
            "feature_segment": None,
            "created_at": "2025-07-19T14:05:10.901233Z",
            "updated_at": "2026-08-18T11:22:05.772110Z",
            "live_from": "2025-07-19T14:05:10.901233Z",
            "uuid": "8c2a4d91-12f3-4e11-90ab-32c1f8b92002",
            "version": 2,
            "change_request": None,
            "tags": ["ui", "beta", "abandoned"],
        },
        {
            "id": 910423,
            "feature": "ai_search_rollout",
            "feature_id": 104203,
            "environment": 88412,
            "project": 56934,
            "enabled": True,
            "value": "2.0",
            "feature_state_value": {"type": "unicode", "string_value": "2.0", "integer_value": None, "boolean_value": None},
            "multivariate_feature_state_values": [],
            "identity": None,
            "feature_segment": None,
            "created_at": "2026-10-01T08:30:00.000000Z",
            "updated_at": "2026-11-20T19:14:33.419802Z",
            "live_from": "2026-10-01T08:30:00.000000Z",
            "uuid": "c41d9a03-7741-4c9b-a210-18f4d9c03003",
            "version": 7,
            "change_request": None,
            "tags": ["search", "ai", "active-rollout"],
        },
    ]

    raw_features = [
        {
            "id": 104201,
            "name": "legacy_checkout_v1",
            "type": "STANDARD",
            "default_enabled": True,
            "initial_value": None,
            "created_date": "2025-03-14T09:12:44.382190Z",
            "description": "Legacy v1 checkout flow at 100% rollout. Safe to remove conditional and keep enabled branch.",
            "tags": [101, 102],
            "multivariate_options": [],
            "num_segment_overrides": 0,
            "num_identity_overrides": 0,
            "is_archived": False,
            "project": 56934,
            "owners": [{"id": 44, "email": "platform@example.com", "first_name": "Alex", "last_name": "Rivera"}],
            "group_owners": [],
            "is_server_key_only": False,
            "metadata": [],
        },
        {
            "id": 104202,
            "name": "dark_mode_beta",
            "type": "STANDARD",
            "default_enabled": False,
            "initial_value": None,
            "created_date": "2025-07-19T14:05:10.901233Z",
            "description": "Abandoned dark mode beta experiment (disabled globally). Remove dead branch.",
            "tags": [103],
            "multivariate_options": [],
            "num_segment_overrides": 0,
            "num_identity_overrides": 0,
            "is_archived": False,
            "project": 56934,
            "owners": [{"id": 44, "email": "platform@example.com", "first_name": "Alex", "last_name": "Rivera"}],
            "group_owners": [],
            "is_server_key_only": False,
            "metadata": [],
        },
        {
            "id": 104203,
            "name": "ai_search_rollout",
            "type": "CONFIG",
            "default_enabled": False,
            "initial_value": "1.5",
            "created_date": "2026-10-01T08:30:00.000000Z",
            "description": "Active gradual rollout for semantic AI search ranking boost. Do not remove.",
            "tags": [104],
            "multivariate_options": [],
            "num_segment_overrides": 2,
            "num_identity_overrides": 5,
            "is_archived": False,
            "project": 56934,
            "owners": [{"id": 45, "email": "search@example.com", "first_name": "Sam", "last_name": "Chen"}],
            "group_owners": [],
            "is_server_key_only": False,
            "metadata": [],
        },
    ]
    return raw_flags, raw_features


def find_flagsmith_root(start_dir: Path) -> Path:
    """Locate the nearest ancestor directory containing `flagsmith.json`."""
    for candidate in (start_dir.resolve(), *start_dir.resolve().parents, Path.cwd().resolve()):
        if (candidate / "flagsmith.json").is_file():
            return candidate
    return Path.cwd().resolve()


def run_flagsmith_json(subcommand: list[str], cwd: Path) -> tuple[str, list[dict[str, Any]]]:
    """Execute `flagsmith <subcommand> --json` and return (raw_stdout, parsed_list)."""
    binary = shutil.which("flagsmith")
    if not binary:
        raise RuntimeError(
            "`flagsmith` CLI binary not found on PATH. Install @flagsmith/flagsmith-cli "
            "or pass --demo to run with sample Flagsmith v2 payloads."
        )
    cmd = [binary, *subcommand, "--json"]
    run_cwd = find_flagsmith_root(cwd)
    proc = subprocess.run(cmd, cwd=str(run_cwd), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"Command failed ({' '.join(cmd)}): {detail}")
    raw_text = proc.stdout.strip()
    data = json.loads(raw_text)
    if not isinstance(data, list):
        raise RuntimeError(f"Expected JSON array from {' '.join(cmd)}, got {type(data).__name__}")
    return raw_text, data


def find_references(flag_name: str, target_dir: Path) -> list[dict[str, Any]]:
    """Find occurrences of `flag_name` in `target_dir` using git grep with Python fallback."""
    refs: list[dict[str, Any]] = []
    pattern = rf"\b{re.escape(flag_name)}\b"

    if shutil.which("git"):
        proc = subprocess.run(
            ["git", "grep", "-n", "-I", "-E", pattern, "--", str(target_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode in (0, 1):
            for line in proc.stdout.splitlines():
                parts = line.split(":", 2)
                if len(parts) == 3:
                    refs.append({
                        "file": parts[0].replace("\\", "/"),
                        "line": int(parts[1]),
                        "text": parts[2].strip(),
                    })
            return refs

    regex = re.compile(pattern)
    for root, dirs, files in os.walk(target_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fname in sorted(files):
            fpath = Path(root) / fname
            if fpath.suffix.lower() not in TEXT_EXTENSIONS:
                continue
            try:
                content = fpath.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for idx, line in enumerate(content.splitlines(), start=1):
                if regex.search(line):
                    refs.append({
                        "file": str(fpath).replace("\\", "/"),
                        "line": idx,
                        "text": line.strip(),
                    })
    return refs


def classify_flag(
    name: str,
    enabled: bool,
    value: Any,
    description: str,
    is_archived: bool,
    refs: list[dict[str, Any]],
) -> tuple[str, str]:
    """Classify a flag into candidate action and human-readable reason."""
    if is_archived:
        return "already_archived", "Flag is already archived in Flagsmith."

    haystack = f"{name} {description}".lower()
    if any(kw in haystack for kw in PROTECT_KEYWORDS):
        return "keep_active", "Marked as active rollout/experiment; leave untouched."

    if len(refs) == 0:
        return "archive_only", "Zero references found in target directory (orphaned flag)."

    if any(kw in haystack for kw in LEGACY_KEYWORDS) or ("beta" in name.lower() and not enabled):
        if enabled:
            return "remove_keep_enabled", "Legacy/100% rolled-out flag is enabled; keep enabled branch and drop fallback."
        return "remove_dead_branch", "Deprecated/abandoned flag is disabled; remove dead conditional branch."

    if any(kw in haystack for kw in ACTIVE_KEYWORDS):
        return "keep_active", "Active rollout/experiment; leave untouched."

    if value is not None:
        return "keep_active", "Carries dynamic config value without deprecation markers."

    if enabled:
        return "review_enabled", "Enabled flag without explicit rollout marker; review before removing."
    return "review_disabled", "Disabled flag without explicit rollout marker; review before removing."


def run_audit(target_dir: Path, demo: bool = False, pretty: bool = True) -> dict[str, Any]:
    """Execute the full audit and return the structured report dictionary."""
    if demo:
        raw_flags, raw_features = demo_payloads()
        raw_flags_str = json.dumps(raw_flags, indent=2)
        raw_features_str = json.dumps(raw_features, indent=2)
    else:
        raw_flags_str, raw_flags = run_flagsmith_json(["flag", "list"], target_dir)
        raw_features_str, raw_features = run_flagsmith_json(["feature", "list"], target_dir)

    filtered_flags = compact_flags(raw_flags)
    filtered_features = compact_features(raw_features)

    filtered_flags_str = json.dumps(filtered_flags, separators=(",", ":"))
    filtered_features_str = json.dumps(filtered_features, separators=(",", ":"))

    raw_combined_chars = len(raw_flags_str) + len(raw_features_str)
    filtered_combined_chars = len(filtered_flags_str) + len(filtered_features_str)
    raw_tokens = estimate_tokens(raw_flags_str) + estimate_tokens(raw_features_str)
    filtered_tokens = estimate_tokens(filtered_flags_str) + estimate_tokens(filtered_features_str)
    tokens_saved = max(0, raw_tokens - filtered_tokens)
    reduction_pct = round((tokens_saved / raw_tokens) * 100, 1) if raw_tokens else 0.0

    feature_by_name = {f["name"]: f for f in filtered_features if f.get("name")}
    results: list[dict[str, Any]] = []

    for flag in filtered_flags:
        name = flag["name"]
        feat = feature_by_name.get(name, {})
        description = feat.get("description", "")
        is_archived = bool(feat.get("is_archived", False))
        refs = find_references(name, target_dir)
        classification, reason = classify_flag(
            name=name,
            enabled=flag["enabled"],
            value=flag["value"],
            description=description,
            is_archived=is_archived,
            refs=refs,
        )
        results.append({
            "id": feat.get("id"),
            "name": name,
            "enabled": flag["enabled"],
            "value": flag["value"],
            "is_archived": is_archived,
            "description": description,
            "classification": classification,
            "reason": reason,
            "code_refs_count": len(refs),
            "code_refs": refs,
        })

    report = {
        "mode": "demo" if demo else "flagsmith-cli",
        "target_dir": str(target_dir).replace("\\", "/"),
        "token_efficiency": {
            "raw_flag_list_tokens": estimate_tokens(raw_flags_str),
            "filtered_flag_list_tokens": estimate_tokens(filtered_flags_str),
            "raw_feature_list_tokens": estimate_tokens(raw_features_str),
            "filtered_feature_list_tokens": estimate_tokens(filtered_features_str),
            "raw_total_chars": raw_combined_chars,
            "filtered_total_chars": filtered_combined_chars,
            "raw_total_tokens_est": raw_tokens,
            "filtered_total_tokens_est": filtered_tokens,
            "tokens_saved_est": tokens_saved,
            "token_reduction_pct": reduction_pct,
        },
        "summary": {
            "total_flags": len(results),
            "reap_candidates": sum(
                1 for r in results if r["classification"] in {"remove_keep_enabled", "remove_dead_branch", "archive_only"}
            ),
            "active_untouched": sum(1 for r in results if r["classification"] == "keep_active"),
        },
        "flags": results,
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit Flagsmith flags and compute --jq token savings.")
    parser.add_argument("--target", default="./sample-app", help="Target directory to scan for flag references.")
    parser.add_argument("--demo", action="store_true", help="Use realistic offline Flagsmith CLI v2 sample payloads.")
    parser.add_argument("--compact", action="store_true", help="Print minified JSON output.")
    args = parser.parse_args(argv)

    target_dir = Path(args.target)
    if not target_dir.exists():
        print(json.dumps({"error": f"Target directory does not exist: {target_dir}"}), file=sys.stderr)
        return 1

    try:
        report = run_audit(target_dir=target_dir, demo=args.demo)
    except RuntimeError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1

    if args.compact:
        print(json.dumps(report, separators=(",", ":")))
    else:
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
