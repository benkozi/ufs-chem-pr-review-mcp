# Historical Review Database Guide (`ufs-chem-pr-review-sync`)

By default, `ufs-chem-pr-review-mcp` runs in **DB-less mode** with zero database setup required. Optionally attaching an external SQLite review database (`UFS_PR_REVIEW_DB_PATH`) enables historical PR review precedent retrieval (`evaluate_pr`, `evaluate_diff`), full-text search (`search_review_history`), and repository metrics (`get_repo_review_stats`).

> [!IMPORTANT]
> **Sync Hygiene**: Keep the SQLite database **outside** the Git repository. If you share or back up the database via Dropbox, Google Drive, or OneDrive, always sync against a **local copy** (e.g. `~/ufs-chem-data/ufs_chem_reviews.sqlite3` or `/tmp/ufs_chem_reviews.sqlite3`) and copy the finished `.sqlite3` file back after `ufs-chem-pr-review-sync` completes and checkpoints it to `DELETE` journal mode.

---

## 1. Obtaining or Creating a Database

### Option A: Use a Shared Snapshot (Fastest)

[Open an issue](https://github.com/benkozi/ufs-chem-pr-review-mcp/issues/new) on this repository to request a pre-populated `.sqlite3` snapshot, save it locally, and wire `UFS_PR_REVIEW_DB_PATH` (see [Section 5](#5-wiring-the-database-into-your-mcp-client)).

### Option B: Create a New Database From Scratch (`--create-db`)

`ufs-chem-pr-review-sync` **refuses** to create a database implicitly. Pass `--create-db` explicitly to initialize a brand-new SQLite file and populate the default `enabled: true` core UFS-Chem repositories (`CATChem`, `CECE`, `HELM`, `ufs-chem-assay`, `ufs-chem-container`, `ufs-ci-tools`):

```bash
uv run ufs-chem-pr-review-sync \
  --create-db \
  --db ~/ufs-chem-data/ufs_chem_reviews.sqlite3 \
  --config config/repositories.yaml
```

You can also invoke the **`create-review-db`** agent skill to run this interactively with preflight checks and health verification.

---

## 2. Updating an Existing Database

Export `UFS_PR_REVIEW_DB_PATH` (or pass `--db <path>`) and run `ufs-chem-pr-review-sync` without `--create-db`:

```bash
export UFS_PR_REVIEW_DB_PATH=~/ufs-chem-data/ufs_chem_reviews.sqlite3

# Routine incremental refresh of default core UFS-Chem repositories only
uv run ufs-chem-pr-review-sync
```

You can also invoke the **`refresh-review-db`** agent skill.

### Opt-In Guardrail & Repository Selection Flags

Repositories marked `enabled: false` in [`config/repositories.yaml`](../config/repositories.yaml) — including `ufs-community/ufs-weather-model` and its coupled subrepositories (`NOAA-EMC/AQM`, `GEOS-ESM/GOCART`, `NOAA-EMC/GOCART`, `NOAA-EMC/ufsatm`, `ESCOMP/CMEPS`, `ufs-community/ccpp-physics`) — are **never** queried by default sync runs.

Use the generic selector flags to opt in explicitly:

| Goal | Command |
| :--- | :--- |
| Default core UFS-Chem repos only (`enabled: true`) | `uv run ufs-chem-pr-review-sync` |
| Single repository (case-insensitive, overrides `enabled: false`) | `uv run ufs-chem-pr-review-sync --repo ufs-community/CATChem` |
| Opt-in group only (e.g. `ufs-weather-model` & submodules) | `uv run ufs-chem-pr-review-sync --group ufs-weather-model` |
| Default core repos **plus** an opt-in group | `uv run ufs-chem-pr-review-sync --with-group ufs-weather-model` |
| Specific tier (`core`, `adjacent`, `ecosystem`) | `uv run ufs-chem-pr-review-sync --tier adjacent` |
| All configured repositories (including `enabled: false`) | `uv run ufs-chem-pr-review-sync --include-disabled` |
| Bounded trial backfill (e.g. latest 50 PRs per repo) | `uv run ufs-chem-pr-review-sync --group ufs-weather-model --max-prs 50` |
| Force full re-sync (bypass incremental `updated_at` skip) | `uv run ufs-chem-pr-review-sync --repo ufs-community/CATChem --full-resync` |

`--repo`, `--group`, `--with-group`, and `--tier` are all repeatable.

---

## 3. GitHub Rate-Limit Safety & Follow-Up Diffs

`ufs-chem-pr-review-sync` is designed for unattended backfills without hitting GitHub bans or exhausting your 5,000 req/hr quota:

- **Bulk Comments & Incremental Short-Circuiting**: Full backfills and incremental refreshes fetch repository-level comments via `GET /repos/{owner}/{repo}/pulls/comments` (100 comments/request) and skip unchanged closed PRs. A full-history backfill of all 7 `ufs-weather-model` group repos (~3,670 PRs / ~8,800 comments) uses ~140 REST calls total; subsequent incremental refreshes use ~15 calls.
- **Tier-Scoped Follow-Up Diffs**: Commit diff follow-up tracking (`get_pr_commits` / `get_commit_detail`) is **ON by default for `tier: core`** and **OFF by default for `adjacent`/`ecosystem`** to avoid ~100× API fan-out on large ecosystem repos. Override with `--skip-followup-diffs` or `--with-followup-diffs`.
- **Polite Pacing & Wait-Until-Reset**:
  - `--request-delay <sec>` *(default: `0.2`)*: Polite pause between consecutive requests; automatically slows down further as remaining quota drops below `2 × --rate-limit-reserve`.
  - `--rate-limit-reserve <N>` *(default: `500`)*: Proactive `X-RateLimit-Remaining` floor. At or below this reserve, the CLI pauses cleanly until `X-RateLimit-Reset + 5s` (in 30s `Ctrl+C`-interruptible chunks) and resumes automatically rather than hitting `0` or exiting.
  - `--max-requests-per-hour <N>` *(optional, e.g. `400`)*: Self-imposed hourly request ceiling for ultra-gentle pacing.
  - `--fail-on-rate-limit`: Optional override for non-interactive CI runs that prefer exiting immediately instead of waiting for reset.

---

## 4. Live-Reloaded Retrieval Weighting (`config/repositories.yaml`)

When multiple domains are loaded in the database (e.g. `chem`, `atmosphere`, `coupling`, `infra`), precedent retrieval uses 3-pool stratified FTS5 `bm25()` queries (target repo, same domain, cross-domain ecosystem), repo-scoped exact-path bonuses, a cross-cutting engineering floor (`esmf_nuopc`, `concurrency_hpc`, `build_packaging`, `ci_testing`), and a per-repo diversity cap to minimize cross-repo leakage.

All global weights are configured in the documented `retrieval:` block at the top of [`config/repositories.yaml`](../config/repositories.yaml):

```yaml
retrieval:
  same_repo_multiplier: 1.25
  same_domain_multiplier: 1.0
  adjacent_domain_multiplier: 0.75
  distant_domain_multiplier: 0.35
  cross_cutting_floor: 0.75
  same_repo_exact_path_bonus: 50.0
  cross_repo_exact_path_bonus: 15.0
  max_non_target_repo_fraction: 0.34
```

- **No MCP server restart required**: The MCP server watches `config/repositories.yaml`'s modification time and reloads updated weights live on the next `evaluate_pr` or `evaluate_diff` call (falling back safely to the last valid weights if the file has a transient syntax error mid-edit).

---

## 5. Wiring the Database Into Your MCP Client

Add `UFS_PR_REVIEW_DB_PATH` to your MCP client configuration (e.g. `mcp_config.json`, `.mcp.json`, or Claude/Cursor/Gemini settings):

```json
"env": {
  "UFS_PR_REVIEW_DB_PATH": "/absolute/path/to/ufs_chem_reviews.sqlite3",
  "UFS_PR_REVIEW_LOG_LEVEL": "INFO"
}
```

For Docker, mount the directory read-only:

```bash
-v /path/to/db-dir:/data:ro -e UFS_PR_REVIEW_DB_PATH=/data/ufs_chem_reviews.sqlite3
```

---

## 6. Retention Pruning & Health Verification

### Optional Pruning

```bash
uv run ufs-chem-pr-review-sync \
  --db ~/ufs-chem-data/ufs_chem_reviews.sqlite3 \
  --retention-days 365 \
  --max-records 1000
```

### Read-Only Integrity & FTS5 Health Check

```bash
uv run python -c "
import os, pathlib, sqlite3
p = pathlib.Path(os.environ['UFS_PR_REVIEW_DB_PATH']).expanduser().resolve()
con = sqlite3.connect(f'{p.as_uri()}?mode=ro', uri=True)
integrity = con.execute('PRAGMA integrity_check;').fetchone()[0]
jmode = con.execute('PRAGMA journal_mode;').fetchone()[0]
repos = con.execute('SELECT count(*) FROM repositories;').fetchone()[0]
prs = con.execute('SELECT count(*) FROM pull_requests;').fetchone()[0]
comments = con.execute('SELECT count(*) FROM review_comments;').fetchone()[0]
fts = con.execute('SELECT count(*) FROM comments_fts;').fetchone()[0]
print(f'{p} ({p.stat().st_size / (1024*1024):.2f} MB) | integrity={integrity} | journal={jmode}')
print(f'Repos={repos} | PRs={prs} | Comments={comments} | FTS5={fts}')
"
```
