# MCP Server Capabilities

Reference for all tools, resources, prompts, CLI entrypoints, and environment variables exposed by `ufs-chem-pr-review-mcp`.

---

## MCP Tools

| Tool | Access | DB Required? | Description |
| :--- | :--- | :---: | :--- |
| **`evaluate_pr`** | Read-only | Optional | Evaluates a live GitHub PR (`pr_url` or `repo` + `pr_number`). Fetches the unified diff (with paginated file fallback), inline comments, issue discussions, and pending review drafts; executes Ponytail and UFS-Chem / NOAA OMD domain rules; and attaches FTS5 historical review precedents when `UFS_PR_REVIEW_DB_PATH` is configured. |
| **`evaluate_diff`** | Read-only | Optional | Evaluates raw unified git diff text locally without making GitHub API calls, returning Ponytail findings, domain findings, suggested patches, and optional historical precedents. |
| **`resolve_pr_stack`** | Read-only *(writes `stack_manifest.json` if `output_dir` is set)* | No | Recursively traverses updated gitlink submodule pointers (`max_depth` 1–10, default `5`, cycle-safe), resolves fork-pointed `.gitmodules` entries to canonical upstream/fork-network repositories, matches subcomponent PRs via PR body links, `/commits/{sha}/pulls`, and fork-branch head lookups, flags SHA drift, and returns a structured `StackManifest` JSON payload. |
| **`record_review_comments`** | Mutating | Optional | Parses prioritized review findings (`P0`–`P3`) from markdown review reports or structured comment inputs, writes pending-only `review_payload.json` + `review_payload_body.md` alongside `review_file_path` (anchoring out-of-diff findings cleanly), and persists findings to SQLite when `UFS_PR_REVIEW_DB_PATH` is configured and writable. |
| **`search_review_history`** | Read-only | Yes | Runs SQLite FTS5 full-text search across historical review comments with optional filters for `repo`, `language`, `category`, `min_criticality`, and `has_diff_followup_only`. Returns `DatabaseUnavailableResponse` in DB-less mode. |
| **`get_repo_review_stats`** | Read-only | Yes | Returns review volumes, category distributions, and top historical review patterns for a repository. Returns `DatabaseUnavailableResponse` in DB-less mode. |
| **`format_review_output`** | Read-only | No | Formats structured review context into `markdown`, `patch` (`git apply`), `json`, or pending-only `github_json` (omits `"event"`). |
| **`generate_patch`** | Read-only | No | Combines multiple `CodePatch` hunks into a single unified diff patch ready for `git apply`. |

---

## MCP Resources

- **`ufs-chem://repositories`**: JSON catalog of configured repositories and branch metadata (backed by the external SQLite database when attached, or `config/repositories.yaml` in DB-less mode).
- **`ufs-chem://guidelines`**: JSON index of all available coding and review guideline categories (`GuidelineResourceInfo` models).
- **`ufs-chem://guidelines/{category}`**: Full markdown standards and reviewer instructions across 14 categories:
  - Languages & build: `general`, `fortran`, `cpp`, `bash`, `python`, `makefile`
  - Review & quality: `code-review-generic`, `ponytail`
  - Domain & HPC: `chemistry_physics`, `hpc_libraries`, `rdhpcs-hpc`
  - Operational & CI security: `ee2`, `ee2-review-gate`, `github-actions`

---

## MCP Prompts

- **`review_pr`**: Structured prompt template guiding an AI coding agent through an end-to-end atmospheric chemistry and UFS pull request review.

---

## CLI Entrypoints

| Command | Description |
| :--- | :--- |
| **`ufs-chem-pr-review-mcp`** | Starts the STDIO MCP server (all logging directed to `sys.stderr`). |
| **`ufs-chem-pr-review-sync`** | Explicitly creates (`--create-db`) or incrementally refreshes an external SQLite historical review database from GitHub, with optional retention pruning. See [**`docs/advanced-mcp-review.md`**](advanced-mcp-review.md#3-external-historical-review-database-ufs_pr_review_db_path). |
| **`ufs-chem-pr-review-post`** | Pre-flight (`--dry-run`), batch-stage `PENDING` reviews (`--stage`), finalize curated `PENDING` reviews with `review_payload_body.md` attached (`--submit`), or run an interactive clipboard walk (`--walk-ui`) for single PRs or recursive stacks. See [**`docs/advanced-mcp-review.md`**](advanced-mcp-review.md#2-automated-batch-staging--submission-ufs-chem-pr-review-post). |

---

## Environment Variables (`UFS_PR_REVIEW_*`)

All application settings use the `UFS_PR_REVIEW_` prefix:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `UFS_PR_REVIEW_DB_PATH` | *(unset / DB-less)* | Path to an existing external SQLite review database. Never auto-created on startup. |
| `UFS_PR_REVIEW_GITHUB_TOKEN` | *(unset)* | GitHub PAT (falls back to `GITHUB_TOKEN`, then `gh auth token`). |
| `UFS_PR_REVIEW_CONFIG_FILE` | `config/repositories.yaml` | Path to the repositories configuration YAML file. |
| `UFS_PR_REVIEW_LOG_LEVEL` | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |
| `UFS_PR_REVIEW_RETENTION_DAYS` | *(unset)* | Optional retention window in days for `ufs-chem-pr-review-sync` pruning. |
