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
| **`review-pr`** | Autonomous multi-lens GitHub PR review (single PR, `--recursive` submodule stack, or opt-in `--loop` iterative convergence mode), generating `review_payload.json` + `review_payload_body.md`. |
| **`respond-to-reviewer`** | Draft succinct, commit-linked replies to a specific reviewer's PR comments. |
| **`verify-pr-responses`** | Audit resolved/unresolved PR review threads against the latest `head` commit (`RESOLVE`, `FOLLOW-UP`, `REOPEN`, `VERIFIED-RESOLVED`). |
| **`create-review-db`** | Explicitly bootstrap a new external SQLite historical review database from scratch (`--create-db`). |
| **`refresh-review-db`** | Incrementally sync an existing external review database (`$UFS_PR_REVIEW_DB_PATH`). |
| **`refresh-reviewer-skills`** | Sync review skills, rules, and MCP guidelines against upstream NOAA OMD, EE2, and Copilot standards. |

---

## Guides & Documentation

- [**My First MCP-Enabled PR Review (`docs/my-first-mcp-enabled-pr-review.md`)**](docs/my-first-mcp-enabled-pr-review.md) — Step-by-step walkthrough for running your first review, curating findings before posting, staging a pending review with `gh api`, and avoiding common GitHub gotchas.
- [**Advanced MCP Review Workflows (`docs/advanced-mcp-review.md`)**](docs/advanced-mcp-review.md) — Recursive submodule stack reviews (`--recursive`), iterative fresh-eyes convergence reviews (`--loop`), automated batch staging & submission (`ufs-chem-pr-review-post`), and local cross-component checkouts.
- [**Historical Review Database Guide (`docs/review-database.md`)**](docs/review-database.md) — Creating and incrementally updating the external SQLite database (`UFS_PR_REVIEW_DB_PATH` / `ufs-chem-pr-review-sync`), opt-in repository groups (`--group ufs-weather-model`), rate-limit controls, and live-reloaded retrieval weights.
- [**Supported Agent Skills (`docs/skills.md`)**](docs/skills.md) — Full reference for all workspace skills in `.agents/skills/`.
- [**MCP Server Capabilities (`docs/mcp-server-capabilities.md`)**](docs/mcp-server-capabilities.md) — Full reference for MCP tools, resources, prompts, CLI entrypoints, and `UFS_PR_REVIEW_*` environment variables.
- [**Developer's Guide (`docs/developer-guide.md`)**](docs/developer-guide.md) — Repository layout, architecture invariants, TDD workflow, and mandatory pre-commit / 100% coverage CI gates.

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

By default, `ufs-chem-pr-review-mcp` runs in **DB-less mode** with zero database setup required — all deterministic Ponytail audits, UFS-Chem / OMD-Skills domain rules, GitHub PR fetching, guideline resources, and `review_payload.json` generation work out of the box. To optionally attach, create, or update an external historical SQLite database (`UFS_PR_REVIEW_DB_PATH`), see [**`docs/review-database.md`**](docs/review-database.md).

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

### 5. Offline Database Reclassification (`--reclassify`)

To re-run category classification across an existing SQLite review database without making any GitHub API calls (for example after upgrading classifier rules):

```bash
# Preview before/after transitions without modifying the database
uv run ufs-chem-pr-review-sync --reclassify --dry-run --db /path/to/ufs_chem_reviews.sqlite3

# Apply to a local (non-cloud-synced) copy
uv run ufs-chem-pr-review-sync --reclassify --db /tmp/ufs_chem_reviews.sqlite3
```

`--reclassify` refuses to mutate a live cloud-synced SQLite file (Dropbox, Google Drive, OneDrive) in place unless `--allow-cloud-write` is explicitly passed.

---

## Acknowledgements

The code quality definitions, reviewer personas, and high-performance computing guidelines embedded in [`src/ufs_chem_pr_review_mcp/resources/guidelines/`](src/ufs_chem_pr_review_mcp/resources/guidelines/) and [`.agents/rules/`](.agents/rules/) are sourced from the NOAA NWS Office of Modeling and Development (OMD) and NCO HPC Environment Equivalence (EE2) instructions developed by Barry Baker ([@bbakernoaa](https://github.com/bbakernoaa)) in [`NOAA-EMC/omd-skills`](https://github.com/NOAA-EMC/omd-skills) and [`bbakernoaa/template-test`](https://github.com/bbakernoaa/template-test), as well as code review practices from [`github/awesome-copilot`](https://github.com/github/awesome-copilot).
