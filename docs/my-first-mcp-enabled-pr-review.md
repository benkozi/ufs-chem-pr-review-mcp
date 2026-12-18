# My First MCP-Enabled PR Review

This guide walks you through running your first code review with `ufs-chem-pr-review-mcp`, inspecting the generated findings, and safely staging a pending review on GitHub using the `gh` CLI.

> [!IMPORTANT]
> **Always review AI-generated content before posting.**
> Automated rules and LLM synthesis are powerful assistants, not a substitute for human engineering judgment. Before staging or submitting any review on GitHub, read every finding carefully: verify line numbers, confirm scientific/domain accuracy, remove false positives or overly nitpicky comments, and make sure the tone is constructive and accurate.

---

## 1. Run Your First Review

Assuming you have installed `ufs-chem-pr-review-mcp` and connected it to your MCP client (see [Getting Started](../README.md#getting-started)), you do **not** need a review database — DB-less mode works out of the box.

Prompt your AI coding agent using the `review-pr` skill:

> *"Review https://github.com/ufs-community/CATChem/pull/123 and write the report to `reviews/catchem-123/review.md`."*

Behind the scenes, the agent:
1. Calls `evaluate_pr` on the MCP server to fetch the live PR diff, existing inline comments, conversation threads, and any pending drafts, then runs Ponytail and UFS-Chem / NOAA OMD rules.
2. Checks GitHub Actions CI status (including recursively checking CI for any updated git submodule hashes).
3. Evaluates existing peer comments for technical validity and writes the prioritized report (`P0`–`P3`) to `reviews/catchem-123/review.md`.
4. Calls `record_review_comments` to generate two ready-to-use GitHub review files alongside the markdown report:

```text
reviews/catchem-123/
├── review.md                 # Full human-readable report (read this first!)
├── review_payload.json       # Pending-only gh api payload (inline comments only)
└── review_payload_body.md    # Top-level review summary (provenance, haiku, Overview, CI)
```

### What the Generated GitHub Output Looks Like

Each inline comment in `review_payload.json` renders a concise, friendly summary visibly at the top, collapses the technical detail inside `<details>`, and keeps any small 1-click ````suggestion```` block outside `<details>`:

````markdown
**[P1 - Major]** Add explicit `stat=` and `errmsg=` checks to the new `allocate(flux_buf(...))` call so out-of-memory failures report a clean error instead of crashing.

<details>
<summary><b>Detail</b></summary>

**Correctness: Unchecked dynamic allocation in `chem_flux_init`**

`allocate(flux_buf(ncol, nlev))` omits `stat=rc, errmsg=msg`, which violates UFS-Chem / ESMF error-handling standards.

**Suggested fix:** Capture `stat=rc, errmsg=msg` and return early with an ESMF log error on failure.

**Test:** Run the `chem_flux_init` unit test with an invalid/oversized dimension check.

</details>

```suggestion
allocate(flux_buf(ncol, nlev), stat=rc, errmsg=msg)
if (rc /= 0) then
  call ESMF_LogSetError(ESMF_RC_MEM_ALLOCATE, msg=trim(msg), line=__LINE__, file=__FILE__, rcToReturn=rc)
  return
end if
```
````

And `review_payload_body.md` provides the matching top-level review summary (provenance commit link, model attribution, 3-line PR haiku, collapsible **Overview**, and collapsible **Updated Submodule CI Status**).

---

## 2. Review & Curate the Output Locally

Before touching GitHub:
1. Open `reviews/catchem-123/review.md` and read the **Executive Summary**, **Existing PR Review Discussions**, and every **`[P0]`–`[P3]` finding**.
2. Check whether any finding is a false positive, duplicates an already-addressed comment, or suggests a change that doesn't fit the PR's scope.
3. If you want to drop or tweak specific inline comments before staging, either:
   - Edit `review_payload.json` / `review_payload_body.md` directly, **or**
   - Stage the pending review as a private draft (Step 3) and edit/delete individual inline comments right in the GitHub Web UI before submitting.

---

## 3. Stage the Pending Review with `gh api`

### Pending-Only Safety Guarantee
`review_payload.json` is serialized by `GitHubReviewPayload`, which strictly omits (and forbids) the `"event"` field. In GitHub's `POST /repos/{owner}/{repo}/pulls/{pull_number}/reviews` API, omitting `"event"` guarantees that the command **only ever creates a private `PENDING` draft review** visible solely to you — it can never publicly submit `COMMENT`, `REQUEST_CHANGES`, or `APPROVE`.

### Passing a Write-Capable Token Safely
Keep your default `gh auth login` session read-only for normal browsing and MCP queries. When staging a pending review, pass a write-scoped Personal Access Token (PAT) for that single command via `GH_TOKEN`:

```bash
# Recommended: store a write-scoped PAT in a chmod 600 file (keeps the token out of shell history)
GH_TOKEN="$(< ~/.config/gh/pr_write_token)" gh api \
  repos/<owner>/<repo>/pulls/<pr_number>/reviews \
  --method POST \
  --input reviews/catchem-123/review_payload.json
```

*(For a one-off invocation you can also pass `GH_TOKEN="github_pat_..." gh api ...`, though reading from a `chmod 600` file avoids saving tokens in shell history.)*

#### Required Token Permissions
- **Fine-grained PAT (recommended)**:
  - **Resource owner**: Target organization or user (e.g., `ufs-community`, `NOAA-EMC`)
  - **Repository access**: Selected repositories (or All repositories)
  - **Repository permissions**:
    - **Pull requests**: `Read and write` *(required to create pending reviews and inline comments)*
    - **Contents**: `Read-only` *(required to resolve commit SHAs and diff blobs)*
- **Classic PAT**: `public_repo` (public repos) or `repo` (private/internal repos).

---

## 4. Curate & Submit on GitHub

1. Open the PR's **Files changed** tab on GitHub (`https://github.com/<owner>/<repo>/pull/<pr_number>/files`).
2. You will see every staged inline comment marked with a yellow **Pending** badge (visible only to you).
3. **Inspect every comment in context**: edit wording, verify any 1-click ````suggestion```` blocks, and delete any comment you don't want to send.
4. Click **Finish your review**, paste the contents of `review_payload_body.md` into the review summary comment box, review it one last time, select **Comment**, **Approve**, or **Request changes**, and click **Submit review**.

---

## Gotchas & Things to Be Careful About

- **Always verify before submitting**: Never blindly submit an AI-generated review. Confirm that file paths, line numbers, physics/unit reasoning, and suggested fixes actually match the code on the PR's current head commit.
- **Why `review_payload_body.md` is separate (GitHub Web UI quirk)**: Even if you include `"body"` when creating a `PENDING` review via the GitHub REST API, GitHub's Web UI **does not pre-populate** the "Finish your review" comment box — and submitting from the Web UI with an empty box overwrites the stored body with `""`. Copy-paste `review_payload_body.md` into the box when finishing in the Web UI, or use `ufs-chem-pr-review-post --submit` (see [Advanced MCP Review](advanced-mcp-review.md)) to submit your curated pending review via API with the body automatically attached.
- **One `PENDING` review per PR limit**: GitHub allows at most **one** `PENDING` review per user per PR at a time. If `gh api` fails with HTTP 422 because you already have an open pending review on that PR, either submit or discard your existing draft in the **Files changed** tab first (or delete it via `gh api`).
- **Force-pushes / stale `commit_id`**: `review_payload.json` pins the exact `commit_id` reviewed. If the PR author pushes new commits or force-pushes before you stage, GitHub may reject comments whose diff lines shifted (`HTTP 422`). Re-run the review against the new head commit.
- **Out-of-diff findings & anchoring**: GitHub rejects inline comments on lines outside the PR diff (`HTTP 422: Line could not be resolved`). When `diff_text` is provided to `record_review_comments`, file-level and out-of-diff findings are automatically anchored to the first valid right-side diff line (with `suggestion` fences demoted to plain code blocks) so staging succeeds cleanly.
- **Self-authored PRs**: GitHub does not allow `APPROVE` or `REQUEST_CHANGES` on your own pull request — select **Comment** if you are reviewing your own PR.
- **Never commit tokens or scratch outputs**: Keep write-scoped PATs outside the repository (e.g., `~/.config/gh/pr_write_token` with `chmod 600`) and avoid committing local `reviews/` scratch files.

---

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| MCP server fails to start (`spawn uv ENOENT`) | GUI IDE/client does not inherit your shell `PATH`. | Use the full path to `uv` in your MCP config (e.g., `/opt/homebrew/bin/uv` on macOS or `~/.local/bin/uv` on Linux — find it with `which uv`). |
| `HTTP 403` when running `evaluate_pr` or `resolve_pr_stack` | Unauthenticated GitHub API rate limit or missing repo access. | Run `gh auth login`, or export `UFS_PR_REVIEW_GITHUB_TOKEN` / `GITHUB_TOKEN`. For multi-org recursive stacks, ensure your token has access to every org in `required_orgs`. |
| `HTTP 422` when staging `review_payload.json` | You already have an open `PENDING` review on that PR, or the author force-pushed after the review was generated. | Submit/discard your existing pending draft in GitHub's **Files changed** tab (or use `ufs-chem-pr-review-post --stage --on-existing-pending replace`), and re-run if the PR head SHA changed. |
| `search_review_history` reports DB-less mode | `UFS_PR_REVIEW_DB_PATH` is unset or points to a non-existent file (the server never auto-creates a DB). | Attach an existing `.sqlite3` database via `UFS_PR_REVIEW_DB_PATH` or create one explicitly with `ufs-chem-pr-review-sync --create-db` (see [Advanced MCP Review](advanced-mcp-review.md#3-external-historical-review-database-ufs_pr_review_db_path)). |

---

## Next Steps
- Ready for multi-repository submodule stacks (`--recursive`), automated batch staging/submission (`ufs-chem-pr-review-post`), or attaching a historical review database? See [**`docs/advanced-mcp-review.md`**](advanced-mcp-review.md).
- See [**`docs/skills.md`**](skills.md) for all 6 workspace skills (`respond-to-reviewer`, `verify-pr-responses`, `refresh-reviewer-skills`, etc.).
