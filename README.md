# ufs-chem-pr-review-mcp

[![CI](https://github.com/benkozi/ufs-chem-pr-review-mcp/actions/workflows/ci.yaml/badge.svg)](https://github.com/benkozi/ufs-chem-pr-review-mcp/actions/workflows/ci.yaml)
[![Coverage: 100%](https://img.shields.io/badge/Coverage-100%25-brightgreen.svg)](https://github.com/benkozi/ufs-chem-pr-review-mcp)
[![Python: 3.13](https://img.shields.io/badge/python-3.13-blue.svg)](https://www.python.org/downloads/)
[![Code Style: Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)

Local [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server providing historical review retrieval, Ponytail over-engineering audits, UFS-Chem domain rules, and machine-applicable patch generation for atmospheric chemistry repositories within the Unified Forecast System (UFS).

---

## Key Features

- **Zero Runtime LLM in Server**: The server operates deterministically using SQLite FTS5 lexical/keyword search, AST/regex heuristic matching, and domain rule engines. Structured context is supplied directly to the user's client LLM for synthesis.
- **Machine-Applicable Patches**: Provides patches formatted for immediate application via `git apply` or 1-click GitHub review ````suggestion ```` blocks.
- **Atmospheric Chemistry & OMD-Skills Domain Rules**:
  - Double-precision constants (`1.0_rk`) enforcement in Fortran computations.
  - Prevention of exact floating-point equality comparisons (`==`, `/=`, `.eq.`, `.ne.`) in Fortran numerical routines.
  - Verification of molar mass ratio conversions ($M_{spec}/M_{air}$) for ppm/ppb to kg/kg mixing ratios.
  - Mandatory `stat=rc, errmsg=msg` checks on dynamic allocations (`allocate`).
  - Return code validations on ESMF / NUOPC interface calls (`ESMF_SUCCESS`).
  - Unsafe C buffer and shell execution prevention (`strcpy`, `sprintf`, `system`, `popen`).
  - GitHub Actions 3-pillar security checks (unquoted untrusted context injection and third-party action SHA pinning).
  - NCO EE2 mandatory `FATAL ERROR:` prefix enforcement on shell error exits.
- **Ponytail Over-Engineering Engine**:
  - Flags dead stubs, commented code, and unnecessary custom logic.
  - Respects NUOPC interface dummy variables and OpenMP SIMD loop directives.
- **STDIO Transport Integrity**:
  - Logging strictly directed to `sys.stderr` to prevent JSON-RPC transport frame corruption. Zero `print()` statements (enforced by Ruff `T201`).
- **100% Unit Test Coverage**: Strictly verified with `--cov-fail-under=100`.

---

## Tracked Repositories

Configured in [`config/repositories.yaml`](file:///Users/bkoziol/sandbox/git-benkozi/ufs-chem-pr-review-mcp/config/repositories.yaml):
- `ufs-community/CATChem`: Chemistry & Aerosol Translation Component for UFS
- `ufs-community/CECE`: Chemistry Emissions and Chemistry Evaluator
- `ufs-community/ufs-chem-container`: Containerized build and run environments for UFS-Chem
- `benkozi/ufs-chem-assay`: Benchmarking and validation harnesses
- `noaa-emc/HELM`: Atmospheric composition and air quality modeling tools
- `ufs-community/ufs-ci-tools`: Reusable GitHub Actions workflows, utility scripts, and automation templates for the UFS community

---

## Getting Started

### 1. Prerequisites & Authentication

- **Runtime**: Python 3.13 and [uv](https://docs.astral.sh/uv/) (or [Docker](https://www.docker.com/))
- **GitHub Access**:
  - **Recommended**: Local [GitHub CLI (`gh`)](https://cli.github.com/) authenticated via `gh auth login` (read-only token is fully sufficient).
  - **Alternative**: A GitHub Personal Access Token (PAT) with `repo` or `public_repo` read scope, set via `UFS_CHEM_GITHUB_TOKEN` or `GITHUB_TOKEN`.

GitHub credentials are automatically resolved in this priority order:
1. Explicit CLI argument: `--token <PAT>`
2. Application environment variable: `UFS_CHEM_GITHUB_TOKEN`
3. Standard environment variable: `GITHUB_TOKEN`
4. Local GitHub CLI session: `gh auth token`

---

### 2. Installation (DB-Less by Default)

Clone the repository and install dependencies:
```bash
git clone https://github.com/benkozi/ufs-chem-pr-review-mcp.git
cd ufs-chem-pr-review-mcp
uv sync --all-groups
```

By default, `ufs-chem-pr-review-mcp` runs in **DB-less mode** with zero database setup required — all deterministic Ponytail audits, UFS-Chem / OMD-Skills domain rules, GitHub PR fetching, guideline resources, and `review_payload.json` generation work out of the box without creating any SQLite files on disk.

#### Optional: Attaching an External Historical Review Database (`UFS_PR_REVIEW_DB_PATH`)

To enable historical PR review precedent search (`search_review_history`, `get_repo_review_stats`, and FTS5 precedent matching during `evaluate_pr` / `evaluate_diff`), set `UFS_PR_REVIEW_DB_PATH` to an existing SQLite database file:

- **Obtain an existing copy**: Please **[post an issue](https://github.com/benkozi/ufs-chem-pr-review-mcp/issues/new)** on this repository if you would like to figure out how to get an existing copy of the historical review database.
- **Create a database from scratch** *(explicit opt-in only — never created automatically)*:
  - Use the **`create-review-db`** workspace skill (`.agents/skills/create-review-db/SKILL.md`), **or**
  - Run `ufs-chem-pr-review-sync` with `--create-db` and an external `--db` path:
    ```bash
    uv run ufs-chem-pr-review-sync \
      --create-db \
      --db ~/ufs-chem-data/ufs_chem_reviews.sqlite3 \
      --config config/repositories.yaml
    ```
  *(Place the database outside the Git repository and avoid writing directly to a live Google Drive / Dropbox synced folder; copy checkpointed `.sqlite3` snapshots after sync completes.)*

> [!NOTE]
> If you are authenticated with `gh`, `ufs-chem-pr-review-sync` runs automatically without needing to pass a token. If `gh` is unauthenticated, pass `--token <PAT>` or set `GITHUB_TOKEN`.

---

### 3. Configuring the MCP Server

You can run the MCP server using either **`uv` (recommended)** or a **Docker container**.

#### Option A: Native Execution with `uv` (Recommended)

##### MCP Client Configuration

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
        "UFS_CHEM_LOG_LEVEL": "INFO"
      }
    }
  }
}
```

To attach an optional external SQLite database, add `"UFS_PR_REVIEW_DB_PATH"` to `"env"`:
```json
      "env": {
        "UFS_PR_REVIEW_DB_PATH": "/absolute/path/to/ufs_chem_reviews.sqlite3",
        "UFS_CHEM_LOG_LEVEL": "INFO"
      }
```

---

#### Option B: Containerized Execution with Docker

The Docker image clones the repository internally and runs in **DB-less mode** by default (no host directory or volume mounts required).

##### 1. Build the Docker Image
```bash
docker build -t ufs-chem-pr-review-mcp:latest .
```
*(Optionally specify a branch or tag: `docker build --build-arg REPO_REF=main -t ufs-chem-pr-review-mcp:latest .`)*

##### 2. Configure Your MCP Client with Docker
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
> **Key Docker Flags for MCP**:
> - **`-i` (interactive)**: Required. Keeps standard input (`STDIN`) open so the host client can send JSON-RPC requests to the MCP server.
> - **Do NOT use `-t` (TTY)**: A pseudo-TTY converts `\n` to `\r\n` and injects escape sequences that corrupt JSON-RPC protocol framing.
> - **`-e GITHUB_TOKEN`**: Forwards your host `GITHUB_TOKEN` environment variable into the container for evaluating live GitHub pull requests with `evaluate_pr`.
> - **Optional external database mount**: To attach a host SQLite database, add `-v /path/to/host/db-dir:/data:ro -e UFS_PR_REVIEW_DB_PATH=/data/ufs_chem_reviews.sqlite3` (omit `:ro` if you also want `record_review_comments` to persist findings back to the database).

---

### 4. Verification & Example Prompts

After saving your configuration and restarting your client:
1. Confirm that `ufs-chem-pr-review` is connected in your MCP client's server status list.
2. Test a query with the assistant:
   - **DB-less or DB mode**: *"List available coding guidelines from ufs-chem-pr-review."*
   - **With `UFS_PR_REVIEW_DB_PATH` configured**: *"Show me review statistics for ufs-community/CATChem using ufs-chem-pr-review."*

> [!TIP]
> Check out [**`docs/example-prompts.md`**](docs/example-prompts.md) for a comprehensive collection of copy-pasteable prompt recipes covering live PR evaluations, local diff auditing, historical precedent search, and patch generation.


## CLI Sync Usage

Use `ufs-chem-pr-review-sync` to create (explicit opt-in) or incrementally refresh an external review database from GitHub.

> [!IMPORTANT]
> - Synchronization strictly requires a GitHub token (via `--token`, `UFS_CHEM_GITHUB_TOKEN`, `GITHUB_TOKEN`, or local `gh auth login`). Unauthenticated sync is blocked to prevent consuming anonymous rate limits.
> - `ufs-chem-pr-review-sync` **never creates a new database file by default**. Pass `--create-db` explicitly to initialize a new database from scratch.

```bash
# Explicitly create a new database from scratch across all configured repositories
uv run ufs-chem-pr-review-sync \
  --create-db \
  --db ~/ufs-chem-data/ufs_chem_reviews.sqlite3 \
  --config config/repositories.yaml

# Incrementally refresh an existing database configured via UFS_PR_REVIEW_DB_PATH
export UFS_PR_REVIEW_DB_PATH=~/ufs-chem-data/ufs_chem_reviews.sqlite3
uv run ufs-chem-pr-review-sync --config config/repositories.yaml

# Sync a specific repository with optional pruning (opt-in for large datasets)
uv run ufs-chem-pr-review-sync \
  --db ~/ufs-chem-data/ufs_chem_reviews.sqlite3 \
  --repo ufs-community/CATChem \
  --retention-days 180 \
  --max-records 500
```

---

## MCP Server Capabilities

### Tools
- `evaluate_pr`: Evaluates a GitHub PR by URL (`pr_url`) or repository & PR number (`repo`, `pr_number`). Pulls live unified diff, inline PR review comments, conversation threads, and pending review drafts. Runs Ponytail and domain rules, retrieves matching historical review comments, and outputs structured review context.
- `evaluate_diff`: Analyzes raw unified diff text locally without making external GitHub API calls.
- `search_review_history`: Performs full-text search (SQLite FTS5) across past review comments with repository, language, and category filters (returns a structured `DatabaseUnavailableResponse` in DB-less mode).
- `get_repo_review_stats`: Returns review metrics, comment volumes, and top category patterns for a repository (returns a structured `DatabaseUnavailableResponse` in DB-less mode).
- `format_review_output`: Formats findings into `markdown`, `patch` (`git apply`), or pending-only `github_json` format (omits `"event"` so it can only ever create a `PENDING` review on GitHub).
- `generate_patch`: Combines multiple `CodePatch` hunks into a single unified diff patch.
- `record_review_comments`: Parses deep-dive code review findings (P0 Blocker, P1 Major, P2 Moderate, P3 Minor) from markdown report files or structured objects, automatically writes a pending-only `review_payload.json` + `review_payload_body.md` alongside `review_file_path` for staging draft reviews via `gh api`, and persists findings into the external SQLite database whenever `UFS_PR_REVIEW_DB_PATH` is configured and writable.

### Resources
- `ufs-chem://repositories`: JSON catalog of tracked repositories and branch configurations.
- `ufs-chem://guidelines`: JSON index listing all available guideline categories and descriptions.
- `ufs-chem://guidelines/{category}`: Full markdown guidelines and reviewer instructions returning strongly typed `GuidelineResourceInfo` models. Supports 14 categories (`general`, `fortran`, `cpp`, `bash`, `python`, `makefile`, `code-review-generic`, `chemistry_physics`, `ee2`, `ee2-review-gate`, `github-actions`, `rdhpcs-hpc`, `hpc_libraries`, `ponytail`).

### Prompts
- `review_pr`: Prompting template that guides the user's client LLM through an atmospheric chemistry pull request review workflow. See [**`docs/example-prompts.md`**](docs/example-prompts.md) for usage patterns.

---

## Posting Pending Reviews to GitHub (`gh api`)

When `record_review_comments` is called with `review_file_path` (automatically triggered in Phase 8 of the `review-pr` skill), it writes a GitHub REST API payload file named **`review_payload.json`** in the **same directory as the markdown review report**:

```text
/path/to/review-dir/
├── <review-name>.md
└── review_payload.json   <-- Auto-generated pending-only gh api payload
```

*(You can also override the output location by passing `payload_output_path` to `record_review_comments`, and the exact resolved path is returned in the tool response as `review_payload_path`.)*

### 1. Pending-Only Safety Guarantee
`GitHubReviewPayload` strictly omits (and forbids via Pydantic `extra="forbid"`) the `"event"` field. In GitHub's `POST /repos/{owner}/{repo}/pulls/{pull_number}/reviews` REST API, omitting `"event"` guarantees that the API **only ever creates a `PENDING` draft review** visible only to you in the GitHub UI—it can never publicly submit `APPROVE`, `REQUEST_CHANGES`, or `COMMENT` until you inspect the draft on GitHub and click **Submit review**.

### 2. How to Pass a Write-Capable Token to `gh api`
Keeping your default `gh auth` session read-only is recommended for normal day-to-day browsing and MCP queries. To stage a pending review on GitHub without modifying your stored `gh auth` login, pass a write-capable token for that single command via the `GH_TOKEN` environment variable:

```bash
# Recommended: Read a write-scoped PAT from a chmod 600 file (keeps token out of shell history)
GH_TOKEN="$(< ~/.config/gh/pr_write_token)" gh api \
  repos/<owner>/<repo>/pulls/<pr_number>/reviews \
  --method POST \
  --input /path/to/review-dir/review_payload.json

# Or pass inline for a one-off invocation
GH_TOKEN="github_pat_..." gh api \
  repos/<owner>/<repo>/pulls/<pr_number>/reviews \
  --method POST \
  --input /path/to/review-dir/review_payload.json
```

#### Required Token Scopes
- **Fine-grained Personal Access Token (recommended)**:
  - **Resource owner**: Target organization or user (e.g., `NOAA-EMC`, `ufs-community`)
  - **Repository access**: Selected repositories (or All repositories)
  - **Repository permissions**:
    - **Pull requests**: `Read and write` *(required to create pending reviews and inline diff comments)*
    - **Contents**: `Read-only` *(required to resolve commit SHAs and diff blobs)*
- **Classic Personal Access Token**:
  - `public_repo` (for public repositories) or `repo` (for private/internal repositories).

> [!NOTE]
> **One Pending Review per PR Limit & Diff-Hunk Validation**:
> - GitHub allows at most **one** `PENDING` review per user per PR at a time. If you already have an open pending review on the PR, either submit/discard it in the GitHub **Files changed** tab first, or delete the pending draft via `gh api`.
> - If `diff_text` is passed to `record_review_comments` (or `build_pending_review_payload`), any file-level or out-of-diff finding is anchored to the first available right-side diff line of its modified file (or the first modified file in the PR diff for unmodified/PR-wide findings), aggregated into at most one inline comment per anchor line with visible titles and collapsed `<details>` bodies (and any ` ```suggestion ` fences demoted to plain code blocks) so GitHub never rejects the `POST` with `HTTP 422 (PullRequestReviewComment.line must be part of the diff)`. Only when no right-side diff hunks exist do those findings fall back to `File-Level & Out-of-Diff Findings` in `review_payload_body.md`.

### Recursive Submodule Stack Reviews (`--recursive`) & `ufs-chem-pr-review-post`

For multi-repository UFS pull requests (such as `ufs-community/ufs-weather-model` PRs that update `UFSATM`, `ccpp-framework`, `ccpp-physics`, and `C3`), the MCP server exposes `resolve_pr_stack` and a batch posting CLI `ufs-chem-pr-review-post`:

1. **Discover the stack (`resolve_pr_stack` MCP tool)**:
   - Traverses updated gitlink submodule pointers recursively (`max_depth=5`, cycle-safe), normalizes fork-pointed `.gitmodules` entries to canonical upstream repositories, matches subcomponent PRs via PR body links / `/commits/{sha}/pulls` / fork-branch head lookups, flags gitlink-vs-PR SHA drift, and writes an editable `stack_manifest.json`.
   - Use `review-pr --recursive` to run the two-pass stack-aware review into flat depth-prefixed subfolders (`00_<root>_pr<n>/`, `01_<child>_pr<n>/`, …).
2. **Pre-flight, Stage, and Submit (`ufs-chem-pr-review-post`)**:
   ```bash
   # 1. Read-only pre-flight check (multi-org token access, SHA freshness, existing pending drafts)
   GH_TOKEN="$(< ~/.config/gh/pr_write_token)" uv run ufs-chem-pr-review-post \
     --manifest reviews/ufs-weather-model-3472/stack_manifest.json --dry-run

   # 2. Batch-stage PENDING reviews (inline comments only) and print /files links for Web UI curation
   GH_TOKEN="$(< ~/.config/gh/pr_write_token)" uv run ufs-chem-pr-review-post \
     --manifest reviews/ufs-weather-model-3472/stack_manifest.json --stage

   # 3. After curating inline comments in the GitHub Web UI, submit the exact curated PENDING
   #    reviews WITH review_payload_body.md attached (solves GitHub Web UI's empty pending body box)
   GH_TOKEN="$(< ~/.config/gh/pr_write_token)" uv run ufs-chem-pr-review-post \
     --manifest reviews/ufs-weather-model-3472/stack_manifest.json --submit

   # Optional: interactive clipboard walk if you prefer clicking "Finish your review" in the Web UI
   uv run ufs-chem-pr-review-post \
     --manifest reviews/ufs-weather-model-3472/stack_manifest.json --walk-ui --open
   ```
   - `--submit` defaults to `REQUEST_CHANGES` with an interactive per-PR prompt (`[R]equest changes / [C]omment / [A]pprove / [S]kip / [Q]uit`), supports `--event auto` (uses each node's `recommended_verdict`) and repeatable `--pr-event owner/repo#pr=EVENT` overrides, and guards against GitHub's HTTP 422 on self-authored PRs (defaults to `COMMENT`).
   - `ufs-chem-pr-review-post` also works on single PRs via `--pr-url <url> --payload <review_payload.json>`.

---

## Agent Workspace Skills

The repository includes ready-to-use, agent-agnostic skills in `.agents/skills/` following the standard `SKILL.md` layout (compatible with skill-aware AI coding agents such as Claude Code, Codex, Cursor, GitHub Copilot, Gemini CLI, and Antigravity):

- **`create-review-db`** (`.agents/skills/create-review-db/SKILL.md`):
  Explicitly bootstraps and populates a brand-new external SQLite review database from scratch via `ufs-chem-pr-review-sync --create-db`, verifies schema/FTS5 health, and outputs `UFS_PR_REVIEW_DB_PATH` wiring instructions. Never auto-triggered.
  *Usage*: Prompt *"Create a new review database from scratch at ~/ufs-chem-data/ufs_chem_reviews.sqlite3"*.

- **`refresh-review-db`** (`.agents/skills/refresh-review-db/SKILL.md`):
  Incrementally syncs and updates an existing external historical PR review database (`$UFS_PR_REVIEW_DB_PATH`) across configured UFS-Chem repositories. Automatically detects `gh` CLI auth, triggers incremental updates, and verifies DB health (refuses to create a new DB by default).
  *Usage*: Prompt *"Refresh the review database"* or *"Sync reviews for ufs-community/CATChem"*.

- **`review-pr`** (`.agents/skills/review-pr/SKILL.md`):
  Runs an autonomous, multi-lens code review of a GitHub PR given its URL, writing the final prioritized review to a specified file.
  - Runs cleanly in **DB-less mode** by default; when `UFS_PR_REVIEW_DB_PATH` is configured, automatically verifies DB freshness (>24h staleness guard with target-repo-only incremental sync).
  - Always pulls down live inline comments, issue discussions, and unsubmitted pending review drafts.
  - Critically evaluates prior comment validity (`[VALID]`, `[INVALID / FALSE POSITIVE]`, `[OUTDATED]`, `[PARTIALLY VALID]`), incorporating EE2 Portability Routing (`[portable]` vs `[WCOSS]`).
  - Synthesizes Ponytail over-engineering metrics, NOAA OMD / `NOAA-EMC/omd-skills` standards, and atmospheric physics rules.
  - Generates clickable repo line links, 1-click GitHub ````suggestion ```` blocks, and unified diff patches.
  - Supports optional local checkout in scratch space (including dependent applications) via `gh pr checkout` for in-depth whole-codebase and cross-coupling analysis.
  - Generates `review_payload.json` + `review_payload_body.md` via `record_review_comments` and persists findings into `$UFS_PR_REVIEW_DB_PATH` whenever a writable external database is configured.
  *Usage*: Prompt *"Review https://github.com/ufs-community/CATChem/pull/123 into reviews/pr-123.md"*.

- **`verify-pr-responses`** (`.agents/skills/verify-pr-responses/SKILL.md`):
  Audits all resolved and unresolved GitHub PR review threads (with an optional reviewer filter) against the PR's current `head` commit and checks incremental follow-up commits for regressions.
  - Classifies every thread into `RESOLVE`, `FOLLOW-UP`, `REOPEN` (for prematurely resolved threads), `WAITING-ON-RESPONSE`, or `VERIFIED-RESOLVED`.
  - Drafts concise, commit-linked follow-up replies and writes `verify-pr-responses-payload.json` in read-only draft mode by default; posting replies, resolving (`resolveReviewThread`), and reopening (`unresolveReviewThread`) execute strictly on explicit request.
  *Usage*: Prompt *"Verify review responses on https://github.com/ufs-community/CATChem/pull/123"*.

- **`refresh-reviewer-skills`** (`.agents/skills/refresh-reviewer-skills/SKILL.md`):
  Audits, fetches, and synchronizes the code review skills, editor auto-activation rules, and MCP guideline resources against upstream authoritative sources:
  - `NOAA-EMC/omd-skills` (via SSH-first shallow clone or `install.sh --agents gemini`)
  - `github/awesome-copilot` (generic code review and PR review extension guidelines)
  - NCO EE2 guidelines and RDHPCS scheduler conventions
  - Optional historical Copilot and peer review conventions in `$UFS_PR_REVIEW_DB_PATH`
  *Usage*: Prompt *"Refresh reviewer skills"* or *"Sync review guidelines against omd-skills"*.


---

## Development & Quality Assurance

```bash
# Run unit test suite with 100% coverage gate
uv run pytest --cov=ufs_chem_pr_review_mcp --cov-report=term-missing --cov-fail-under=100

# Run static type checking
uv run mypy

# Run linting and format checking
uv run ruff check
uv run ruff format --check
uv run yamllint .
```

---

## Acknowledgements

The code quality definitions, reviewer personas, and high-performance computing guidelines embedded in [`src/ufs_chem_pr_review_mcp/resources/guidelines/`](src/ufs_chem_pr_review_mcp/resources/guidelines/) and [`.agents/rules/`](.agents/rules/) are sourced from the NOAA NWS Office of Modeling and Development (OMD) and NCO HPC Environment Equivalence (EE2) instructions developed by Barry Baker ([@bbakernoaa](https://github.com/bbakernoaa)) in [`NOAA-EMC/omd-skills`](https://github.com/NOAA-EMC/omd-skills) and [`bbakernoaa/template-test`](https://github.com/bbakernoaa/template-test), as well as code review practices from [`github/awesome-copilot`](https://github.com/github/awesome-copilot).

These include:
- **Flux Protocol** ([`fortran.instructions.md`](src/ufs_chem_pr_review_mcp/resources/guidelines/fortran.instructions.md)): Modern Fortran (2018+) standards, explicit typing, pure compute kernels, sanitizer checks, and OpenMP variable scoping.
- **Forge Protocol** ([`cpp.instructions.md`](src/ufs_chem_pr_review_mcp/resources/guidelines/cpp.instructions.md)): Modern C++23 standards, strict RAII, memory safety, and Fortran column-major memory layout interoperability (`std::mdspan`).
- **Aero Protocol** ([`python.instructions.md`](src/ufs_chem_pr_review_mcp/resources/guidelines/python.instructions.md)): Python standards for meteorological data processing, Pangeo ecosystem (`xarray`, `dask`), and lazy task graphs.
- **NCO EE2 Standards & Gate** ([`ee2-standards.md`](src/ufs_chem_pr_review_mcp/resources/guidelines/ee2-standards.md) & [`ee2-review-gate.md`](src/ufs_chem_pr_review_mcp/resources/guidelines/ee2-review-gate.md)): HPC Environment Equivalence operational production rules, portability routing, and error-handling hierarchies.
- **HPC Scientific Libraries & RDHPCS** ([`hpc-libraries.md`](src/ufs_chem_pr_review_mcp/resources/guidelines/hpc-libraries.md) & [`rdhpcs-hpc.md`](src/ufs_chem_pr_review_mcp/resources/guidelines/rdhpcs-hpc.md)): ESMF/NUOPC return code validation, ParallelIO (PIO), NetCDF-4, Zarr, and Slurm/PBS scheduler directives.
- **GitHub Actions Security** ([`github-actions.md`](src/ufs_chem_pr_review_mcp/resources/guidelines/github-actions.md)): 3-pillar security audit (injection prevention, commit SHA pinning, and least privilege).
- **Makefiles & Build Systems** ([`makefile.instructions.md`](src/ufs_chem_pr_review_mcp/resources/guidelines/makefile.instructions.md)): Portable POSIX makefiles and explicit dependency trees.
- **Bash Standards** ([`bash.instructions.md`](src/ufs_chem_pr_review_mcp/resources/guidelines/bash.instructions.md)): Google Shell style and EE2 J-Job hierarchy.
