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
- **Cloud-Synced Folder Hygiene**: If `UFS_PR_REVIEW_DB_PATH` lives inside a live Dropbox, Google Drive, or OneDrive folder, copy it to a local scratch path (e.g. `/tmp/ufs_chem_reviews.sqlite3`), run `ufs-chem-pr-review-sync --db <local_copy>` so SQLite checkpoints cleanly to `DELETE` journal mode, and copy the single `.sqlite3` file back after verification.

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
- Verify `config/repositories.yaml` is present and review configured repositories (`enabled: true` core UFS-Chem repos vs. `enabled: false` opt-in groups such as `ufs-weather-model`).
- **Opt-In Guardrail (Hard Requirement)**:
  - Default `refresh-review-db` / `ufs-chem-pr-review-sync` runs **ONLY** sync `enabled: true` (`core`) repositories and **MUST NEVER** query or sync `ufs-weather-model` or any `enabled: false` repository unless the user explicitly opts in.
- Parse user arguments:
  - **Default to targeted sync**: Prefer `--repo <repo_name>` whenever a specific repository is in scope (e.g., `ufs-community/CATChem` or `NOAA-EMC/HELM`).
  - **Opt-in groups (`--group` / `--with-group`)**: Only pass `--group <name>` (sync only that group, e.g., `--group ufs-weather-model`) or `--with-group <name>` (sync core + that group) when explicitly requested by the user.
  - **All-repository scrape only on explicit request**: Only omit `--repo` (to sync all `enabled: true` core repos) or pass `--include-disabled` when explicitly requested.
  - **Rate-limit & backfill controls**: Follow-up diff tracking is automatically **ON for `tier: core`** and **OFF for `adjacent`/`ecosystem`** (override with `--skip-followup-diffs` / `--with-followup-diffs`). Pass `--max-prs <N>`, `--request-delay <sec>`, `--rate-limit-reserve <N>` (default `500`), `--max-requests-per-hour <N>`, or `--full-resync` as requested.
  - If retention parameters were provided, pass `--retention-days <days>` or `--max-records <records>`.

### 3. Step 3: Execute Sync
Execute the synchronization CLI command (without `--create-db`):
```bash
uv run ufs-chem-pr-review-sync [--db "<db_path>"] [--repo <repo_name>] [--group <group_name> | --with-group <group_name>] [--max-prs <N>] [--log-level INFO]
```
The synchronizer performs:
1. Incremental retrieval of pull requests (short-circuiting unchanged closed PRs) and bulk repo-level review comments (`GET /pulls/comments?since=...`) with polite pacing and proactive rate-limit reserve waiting.
2. Code patch and diff follow-up status resolution (enabled by default for `tier: core`; disabled by default for `adjacent`/`ecosystem`).
3. Full-text search (FTS5) indexing, metadata classification, and Schema v2 repo metadata (`domain`, `tier`, `base_weight`) updates.
4. Retention policy enforcement (if requested), WAL checkpointing (`PRAGMA wal_checkpoint(TRUNCATE)`), and switching to `PRAGMA journal_mode = DELETE` for read-only mount portability.

### 4. Step 4: Verification & Database Health Check
Verify that the database at `${UFS_PR_REVIEW_DB_PATH}` (or `<db_path>`) was updated cleanly:
```bash
uv run python -c "
import os, pathlib, sqlite3
db = pathlib.Path(os.environ['UFS_PR_REVIEW_DB_PATH']).expanduser().resolve()
con = sqlite3.connect(f'{db.as_uri()}?mode=ro', uri=True)
cur = con.cursor()
integrity = cur.execute('PRAGMA integrity_check').fetchone()[0]
jmode = cur.execute('PRAGMA journal_mode').fetchone()[0]
prs = cur.execute('SELECT count(*) FROM pull_requests').fetchone()[0]
comments = cur.execute('SELECT count(*) FROM review_comments').fetchone()[0]
fts = cur.execute('SELECT count(*) FROM comments_fts').fetchone()[0]
latest = cur.execute('SELECT max(created_at) FROM review_comments').fetchone()[0]
size_mb = db.stat().st_size / (1024 * 1024)
print(f'DB: {db} ({size_mb:.2f} MB) | integrity={integrity} | journal={jmode}')
print(f'Indexed PRs: {prs}, Comments: {comments}, FTS5: {fts}, Latest Review: {latest}')
"
```

### 5. Step 5: Present Summary to User
Report the sync results to the user:
- Repositories synchronized.
- Total pull requests and review comments indexed.
- Timestamp of most recent review in the database.
- Any API rate limit warnings.
