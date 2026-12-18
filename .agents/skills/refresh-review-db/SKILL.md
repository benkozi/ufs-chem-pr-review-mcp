---
name: refresh-review-db
description: >-
  Sync and update an existing external historical PR review database
  ($UFS_PR_REVIEW_DB_PATH) across UFS-Chem repositories using
  ufs-chem-pr-review-sync. Use this skill whenever the user asks to update,
  refresh, or sync an existing review database, or before running reviews on
  recently updated repositories. Never creates a new database from scratch
  (use create-review-db for that).
---

# `refresh-review-db` Runbook

Automate incremental historical PR review synchronization and updates for an existing external SQLite database used by `ufs-chem-pr-review-mcp`.

## Workflow Execution Steps

### 0. Step 0: Verify External Database Exists
Resolve the target database path from `UFS_PR_REVIEW_DB_PATH` (or an explicit path provided by the user):
```bash
echo "${UFS_PR_REVIEW_DB_PATH:-UNSET}"
```
- If `UFS_PR_REVIEW_DB_PATH` is unset or does not point to an existing file (and the user did not supply an existing `--db` path), **stop immediately** and notify the user:
  > "No existing review database found (`UFS_PR_REVIEW_DB_PATH` is unset or missing). `refresh-review-db` never creates a database by default. Either set `UFS_PR_REVIEW_DB_PATH` to an existing SQLite database (post a GitHub issue if you would like to obtain a copy) or explicitly invoke the `create-review-db` skill to build one from scratch."
- **Never** pass `--create-db` from `refresh-review-db`.

### 1. Step 1: Preflight GitHub Authentication Check
Verify GitHub credentials prior to launching the synchronizer:
```bash
gh auth status
```
- If authenticated via GitHub CLI, `ufs-chem-pr-review-sync` automatically extracts the token via `gh auth token`.
- If unauthenticated, verify if `UFS_PR_REVIEW_GITHUB_TOKEN` or `GITHUB_TOKEN` exists in the environment.
- If no credentials exist, stop and notify the user:
  > "Please authenticate with GitHub CLI via `gh auth login` or export `GITHUB_TOKEN`."

### 2. Step 2: Configuration & Parameter Assessment
- Verify `config/repositories.yaml` is present and review configured repositories (`CATChem`, `CECE`, `HELM`, etc.).
- Parse user arguments:
  - **Default to targeted sync**: Because the database already contains extensive historical review coverage, prefer `--repo <repo_name>` whenever a specific repository is in scope (e.g., `ufs-community/CATChem` or a newly added repo).
  - **All-repository scrape only on explicit request**: Only omit `--repo` (to scrape all repositories in `config/repositories.yaml`) when the user specifically requests syncing **all** repositories.
  - If retention parameters were provided, pass `--retention-days <days>` or `--max-records <records>`.

### 3. Step 3: Execute Sync
Execute the synchronization CLI command (without `--create-db`):
```bash
uv run ufs-chem-pr-review-sync [--db "<db_path>"] [--repo <repo_name>] [--log-level INFO]
```
The synchronizer performs:
1. Retrieval of pull requests, commits, and review comments via GitHub REST API.
2. Code patch and diff follow-up status resolution (`code_modified`, `discussion_only`, etc.).
3. Full-text search (FTS5) indexing and metadata classification.
4. Retention policy enforcement (if requested), WAL checkpointing (`PRAGMA wal_checkpoint(TRUNCATE)`), and switching to `PRAGMA journal_mode = DELETE` for read-only mount portability.

### 4. Step 4: Verification & Database Health Check
Verify that the database at `${UFS_PR_REVIEW_DB_PATH}` (or `<db_path>`) was updated:
```bash
uv run python -c "
import os, pathlib, sqlite3
db = pathlib.Path(os.environ['UFS_PR_REVIEW_DB_PATH']).expanduser().resolve()
con = sqlite3.connect(f'{db.as_uri()}?mode=ro', uri=True)
cur = con.cursor()
prs = cur.execute('SELECT count(*) FROM pull_requests').fetchone()[0]
comments = cur.execute('SELECT count(*) FROM review_comments').fetchone()[0]
latest = cur.execute('SELECT max(created_at) FROM review_comments').fetchone()[0]
print(f'DB: {db} | Indexed PRs: {prs}, Indexed Comments: {comments}, Latest Review: {latest}')
"
```

### 5. Step 5: Present Summary to User
Report the sync results to the user:
- Repositories synchronized.
- Total pull requests and review comments indexed.
- Timestamp of most recent review in the database.
- Any API rate limit warnings.
