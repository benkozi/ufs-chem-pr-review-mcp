# ufs-chem-pr-review-mcp

[![CI](https://github.com/benkozi/ufs-chem-pr-review-mcp/actions/workflows/ci.yaml/badge.svg)](https://github.com/benkozi/ufs-chem-pr-review-mcp/actions/workflows/ci.yaml)
[![Coverage: 100%](https://img.shields.io/badge/Coverage-100%25-brightgreen.svg)](https://github.com/benkozi/ufs-chem-pr-review-mcp)
[![Python: 3.13](https://img.shields.io/badge/python-3.13-blue.svg)](https://www.python.org/downloads/)
[![Code Style: Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)

Local [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server providing historical review retrieval, Ponytail over-engineering audits, UFS-Chem / NOAA OMD domain rules, recursive submodule stack discovery, and machine-applicable patch generation for repositories within the Unified Forecast System (UFS).

---

## Supported Skills

This repository ships agent-agnostic workspace skills in [`.agents/skills/`](.agents/skills/) compatible with skill-aware AI coding agents (Claude Code, Codex, Cursor, GitHub Copilot, Gemini CLI, Antigravity, etc.). See [**`docs/skills.md`**](docs/skills.md) for full details and example prompts.

| Skill | Purpose |
| :--- | :--- |
| **`review-pr`** | Autonomous multi-lens GitHub PR review (single PR or `--recursive` submodule stack), generating `review_payload.json` + `review_payload_body.md`. |
| **`respond-to-reviewer`** | Draft succinct, commit-linked replies to a specific reviewer's PR comments. |
| **`verify-pr-responses`** | Audit resolved/unresolved PR review threads against the latest `head` commit (`RESOLVE`, `FOLLOW-UP`, `REOPEN`, `VERIFIED-RESOLVED`). |
| **`create-review-db`** | Explicitly bootstrap a new external SQLite historical review database from scratch (`--create-db`). |
| **`refresh-review-db`** | Incrementally sync an existing external review database (`$UFS_PR_REVIEW_DB_PATH`). |
| **`refresh-reviewer-skills`** | Sync review skills, rules, and MCP guidelines against upstream NOAA OMD, EE2, and Copilot standards. |

---

## Guides & Documentation

- [**My First MCP-Enabled PR Review (`docs/my-first-mcp-enabled-pr-review.md`)**](docs/my-first-mcp-enabled-pr-review.md) — Step-by-step walkthrough for running your first review, curating findings before posting, staging a pending review with `gh api`, and avoiding common GitHub gotchas.
- [**Advanced MCP Review Workflows (`docs/advanced-mcp-review.md`)**](docs/advanced-mcp-review.md) — Recursive submodule stack reviews (`--recursive`), automated batch staging & submission (`ufs-chem-pr-review-post`), external historical review database setup (`UFS_PR_REVIEW_DB_PATH` / `ufs-chem-pr-review-sync`), and local cross-component checkouts.
- [**Supported Agent Skills (`docs/skills.md`)**](docs/skills.md) — Full reference for all workspace skills in `.agents/skills/`.

---

## Getting Started

### 1. Prerequisites & Authentication

- **Runtime**: Python 3.13 and [uv](https://docs.astral.sh/uv/) (or [Docker](https://www.docker.com/))
- **GitHub Access**:
  - **Recommended**: Local [GitHub CLI (`gh`)](https://cli.github.com/) authenticated via `gh auth login` (a read-only token is sufficient for reviews).
  - **Alternative**: A GitHub Personal Access Token (PAT) set via `UFS_PR_REVIEW_GITHUB_TOKEN` or `GITHUB_TOKEN`.

GitHub credentials are resolved in priority order: `--token` → `UFS_PR_REVIEW_GITHUB_TOKEN` → `GITHUB_TOKEN` → `gh auth token`.

### 2. Installation (DB-Less by Default)

```bash
git clone https://github.com/benkozi/ufs-chem-pr-review-mcp.git
cd ufs-chem-pr-review-mcp
uv sync --all-groups
```

By default, `ufs-chem-pr-review-mcp` runs in **DB-less mode** with zero database setup required — all deterministic Ponytail audits, UFS-Chem / OMD-Skills domain rules, GitHub PR fetching, guideline resources, and `review_payload.json` generation work out of the box. To optionally attach or build an external historical SQLite database (`UFS_PR_REVIEW_DB_PATH`), see [**`docs/advanced-mcp-review.md`**](docs/advanced-mcp-review.md#3-external-historical-review-database-ufs_pr_review_db_path).

### 3. Configuring Your MCP Client

#### Option A: Native Execution with `uv` (Recommended)

Add the following entry to your MCP client's configuration file (e.g., `mcp_config.json`, `.mcp.json`, Claude Desktop / Claude Code, Cursor, Codex, or Gemini CLI settings):

```json
{
  "mcpServers": {
    "ufs-chem-pr-review": {
      "command": "uv",
      "args": [
        "--directory",
        "/absolute/path/to/ufs-chem-pr-review-mcp",
        "run",
        "ufs-chem-pr-review-mcp"
      ],
      "env": {
        "UFS_PR_REVIEW_LOG_LEVEL": "INFO"
      }
    }
  }
}
```

#### Option B: Containerized Execution with Docker

```bash
docker build -t ufs-chem-pr-review-mcp:latest .
```

```json
{
  "mcpServers": {
    "ufs-chem-pr-review": {
      "command": "docker",
      "args": [
        "run",
        "-i",
        "--rm",
        "-e",
        "GITHUB_TOKEN",
        "ufs-chem-pr-review-mcp:latest"
      ]
    }
  }
}
```

> [!TIP]
> Always pass `-i` and **never** pass `-t` (TTY) to `docker run` — a pseudo-TTY corrupts JSON-RPC framing.

### 4. Quick Verification

Restart your MCP client, confirm `ufs-chem-pr-review` is connected, and try:
- *"List available coding guidelines from ufs-chem-pr-review."*

Then follow [**`docs/my-first-mcp-enabled-pr-review.md`**](docs/my-first-mcp-enabled-pr-review.md) to run and stage your first PR review.

---

## MCP Server Capabilities

### Tools
- `evaluate_pr`: Fetches a live GitHub PR diff, inline review comments, conversation threads, and pending drafts; runs Ponytail and domain rules plus optional historical precedent matching.
- `evaluate_diff`: Analyzes raw unified diff text locally without GitHub API calls.
- `resolve_pr_stack`: Recursively discovers updated git submodule pointers and associated subcomponent PRs into a `stack_manifest.json` for `--recursive` stack reviews.
- `record_review_comments`: Parses prioritized review findings (`P0`–`P3`) from markdown reports, writes pending-only `review_payload.json` + `review_payload_body.md`, and persists findings when `UFS_PR_REVIEW_DB_PATH` is writable.
- `search_review_history`: Full-text search (SQLite FTS5) across historical review precedents (requires `UFS_PR_REVIEW_DB_PATH`).
- `get_repo_review_stats`: Review metrics and top category patterns for a repository (requires `UFS_PR_REVIEW_DB_PATH`).
- `format_review_output`: Formats findings into `markdown`, `patch`, or pending-only `github_json`.
- `generate_patch`: Combines multiple `CodePatch` hunks into a single unified diff patch.

### Resources & Prompts
- `ufs-chem://repositories`: JSON catalog of configured repositories.
- `ufs-chem://guidelines` & `ufs-chem://guidelines/{category}`: 14 coding and review guideline categories (`general`, `fortran`, `cpp`, `bash`, `python`, `makefile`, `code-review-generic`, `chemistry_physics`, `ee2`, `ee2-review-gate`, `github-actions`, `rdhpcs-hpc`, `hpc_libraries`, `ponytail`).
- `review_pr` prompt: Structured atmospheric chemistry PR review workflow template.

---

## Development & Quality Assurance

```bash
uv run pre-commit run --all-files
uv run ruff format --check && uv run ruff check && uv run mypy && uv run yamllint .
uv run pytest --cov=ufs_chem_pr_review_mcp --cov-report=term-missing --cov-fail-under=100
```

---

## Acknowledgements

The code quality definitions, reviewer personas, and high-performance computing guidelines embedded in [`src/ufs_chem_pr_review_mcp/resources/guidelines/`](src/ufs_chem_pr_review_mcp/resources/guidelines/) and [`.agents/rules/`](.agents/rules/) are sourced from the NOAA NWS Office of Modeling and Development (OMD) and NCO HPC Environment Equivalence (EE2) instructions developed by Barry Baker ([@bbakernoaa](https://github.com/bbakernoaa)) in [`NOAA-EMC/omd-skills`](https://github.com/NOAA-EMC/omd-skills) and [`bbakernoaa/template-test`](https://github.com/bbakernoaa/template-test), as well as code review practices from [`github/awesome-copilot`](https://github.com/github/awesome-copilot).
