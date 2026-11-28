# Flagsmith Reaper

**Dual-track Flagsmith Toggle Wars hackathon project** that automatically detects stale, orphaned, and 100% rolled-out or disabled feature flags, proposes minimal codebase cleanup diffs, and archives retired flags in Flagsmith **only after explicit human approval**.

- **Track 02 — AI Agents & Feature Flags** (`agent/reaper_agent.py`): Interactive CLI agent that queries Flagsmith CLI v2, scans the target codebase, generates clean branch-removal patches (via OpenAI/Anthropic or deterministic `--offline-llm` fallback), pauses at a mandatory confirmation gate, runs tests, opens a git branch/PR, and archives reaped flags.
- **Track 04 — Flagsmith Agent Skills** (`skills/flag-debt-reaper/`): An [`agentskills.io`](https://agentskills.io)-compliant Agent Skill + zero-dependency Python audit helper engineered for strict Flagsmith CLI v2 token efficiency (`--json --jq`).

---

## Architecture Overview

```text
flagsmith-reaper/
├── flagsmith.json                         # Flagsmith CLI v2 project/environment config
├── agent/
│   └── reaper_agent.py                    # Track 02 interactive human-in-the-loop CLI agent
├── skills/
│   └── flag-debt-reaper/
│       ├── SKILL.md                       # Track 04 agentskills.io skill definition
│       └── scripts/
│           └── audit_flags.py             # Zero-dependency flag auditor + token-savings report
└── sample-app/                            # Realistic Node.js demo app + unit tests
    ├── package.json
    ├── checkout.js                        # Uses legacy_checkout_v1 (enabled -> keep enabled path)
    ├── theme.js                           # Uses dark_mode_beta (disabled -> remove dead branch)
    ├── search.js                          # Uses ai_search_rollout (active rollout -> untouched)
    └── test.js                            # Passes both before and after flag removal
```

### How Track 02 Works (`agent/reaper_agent.py`)

1. **Query Flagsmith via CLI v2 (`--json --jq`)**:
   - `flagsmith flag list --json --jq "[.[] | {name: .feature, enabled: .enabled, value: .value}]"`
   - `flagsmith feature list --json --jq "[.[] | {id: .id, name: .name, description: .description, is_archived: .is_archived}]"`
2. **Scan Target Codebase**: Finds `flagsmith.hasFeature(...)`, `flagsmith.isFeatureEnabled(...)`, and `flagsmith.getValue(...)` occurrences across `./sample-app`.
3. **Classify & Generate Patches**:
   - `legacy_checkout_v1` (`enabled: true`) → removes conditional and keeps the enabled path in `sample-app/checkout.js`.
   - `dark_mode_beta` (`enabled: false`) → removes the dead beta branch and keeps the fallback in `sample-app/theme.js`.
   - `ai_search_rollout` (`enabled: true`, `value: "2.0"`) → left completely untouched in `sample-app/search.js`.
   - Uses `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` if set, or `--offline-llm` for zero-dependency deterministic AST/brace-aware rewriting.
4. **Mandatory Human-Approval Gate**: Displays a colored summary table + unified diff and prompts:
   `Approve code cleanup, git branch/PR creation, and Flagsmith flag archival? [y/N]`
5. **Safe Apply, Verify, PR & Archive**: Writes changes, verifies `node sample-app/test.js` (auto-rolling back on failure), commits on a new `chore/reap-flags-*` branch, runs `gh pr create` if an `origin` remote is configured, and archives reaped flags via `flagsmith feature update <name> --archive`.

### How Track 04 Works (`skills/flag-debt-reaper/`)

`SKILL.md` instructs any `agentskills.io`-compatible coding agent to:
1. Never pull unfiltered Flagsmith JSON into context; always pair `--json` with `--jq`.
2. Cross-reference code occurrences with `git grep` / `rg` (or run `skills/flag-debt-reaper/scripts/audit_flags.py`).
3. Present a compact cleanup plan + unified diff and **stop at a mandatory human-approval gate** before editing code, opening PRs, or running `flagsmith feature update <name> --archive`.

---

## Token-Count Comparison (`--json` vs `--json --jq`)

Raw `flagsmith flag list --json` and `flagsmith feature list --json` payloads include verbose API fields (`created_at`, `updated_at`, `uuid`, `project`, `environment`, `feature_state_value`, `multivariate_feature_state_values`, `owners`, `tags`, etc.). Filtering with `--jq` strips payloads down to only the fields an agent needs.

Measured directly on the 3-flag demo payload via `python skills/flag-debt-reaper/scripts/audit_flags.py --demo --target ./sample-app` (token estimate ≈ `ceil(chars / 4)`):

| CLI Command | Raw `--json` Tokens | Filtered `--json --jq` Tokens | Tokens Saved | Reduction |
| :--- | ---: | ---: | ---: | ---: |
| `flagsmith flag list` | 495 | 43 | 452 | 91.3% |
| `flagsmith feature list` | 531 | 119 | 412 | 77.6% |
| **Combined Total** | **1,026** (4,099 chars) | **162** (648 chars) | **864** | **84.2%** |

> On real production Flagsmith projects with 50–200+ flags, `--json --jq` routinely saves tens of thousands of tokens per audit turn.

---

## Setup & Usage

### Prerequisites
- Python 3.10+ (zero external Python packages required)
- Node.js 18+ (for running `sample-app/test.js`)
- Git (and optional GitHub CLI `gh` for PR creation)
- [Flagsmith CLI v2](https://github.com/Flagsmith/flagsmith-cli) authenticated to your project (or use `--demo` for offline testing)

### 1. Run Sample App Baseline Tests

```bash
node sample-app/test.js
```

### 2. Run Track 04 Audit Script (with Token Savings Report)

```bash
# Offline demo mode (works without Flagsmith credentials)
python skills/flag-debt-reaper/scripts/audit_flags.py --demo --target ./sample-app

# Live Flagsmith CLI mode (requires authenticated `flagsmith` CLI)
python skills/flag-debt-reaper/scripts/audit_flags.py --target ./sample-app
```

### 3. Run Track 02 Interactive Reaper Agent

```bash
# Offline demo + deterministic AST/regex patcher (zero API keys needed)
python agent/reaper_agent.py --target ./sample-app --offline-llm --demo

# Live Flagsmith CLI + LLM mode (set OPENAI_API_KEY or ANTHROPIC_API_KEY in env)
python agent/reaper_agent.py --target ./sample-app
```

When prompted, review the unified diff and enter `y` to apply the cleanup, run `node sample-app/test.js`, commit to a new branch, and archive the reaped flags (`flagsmith feature update <name> --archive`), or press Enter / `n` to abort safely.

