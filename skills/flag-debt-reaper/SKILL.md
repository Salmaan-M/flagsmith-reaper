---
name: flag-debt-reaper
description: Audit stale, orphaned, and 100% rolled-out or disabled Flagsmith feature flags using token-efficient Flagsmith CLI v2 queries (`--json --jq`), locate exact codebase references, draft minimal removal diffs, and archive flags only after explicit human approval.
---

# Flag Debt Reaper

Safely identify, plan, and clean up stale Flagsmith feature flags across a codebase without wasting LLM context tokens or mutating production flags unapproved.

## Core Rule: Strict Token Efficiency

**Never** call `flagsmith flag list --json` or `flagsmith feature list --json` into your agent context without `--jq`. Raw Flagsmith API payloads include verbose metadata (`created_date`, `project`, `environment`, `multivariate_feature_state_values`, `feature_state_value`, `identity`, `feature_segment`, `tags`, `owners`, etc.) that bloat context by 70–85%.

Always project to the minimal fields needed:

```bash
# 1. Environment flag states (returns only name, enabled, value)
flagsmith flag list --json --jq "[.[] | {name: .feature, enabled: .enabled, value: .value}]"

# 2. Project feature definitions (returns only id, name, description, is_archived)
flagsmith feature list --json --jq "[.[] | {id: .id, name: .name, description: .description, is_archived: .is_archived}]"
```

> **Schema reminder (Flagsmith CLI v2)**:
> - `flagsmith flag list --json` items expose `.feature` (feature name string), `.enabled` (boolean), and `.value` (string/number/boolean/null).
> - `flagsmith feature list --json` items expose `.id`, `.name`, `.description`, `.is_archived`, and `.created_date`.

---

## Step-by-Step Workflow

### Step 1: Audit Flags & Classify Candidates

Run the filtered Flagsmith CLI v2 commands (or run the bundled zero-dependency audit helper):

```bash
python skills/flag-debt-reaper/scripts/audit_flags.py --target ./sample-app
```

*(Add `--demo` when running offline without Flagsmith CLI credentials to inspect the sample payload and token-savings metrics.)*

Merge the two compact lists by flag name (`flag.name == feature.name`), ignore items where `is_archived == true`, and classify every active feature into one of three buckets:

1. **Candidate — Keep Enabled Branch (`remove_keep_enabled`)**:
   - `enabled == true` and description/naming indicates permanent rollout or legacy migration complete (e.g., `legacy_`, `deprecated`, `100% rolled out`, `permanent`, `cleanup`).
2. **Candidate — Remove Dead Branch (`remove_dead_branch`)**:
   - `enabled == false` and description/naming indicates an abandoned experiment, beta, or disabled legacy path (e.g., `_beta`, `abandoned`, `disabled`, `deprecated`, `kill`).
3. **Candidate — Orphaned (`archive_only`)**:
   - Zero references found anywhere in the codebase (`code_refs == 0`). Safe to archive in Flagsmith without code edits.
4. **Active / Keep Untouched (`keep_active`)**:
   - Active gradual rollouts, multivariate experiments, or operational kill-switches (e.g., `ai_search_rollout`, non-null dynamic config values without deprecation markers). **Do not touch these.**

---

### Step 2: Scan Codebase for Exact References

For each candidate flag (and to verify active vs orphaned status), search the repository using `git grep` or `rg` to obtain exact `file:line` matches:

```bash
git grep -n -E "legacy_checkout_v1|dark_mode_beta|ai_search_rollout" -- sample-app/
# or with ripgrep:
rg -n "(hasFeature|isFeatureEnabled|getValue)\(['\"]([a-zA-Z0-9_-]+)['\"]\)" sample-app/
```

Inspect only the surrounding function/conditional block for each match:
- Verify whether the check guards a simple `if / else` branch, an early return, or a config lookup.
- Check test files to confirm unit tests assert functional behavior rather than internal flag calls.

---

### Step 3: Present Compact Removal Plan & STOP for Human Approval

Before editing any file, creating a branch/PR, or modifying Flagsmith state, present a **compact summary table and unified diff** to the user:

```markdown
### Proposed Flag Cleanup Plan
| Flag | Flagsmith State | Code Refs | Action |
| :--- | :--- | :--- | :--- |
| `legacy_checkout_v1` | `enabled: true` | `sample-app/checkout.js:16` | Remove conditional; keep enabled branch |
| `dark_mode_beta` | `enabled: false` | `sample-app/theme.js:8` | Remove dead `if` branch; keep fallback |
| `ai_search_rollout` | `enabled: true`, `value: "2.0"` | `sample-app/search.js:33` | **KEEP** (active rollout) |
```

Include the exact unified diff of every proposed file change.

> **MANDATORY HUMAN-APPROVAL GATE**
>
> **STOP HERE** and ask the user for explicit confirmation before executing any of the following actions:
> 1. Writing code edits to remove flag conditionals
> 2. Running tests (`node sample-app/test.js`) and creating a git branch / pull request (`gh pr create`)
> 3. Archiving any feature in Flagsmith:
>    ```bash
>    flagsmith feature update <name> --archive
>    ```
>
> Never run `flagsmith feature update <name> --archive` or `gh pr create` without explicit user sign-off.

---

### Step 4: Execute Approved Cleanup & Archive

Only after the user explicitly approves:

1. Create a cleanup branch (e.g., `git checkout -b chore/reap-stale-flags`).
2. Apply the approved edits to remove the stale conditionals.
3. Run the project's test suite (e.g., `node sample-app/test.js`) and verify all tests pass.
4. Commit changes and open a pull request if a GitHub remote is configured:
   ```bash
   gh pr create --title "chore: reap stale feature flags" --body "..."
   ```
5. Archive each reaped feature in Flagsmith:
   ```bash
   flagsmith feature update legacy_checkout_v1 --archive
   flagsmith feature update dark_mode_beta --archive
   ```

