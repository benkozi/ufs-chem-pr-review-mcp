# Advanced MCP Review Workflows

This guide covers power-user and code-manager workflows in `ufs-chem-pr-review-mcp`: recursive multi-repository submodule stack reviews (`--recursive`), automated batch staging and submission (`ufs-chem-pr-review-post`), external historical review databases (`UFS_PR_REVIEW_DB_PATH`), local scratch-space cross-component checkouts, and follow-up verification skills.

*(New to the server? Start with [**`docs/my-first-mcp-enabled-pr-review.md`**](my-first-mcp-enabled-pr-review.md).)*

---

## 1. Recursive Submodule Stack Reviews (`--recursive`)

Large UFS pull requests (such as `ufs-community/ufs-weather-model#3472`) frequently update nested git submodules across multiple GitHub organizations (e.g., `ufs-community/ufs-weather-model` → `NOAA-EMC/ufsatm` → `NCAR/ccpp-framework` & `ufs-community/ccpp-physics` → `ufs-community/c3`).

### How Stack Discovery Works (`resolve_pr_stack`)
The `resolve_pr_stack` MCP tool builds a machine-readable `stack_manifest.json` from a root PR:
1. **Paginated Gitlink Diff**: Scans all changed files (paginating past GitHub's 100-file single-page limit) for updated/added `-Subproject commit` / `+Subproject commit` pointers, ignoring unchanged or deleted submodules.
2. **Fork-Aware Repository Normalization**: Reads `.gitmodules` at the parent's `head_sha` and resolves relative URLs and personal forks (`GET /repos/{owner}/{repo}` → `parent.full_name`).
3. **Multi-Signal PR Discovery**:
   - **Signal 1**: Cross-references PR URLs in parent/ancestor PR bodies (including community org forks in the same fork network, such as `ufs-community/ccpp-physics`), verifying `pr.head.sha == new_sha` and flagging **SHA-drift warnings** when they diverge.
   - **Signal 2**: Queries `GET /repos/{repo}/commits/{new_sha}/pulls`, with a backup fork-branch lookup (`GET /repos/{repo}/pulls?head={fork_owner}:{branch}&state=all`).
   - **Signal 3**: Falls back to `COMMIT_RANGE_ONLY` (`/compare/{old_sha}...{new_sha}`) when a submodule bump has no associated PR.
4. **Postable Classification**: Only `OPEN` PRs are marked `"postable": true`. Already-`MERGED` / `CLOSED` PRs and `COMMIT_RANGE_ONLY` bumps are still reviewed for stack context (with any blocking issues rolled up to the parent PR adopting that hash), but no standalone pending review is staged on them.

### Running a Recursive Review
Prompt your agent with `--recursive` and a target **directory**:

> *"Review https://github.com/ufs-community/ufs-weather-model/pull/3472 --recursive into `reviews/ufs-weather-model-3472/`"*

The `review-pr` skill executes a **two-pass stack pipeline**:
- **Pass 1 (Bottom-Up Digest, `L_max → L0`)**: Summarizes each node's intent, modified interfaces (Fortran signatures, CCPP `.meta` files, namelists, `.gitmodules`), and CI status into `stack_context.md`.
- **Pass 2 (Context-Aware Per-PR Reviews)**: Reviews each node with `stack_context.md` in context, routing code findings to the owning repo/PR and writing flat, depth-prefixed subfolders:

```text
reviews/ufs-weather-model-3472/
├── stack_manifest.json              # Machine-readable DAG (editable override checkpoint)
├── stack_context.md                 # Shared bottom-up interface/intent digest
├── stack_summary.md                 # Executive rollup across the whole stack
├── 00_ufs-weather-model_pr3472/
│   ├── review.md
│   ├── review_payload.json
│   └── review_payload_body.md       # Includes collapsible Recursive Stack Review table
├── 01_ufsatm_pr1181/
│   ├── review.md
│   ├── review_payload.json
│   └── review_payload_body.md
├── 02_ccpp-framework_pr800/         # MERGED_PR -> context-only (no review_payload.json)
│   ├── review.md
│   └── review_payload_body.md
└── 02_ccpp-physics_pr429/
    ├── review.md
    ├── review_payload.json
    └── review_payload_body.md
```

### Manual Overrides via `stack_manifest.json`
No separate override config format is needed — `stack_manifest.json` itself is an editable checkpoint:
- Skip staging/reviewing a submodule by setting `"postable": false` or removing its entry.
- Fix an unlinked or misdetected PR by editing `pr_url` / `pr_number` (or adding a node) and passing `--manifest reviews/<dir>/stack_manifest.json`.

---

## 2. Automated Batch Staging & Submission (`ufs-chem-pr-review-post`)

Managing pending reviews across 3–5 PRs manually is tedious, and GitHub's Web UI does not pre-fill the "Finish your review" body box from a pending review created via API. `ufs-chem-pr-review-post` solves both cleanly while keeping human review in the loop.

> [!IMPORTANT]
> Always inspect and curate your staged `PENDING` comments in the GitHub Web UI before running `--submit`.

### Multi-Org Token Note
A recursive stack can span multiple GitHub organizations (e.g., `ufs-community` and `NOAA-EMC`; check `required_orgs` in `stack_manifest.json`). Ensure your write-scoped PAT has **Pull requests: Read and write** across every org in `required_orgs` (fine-grained PATs are scoped to one org at a time, so multi-org stacks either need a classic `public_repo` PAT or separate per-org runs).

### Step-by-Step Workflow

```bash
# 1. Read-only pre-flight check (default mode):
#    Verifies PR open state, commit SHA freshness, self-authored PRs, and existing pending drafts
GH_TOKEN="$(< ~/.config/gh/pr_write_token)" uv run ufs-chem-pr-review-post \
  --manifest reviews/ufs-weather-model-3472/stack_manifest.json \
  --dry-run

# 2. Batch-stage PENDING reviews (inline comments only; strictly pending-only safe):
#    Writes staged_reviews.json and prints clickable /files URLs for Web UI curation.
#    Handles existing pending drafts via --on-existing-pending {skip,fail,replace} (default: skip).
GH_TOKEN="$(< ~/.config/gh/pr_write_token)" uv run ufs-chem-pr-review-post \
  --manifest reviews/ufs-weather-model-3472/stack_manifest.json \
  --stage

# 3. Open the printed /files URLs in GitHub and curate (edit/delete) inline comments
#    WITHOUT clicking GitHub's "Finish your review" button.

# 4. Submit the exact curated PENDING reviews WITH review_payload_body.md attached:
#    Calls POST /repos/{owner}/{repo}/pulls/{pr}/reviews/{review_id}/events
GH_TOKEN="$(< ~/.config/gh/pr_write_token)" uv run ufs-chem-pr-review-post \
  --manifest reviews/ufs-weather-model-3472/stack_manifest.json \
  --submit
```

### Selecting Review Events (`--submit`)
- **Default**: `REQUEST_CHANGES` (`--event {REQUEST_CHANGES,COMMENT,APPROVE,auto}`).
- **Interactive per-PR prompt** (enabled by default unless `--yes` is passed): displays live curated inline comment count and report verdict, prompting `[R]equest changes / [C]omment / [A]pprove / [S]kip / [Q]uit` per PR.
- **Auto verdict**: `--event auto` pre-selects each node's `recommended_verdict` from `stack_manifest.json` (falling back to `REQUEST_CHANGES`).
- **Per-PR overrides**: repeatable `--pr-event owner/repo#pr=EVENT` for non-interactive `--yes` runs:
  ```bash
  GH_TOKEN="$(< ~/.config/gh/pr_write_token)" uv run ufs-chem-pr-review-post \
    --manifest reviews/ufs-weather-model-3472/stack_manifest.json \
    --submit --event REQUEST_CHANGES \
    --pr-event NOAA-EMC/ufsatm#1181=APPROVE \
    --yes
  ```
- **Self-authored PR guardrail**: Automatically detects when `pr.user.login == authenticated_user`, warns that GitHub rejects `APPROVE`/`REQUEST_CHANGES` with HTTP 422 on self-authored PRs, and defaults to `COMMENT` (blocking invalid non-`COMMENT` events in `--yes` mode).

### Alternative: Interactive Clipboard Walk (`--walk-ui`)
If you prefer clicking **Finish your review** directly in the GitHub Web UI:
```bash
uv run ufs-chem-pr-review-post \
  --manifest reviews/ufs-weather-model-3472/stack_manifest.json \
  --walk-ui --open
```
Steps through each PR one at a time, automatically copies `review_payload_body.md` to your clipboard (`pbcopy` / `wl-copy` / `xclip`), opens the `/files` tab, and waits for Enter so you simply press `Cmd+V` / `Ctrl+V` and submit.

### Single-PR Usage
`ufs-chem-pr-review-post` also works on standalone single-PR reviews without a manifest:
```bash
GH_TOKEN="$(< ~/.config/gh/pr_write_token)" uv run ufs-chem-pr-review-post \
  --pr-url https://github.com/ufs-community/CATChem/pull/123 \
  --payload reviews/catchem-123/review_payload.json \
  --stage
```

---

## 3. External Historical Review Database (`UFS_PR_REVIEW_DB_PATH`)

By default, `ufs-chem-pr-review-mcp` runs in **DB-less mode** without creating any SQLite files. To enable historical review precedent search (`search_review_history`, `get_repo_review_stats`, and FTS5 precedent matching in `evaluate_pr` / `evaluate_diff`), attach an external SQLite database via `UFS_PR_REVIEW_DB_PATH`:

- **Obtain an existing copy**: [Open an issue](https://github.com/benkozi/ufs-chem-pr-review-mcp/issues/new) on this repository to request a snapshot.
- **Create from scratch** *(explicit opt-in only — `ufs-chem-pr-review-sync` never creates a DB unless `--create-db` is passed)*:
  ```bash
  # Explicitly create a new database outside the Git repo
  uv run ufs-chem-pr-review-sync \
    --create-db \
    --db ~/ufs-chem-data/ufs_chem_reviews.sqlite3 \
    --config config/repositories.yaml

  # Incrementally refresh an existing database configured via UFS_PR_REVIEW_DB_PATH
  export UFS_PR_REVIEW_DB_PATH=~/ufs-chem-data/ufs_chem_reviews.sqlite3
  uv run ufs-chem-pr-review-sync --config config/repositories.yaml

  # Sync a single repository with optional retention pruning
  uv run ufs-chem-pr-review-sync \
    --db ~/ufs-chem-data/ufs_chem_reviews.sqlite3 \
    --repo ufs-community/CATChem \
    --retention-days 180 \
    --max-records 500

  # Opt-in ingestion of ufs-weather-model & curated subrepositories (disabled by default)
  # Follow-up diffs are automatically disabled for adjacent/ecosystem tiers, and polite
  # pacing (--request-delay 0.2, --rate-limit-reserve 500) waits for reset rather than exiting.
  uv run ufs-chem-pr-review-sync --group ufs-weather-model [--max-prs 100] [--max-requests-per-hour 400]

  # Refresh both default enabled core repos AND the ufs-weather-model group together
  uv run ufs-chem-pr-review-sync --with-group ufs-weather-model
  ```
- **Opt-in guardrail & live-reloaded retrieval weighting**:
  - `ufs-community/ufs-weather-model` and its coupled subrepositories (`NOAA-EMC/AQM`, `GEOS-ESM/GOCART`, `NOAA-EMC/GOCART`, `NOAA-EMC/ufsatm`, `ESCOMP/CMEPS`, `ufs-community/ccpp-physics`) default to `enabled: false` in `config/repositories.yaml` and are **never** queried by default sync runs.
  - Precedent retrieval uses 3-pool stratified FTS5 `bm25()` queries (target repo, same domain, cross-domain ecosystem), repo-scoped exact-path bonuses, a cross-cutting engineering floor (`esmf_nuopc`, `concurrency_hpc`, `build_packaging`, `ci_testing`), and a per-repo diversity cap to prevent cross-repo leakage.
  - All global retrieval weights live in the documented `retrieval:` block of `config/repositories.yaml` and **reload live on the next `evaluate_pr` / `evaluate_diff` call without restarting the MCP server**.
- **Sync hygiene**: Place the SQLite file outside the Git repository and avoid writing directly to a live Dropbox / Google Drive synced folder; copy checkpointed `.sqlite3` snapshots after sync completes.
- **MCP client wiring**: Add `"UFS_PR_REVIEW_DB_PATH": "/absolute/path/to/ufs_chem_reviews.sqlite3"` to `"env"` in your MCP client config (or mount `-v /path/to/db-dir:/data:ro -e UFS_PR_REVIEW_DB_PATH=/data/ufs_chem_reviews.sqlite3` in Docker).

---

## 4. Deep-Dive Local Checkouts & Follow-Up Skills

- **Local Scratch-Space Checkouts (`gh pr checkout`)**: For complex cross-module or NUOPC/CCPP coupling changes, ask `review-pr` to check out the PR (and dependent applications like `CATChem`, `CECE`, `HELM`, or `ufs-weather-model`) into an isolated scratch directory to audit whole-codebase call sites, Fortran `intent` contracts, and namelist schemas, and validate unified patches with `git apply --check`.
- **Reviewer Follow-Up & Thread Verification**:
  - Use **`respond-to-reviewer`** to draft concise, commit-linked replies to a specific reviewer's comments.
  - Use **`verify-pr-responses`** after an author pushes fixes to audit resolved and unresolved threads (`RESOLVE`, `FOLLOW-UP`, `REOPEN`, `VERIFIED-RESOLVED`) and check incremental diffs for regressions.
  - See [**`docs/skills.md`**](skills.md) for the complete skill catalog.
