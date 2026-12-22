# Supported Agent Skills

This repository ships agent-agnostic workspace skills in [`.agents/skills/`](../.agents/skills/) following the standard `SKILL.md` layout. They work with any skill-aware AI coding agent connected to the `ufs-chem-pr-review` MCP server.

## Discovering Skills in Your Agent

| Agent / Client | How Skills Are Discovered |
| :--- | :--- |
| **Antigravity / Codex / Gemini CLI** | Automatically discovers `.agents/skills/*/SKILL.md` when this repository is open as a workspace. |
| **Claude Code** | Symlink or copy `.agents/skills/` into `.claude/skills/` (or `~/.claude/skills/`), or reference a `SKILL.md` file directly in your prompt. |
| **Cursor / GitHub Copilot** | Point your rules/skills config at `.agents/skills/` (or reference `.agents/skills/<name>/SKILL.md` directly in chat). |
| **Any MCP Client** | Even without automatic skill discovery, you can attach or reference any `.agents/skills/<name>/SKILL.md` file in your prompt as a runbook. |

---

## Code Review & PR Lifecycle

### `review-pr`
**Path**: [`.agents/skills/review-pr/SKILL.md`](../.agents/skills/review-pr/SKILL.md)

Conducts an autonomous, multi-lens code review of a GitHub Pull Request (or a full multi-repository submodule stack via `--recursive`) and writes a prioritized review report alongside pending-only GitHub REST API payloads (`review_payload.json` + `review_payload_body.md`).

- Runs cleanly in **DB-less mode** by default; when `UFS_PR_REVIEW_DB_PATH` is configured, verifies freshness (>24h staleness guard with target-repo-only incremental sync).
- Pulls live inline comments, issue discussions, and unsubmitted pending drafts, critically evaluating prior comment validity (`[VALID]`, `[INVALID / FALSE POSITIVE]`, `[OUTDATED]`, `[PARTIALLY VALID]`) with EE2 Portability Routing (`[portable]` vs `[WCOSS]`).
- Synthesizes Ponytail over-engineering metrics, NOAA OMD (`NOAA-EMC/omd-skills`) coding standards, and atmospheric chemistry physics rules.
- Generates 1-click GitHub ````suggestion ```` blocks, unified diff patches, and recursive updated-submodule CI status tables.
- Supports **`--recursive`** (and `--max-depth` / `--manifest`) for two-pass, full-stack submodule PR reviews organized into flat depth-prefixed subfolders for batch staging/submission with `ufs-chem-pr-review-post`.
- Supports **`--loop`** (opt-in, **off by default**; with `--max-loops` default `3` / max `5`, and `--loop-min-severity` default `P2`) for iterative fresh-eyes multi-pass subagent reviews until convergence, writing `loop_ledger.json` alongside a single final set of review artifacts (`review.md`, `review_payload.json`, `review_payload_body.md`).
- Supports optional local scratch-space checkouts via `gh pr checkout` (including dependent applications) for whole-codebase call-site and coupling analysis.

**Example prompts**:
- *"Review https://github.com/ufs-community/CATChem/pull/123 into reviews/pr-123.md"*
- *"Review https://github.com/ufs-community/CATChem/pull/123 --loop into reviews/pr-123/"*
- *"Review https://github.com/ufs-community/ufs-weather-model/pull/3472 --recursive into reviews/ufs-weather-model-3472/"*

---

### `respond-to-reviewer`
**Path**: [`.agents/skills/respond-to-reviewer/SKILL.md`](../.agents/skills/respond-to-reviewer/SKILL.md)

Drafts succinct, technically grounded GitHub PR review replies to a specific reviewer (`<github-handle>`), anchoring each reply to the current commit and ending with the `ufs-chem-pr-review-mcp` commit-linked attribution note.

**Example prompt**:
- *"respond-to-reviewer @octocat on https://github.com/ufs-community/CATChem/pull/123"*

---

### `verify-pr-responses`
**Path**: [`.agents/skills/verify-pr-responses/SKILL.md`](../.agents/skills/verify-pr-responses/SKILL.md)

Audits all resolved and unresolved GitHub PR review threads (with an optional reviewer filter) against the PR's current `head` commit and inspects incremental follow-up commits for regressions.

- Classifies every thread into `RESOLVE`, `FOLLOW-UP`, `REOPEN` (for prematurely resolved threads), `WAITING-ON-RESPONSE`, or `VERIFIED-RESOLVED`.
- Drafts concise, commit-linked follow-up replies and writes `verify-pr-responses-payload.json` in read-only draft mode by default; posting replies, resolving (`resolveReviewThread`), and reopening (`unresolveReviewThread`) run strictly on explicit user request.

**Example prompt**:
- *"Verify review responses on https://github.com/ufs-community/CATChem/pull/123"*

---

## Review Database & Guidelines Maintenance

### `create-review-db`
**Path**: [`.agents/skills/create-review-db/SKILL.md`](../.agents/skills/create-review-db/SKILL.md)

Explicitly bootstraps and populates a brand-new external SQLite historical PR review database from scratch via `ufs-chem-pr-review-sync --create-db`, verifies schema/FTS5 health, and outputs `UFS_PR_REVIEW_DB_PATH` wiring instructions. Never auto-triggered during reviews or routine syncs.

**Example prompt**:
- *"Create a new review database from scratch at ~/ufs-chem-data/ufs_chem_reviews.sqlite3"*

---

### `refresh-review-db`
**Path**: [`.agents/skills/refresh-review-db/SKILL.md`](../.agents/skills/refresh-review-db/SKILL.md)

Incrementally syncs and updates an existing external SQLite review database (`$UFS_PR_REVIEW_DB_PATH`) across configured repositories. Detects `gh` CLI authentication, triggers incremental updates, and verifies DB health while refusing to create a new database by default.

**Example prompt**:
- *"Refresh the review database"* or *"Sync reviews for ufs-community/CATChem"*

---

### `refresh-reviewer-skills`
**Path**: [`.agents/skills/refresh-reviewer-skills/SKILL.md`](../.agents/skills/refresh-reviewer-skills/SKILL.md)

Audits, fetches, and synchronizes workspace skills, auto-activation rules, and MCP guideline resources against authoritative upstream sources:
- `NOAA-EMC/omd-skills`
- `github/awesome-copilot` (generic code review and PR review extension guidelines)
- NCO EE2 standards and RDHPCS scheduler conventions
- Optional historical Copilot and peer review patterns in `$UFS_PR_REVIEW_DB_PATH`

**Example prompt**:
- *"Refresh reviewer skills"* or *"Sync review guidelines against omd-skills"*
