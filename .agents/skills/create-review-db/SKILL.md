---
name: create-review-db
description: >-
  Explicitly bootstrap and populate a brand-new external SQLite historical PR review
  database from scratch using `ufs-chem-pr-review-sync --create-db`. ONLY invoke this
  skill when the user specifically asks to create a new review database from scratch —
  never auto-trigger during `review-pr` or routine `refresh-review-db` runs.
---

# `create-review-db` Runbook

Create a brand-new external SQLite PR review database from scratch and populate it from configured UFS-Chem repositories.

> [!IMPORTANT]
> **Explicit Opt-In Only**: The `ufs-chem-pr-review-mcp` server runs in **DB-less mode** by default and never creates a SQLite file implicitly. Only run this skill when the user explicitly requests creating a new database from scratch.

## Workflow Execution Steps

### Step 1: Confirm Target Path (External to Git)
1. Confirm the desired SQLite output path with the user (if not already provided):
   - **Recommended**: Place the database outside the Git repository, e.g. `~/ufs-chem-data/ufs_chem_reviews.sqlite3`.
   - **Cloud-Synced Folder Caution**: Avoid writing directly into a live Google Drive / Dropbox synced folder during active syncs. Create or sync to a local path first, then copy the checkpointed single `.sqlite3` file to Google Drive for sharing.
2. Check if a file already exists at `<target_path>`:
   ```bash
   ls -lh "<target_path>" 2>/dev/null || echo "NOT_FOUND"
   ```
   - If a file already exists, **stop and ask the user** whether to choose a different path or back up/remove the existing file first. Never silently overwrite or delete an existing database.

### Step 2: Preflight GitHub Authentication & Scope Confirmation
1. Verify GitHub credentials:
   ```bash
   gh auth status
   ```
   - If `gh` is unauthenticated, verify `UFS_PR_REVIEW_GITHUB_TOKEN` or `GITHUB_TOKEN` is exported. If neither is available, stop and ask the user to run `gh auth login` or export a read-only GitHub token.
2. Review `config/repositories.yaml` and confirm scope:
   - **Default core build**: Only `enabled: true` (`tier: core`) UFS-Chem repositories are synced by default. `ufs-weather-model` and other `enabled: false` opt-in groups are **never** synced unless explicitly requested via `--with-group <name>`, `--group <name>`, `--tier <tier>`, `--repo <owner/repo>`, or `--include-disabled`.
   - **Scoped / opt-in build (optional)**: Pass `--with-group ufs-weather-model` (or `--group ufs-weather-model`), `--max-prs <N>`, `--retention-days <days>`, or `--max-records <records>`. Follow-up diff tracking is automatically off for `adjacent`/`ecosystem` repos to keep API usage low (~200–250 REST calls for a full-history backfill of the 7 curated UFS-WM repos).

### Step 3: Initialize & Populate Database (`--create-db`)
Run the synchronizer with the explicit `--create-db` opt-in flag:
```bash
uv run ufs-chem-pr-review-sync \
  --create-db \
  --db "<target_path>" \
  --config config/repositories.yaml \
  [--with-group ufs-weather-model | --group ufs-weather-model] \
  [--repo <repo_name>] \
  [--max-prs <N>] \
  [--retention-days <days>] \
  [--max-records <records>] \
  --log-level INFO
```
The synchronizer will:
1. Create parent directories and initialize the SQLite schema + FTS5 index/triggers.
2. Fetch pull requests, commits, and review comments via the GitHub REST API.
3. Classify comments and resolve diff follow-up status.
4. Run `PRAGMA wal_checkpoint(TRUNCATE)` and switch to `PRAGMA journal_mode = DELETE` on completion so the resulting `.sqlite3` file is self-contained and portable on read-only mounts.

### Step 4: Verify Schema, FTS5 Index & Health
Run a read-only verification check against `<target_path>`:
```bash
uv run python -c "
import pathlib, sqlite3
db = pathlib.Path('<target_path>').expanduser().resolve()
con = sqlite3.connect(f'{db.as_uri()}?mode=ro', uri=True)
cur = con.cursor()
repos = cur.execute('SELECT count(*) FROM repositories').fetchone()[0]
prs = cur.execute('SELECT count(*) FROM pull_requests').fetchone()[0]
comments = cur.execute('SELECT count(*) FROM review_comments').fetchone()[0]
fts = cur.execute('SELECT count(*) FROM comments_fts').fetchone()[0]
latest = cur.execute('SELECT max(created_at) FROM review_comments').fetchone()[0]
size_mb = db.stat().st_size / (1024 * 1024)
print(f'Path: {db} ({size_mb:.2f} MB)')
print(f'Repos: {repos}, PRs: {prs}, Comments: {comments}, FTS5 rows: {fts}, Latest: {latest}')
"
```

### Step 5: Present Summary & `UFS_PR_REVIEW_DB_PATH` Wiring Instructions
Report the database stats and provide ready-to-paste wiring snippets:

1. **MCP Client Configuration** *(add to your MCP client's configuration file, e.g. `mcp_config.json`, `.mcp.json`, or Claude/Cursor/Gemini settings)*:
   ```json
   "env": {
     "UFS_PR_REVIEW_DB_PATH": "<absolute_target_path>",
     "UFS_PR_REVIEW_LOG_LEVEL": "INFO"
   }
   ```
2. **Shell Profile (`~/.zshrc` or `~/.bashrc`)** *(for CLI sync and skill scripts)*:
   ```bash
   export UFS_PR_REVIEW_DB_PATH="<absolute_target_path>"
   ```
