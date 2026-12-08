# Anchor File-Level & Out-of-Diff Findings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Anchor file-level and out-of-diff review findings onto the first available right-side diff line (at most one aggregated comment per target file's first diff line, with each finding's title visible and body collapsed), falling back to `review_payload_body.md` only when no diff hunks exist.

**Architecture:** Extend `build_pending_review_payload` in `src/ufs_chem_pr_review_mcp/models/local_review.py` with small helper functions to (1) resolve the first available right-side diff anchor for a finding, (2) demote ` ```suggestion ` fences on relocated findings, and (3) format and merge relocated findings by `(anchor_path, anchor_line)` into a single collapsed-per-finding `GitHubInlineComment`. Update unit/MCP tests and documentation (`.agents/skills/review-pr/SKILL.md`, `README.md`) to reflect the new behavior.

**Tech Stack:** Python 3.11+, Pydantic v2, pytest, FastMCP.

**Spec:** `docs/superpowers/specs/2026-12-08-anchor-out-of-diff-comments-design.md`

## Global Constraints
- Never post a GitHub ` ```suggestion ` block on a relocated line (must be demoted to a plain ` ``` ` code block).
- Every inline comment's `(path, line, side="RIGHT")` must lie inside a right-side diff hunk from `parse_diff_right_ranges(diff_text)` so GitHub REST API never returns HTTP 422.
- Strictly at most **one** relocated comment on any target file's first available diff line.
- Every relocated finding must have a visible title and collapsed contents (`<details><summary>...</summary>...</details>`).
- Omit the `File-Level & Out-of-Diff Findings` `<details>` block from `review_payload_body.md` when no findings fell back to the top-level summary body.
- Do not change database ingestion, synthetic node IDs, or normal in-diff inline comment formatting.

## Review Focus
1. **Deleted-only or binary file appears first in `diff_text`** (`diff_ranges` has an entry with `[]` before a modified file): anchor resolution must skip empty hunk lists and pick the first file with at least one right-side hunk.
2. **Relocated finding contains a ` ```suggestion ` block** (via `suggested_change` or embedded in `body`): must demote ` ```suggestion ` to ` ``` ` so GitHub never offers a 1-click patch on line 1.
3. **Anchor collision on the first modified PR file**: when the first file in the diff has both its own file-level/out-of-diff finding and a PR-wide (`unknown`) or unmodified-file finding, both must merge into a single comment on `(first_file, first_hunk_start)` with header `**PR-Wide & Out-of-Diff Findings**`.
4. **Relocated finding without a `**[P* - Label] Title**` heading** (e.g., plain free-form body): must still render inside `<details><summary>...</summary>...</details>` so its body is collapsed under a visible location/title summary.
5. **Delete-only PR diff (`diff_text` present, zero right-side hunks across all files)**: must fall back cleanly to `out_of_diff_notes` in `review_payload_body.md` instead of crashing or emitting an invalid inline comment.

---

### Task 1: Anchor and Aggregate Relocated Findings in `build_pending_review_payload`

**Files:**
- Modify: `src/ufs_chem_pr_review_mcp/models/local_review.py:353-378`, `src/ufs_chem_pr_review_mcp/models/local_review.py:563-763`
- Test: `tests/test_local_review_models.py`
- Test: `tests/test_mcp_record_tool.py`

**Interfaces:**
- Consumes: `parse_diff_right_ranges(diff_text: str) -> dict[str, list[tuple[int, int]]]`, `_range_in_hunks(start_line: int, end_line: int, hunks: list[tuple[int, int]]) -> bool`, `GitHubInlineComment`, `GitHubReviewPayload`.
- Produces:
  - `_first_diff_anchor(diff_ranges: dict[str, list[tuple[int, int]]]) -> tuple[str, int] | None`
  - `_demote_suggestion_fences(text: str) -> str`
  - `_format_out_of_diff_note(loc_label: str, rendered_text: str) -> str`
  - Updated `build_pending_review_payload(...) -> GitHubReviewPayload`

- [ ] **Step 1: Write failing tests covering anchoring, max-one aggregation, suggestion demotion, and all Review Focus edge cases**

Add tests in `tests/test_local_review_models.py` (and update existing assertions in `test_parse_review_markdown_and_build_payload`, `test_parse_review_submodule_ci_status_and_payload_rendering`, and `tests/test_mcp_record_tool.py::test_record_review_comments_filters_out_of_diff_hunks`):

```python
def test_build_pending_review_payload_anchors_file_level_and_out_of_diff() -> None:
    diff_text = """diff --git a/deleted.F90 b/deleted.F90
--- a/deleted.F90
+++ /dev/null
@@ -1,3 +0,0 @@
-old
diff --git a/src/first.F90 b/src/first.F90
--- a/src/first.F90
+++ b/src/first.F90
@@ -5,3 +5,4 @@
+integer :: x
diff --git a/src/second.F90 b/src/second.F90
--- a/src/second.F90
+++ b/src/second.F90
@@ -20,2 +20,3 @@
+real :: y
"""
    comments = [
        # Modified file: two relocated findings (1 file-level, 1 out-of-diff with suggestion) -> 1 aggregated comment on src/second.F90:20
        LocalReviewCommentInput(
            path="src/second.F90",
            line=None,
            body="**[P2 - Moderate] File-level header missing**\n\nAdd module doc.",
        ),
        LocalReviewCommentInput(
            path="src/second.F90",
            line=99,
            body="**[P1 - Major] Out-of-hunk bug**\n\nFix allocation.",
            suggested_change="allocate(arr(n), stat=rc)",
        ),
        # Collision on first modified file: own out-of-diff + unmodified file + PR-wide -> 1 aggregated comment on src/first.F90:5
        LocalReviewCommentInput(
            path="src/first.F90",
            line=50,
            body="Plain unheaded note on first file",
        ),
        LocalReviewCommentInput(
            path="src/untouched.F90",
            line=12,
            body="**[P2 - Moderate] Untouched file note**\n\nCheck caller.",
        ),
        LocalReviewCommentInput(
            path="unknown",
            line=None,
            body="**[P3 - Minor] PR-wide note**\n\nUpdate changelog.",
        ),
    ]
    payload = build_pending_review_payload(
        comments, diff_text=diff_text, mcp_commit_hash="abc1234567890"
    )
    assert len(payload.comments) == 2

    by_path = {c.path: c for c in payload.comments}
    assert set(by_path.keys()) == {"src/second.F90", "src/first.F90"}

    sec = by_path["src/second.F90"]
    assert sec.line == 20
    assert sec.start_line is None
    assert sec.body.startswith("**File-Level & Out-of-Diff Findings**")
    assert (
        "<summary><b>[P2 - Moderate] File-level header missing</b> (<code>src/second.F90</code>)</summary>"
        in sec.body
    )
    assert (
        "<summary><b>[P1 - Major] Out-of-hunk bug</b> (<code>src/second.F90:99</code>)</summary>"
        in sec.body
    )
    assert "```suggestion" not in sec.body
    assert "```\nallocate(arr(n), stat=rc)\n```" in sec.body

    fst = by_path["src/first.F90"]
    assert fst.line == 5
    assert fst.start_line is None
    assert fst.body.startswith("**PR-Wide & Out-of-Diff Findings**")
    assert "<details>" in fst.body
    assert "Plain unheaded note on first file" in fst.body
    assert (
        "<summary><b>[P2 - Moderate] Untouched file note</b> (<code>src/untouched.F90:12</code>)</summary>"
        in fst.body
    )
    assert (
        "<summary><b>[P3 - Minor] PR-wide note</b> (<code>General</code>)</summary>"
        in fst.body
    )

    assert payload.body is not None
    assert "File-Level &amp; Out-of-Diff Findings" not in payload.body


def test_build_pending_review_payload_single_relocated_finding_no_extra_header() -> (
    None
):
    diff_text = """diff --git a/src/mod.F90 b/src/mod.F90
--- a/src/mod.F90
+++ b/src/mod.F90
@@ -10,2 +10,3 @@
+integer :: k
"""
    comments = [
        LocalReviewCommentInput(
            path="src/mod.F90",
            line=None,
            body="**[P2 - Moderate] Single file-level note**\n\nBody text.",
        )
    ]
    payload = build_pending_review_payload(
        comments, diff_text=diff_text, mcp_commit_hash="abc1234567890"
    )
    assert len(payload.comments) == 1
    assert payload.comments[0].path == "src/mod.F90"
    assert payload.comments[0].line == 10
    assert not payload.comments[0].body.startswith(
        "**File-Level & Out-of-Diff Findings**"
    )
    assert payload.comments[0].body.startswith(
        "<details>\n<summary><b>[P2 - Moderate] Single file-level note</b>"
    )


def test_build_pending_review_payload_delete_only_diff_falls_back_to_body() -> None:
    diff_text = """diff --git a/old.F90 b/old.F90
--- a/old.F90
+++ /dev/null
@@ -1,3 +0,0 @@
-old
"""
    comments = [
        LocalReviewCommentInput(
            path="old.F90",
            line=None,
            body="**[P2 - Moderate] Deleted file check**\n\nVerify references removed.",
        )
    ]
    payload = build_pending_review_payload(
        comments, diff_text=diff_text, mcp_commit_hash="abc1234567890"
    )
    assert len(payload.comments) == 0
    assert payload.body is not None
    assert (
        "<summary><b>File-Level &amp; Out-of-Diff Findings</b></summary>"
        in payload.body
    )
    assert (
        "<summary><b>[P2 - Moderate] Deleted file check</b> (<code>old.F90</code>)</summary>"
        in payload.body
    )
```

Also update existing test expectations where `diff_text` is provided or where `out_of_diff_notes` is empty:
- In `tests/test_local_review_models.py::test_parse_review_markdown_and_build_payload`:
  - With `diff_text`, the `unknown` finding (`findings[1]`) and `src/mod.cpp:100-105` finding both anchor to `("src/mod.cpp", 10)` as 1 aggregated inline comment (total `len(payload_with_diff.comments) == 3`), and `payload_with_diff.body` does not contain `File-Level &amp; Out-of-Diff Findings`.
- In `tests/test_local_review_models.py::test_parse_review_submodule_ci_status_and_payload_rendering`:
  - `payload_no_sub` has 0 out-of-diff findings -> assert `"File-Level &amp; Out-of-Diff Findings" not in payload_no_sub.body`.
- In `tests/test_mcp_record_tool.py::test_record_review_comments_filters_out_of_diff_hunks`:
  - Both findings become inline comments (`len(payload_json["comments"]) == 2`): in-hunk on line 15, out-of-hunk anchored to `src/core.cpp` line 10 with `<details>` and `<summary><b>[P2 - Moderate] Out-of-Hunk Finding</b> (<code>src/core.cpp:250</code>)</summary>`.
  - `body_md` does not contain `File-Level &amp; Out-of-Diff Findings`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_local_review_models.py tests/test_mcp_record_tool.py -v`
Expected: FAIL on the new and updated assertions.

- [ ] **Step 3: Implement helper functions and anchor aggregation in `src/ufs_chem_pr_review_mcp/models/local_review.py`**

Implement:
1. `_first_diff_anchor(diff_ranges: dict[str, list[tuple[int, int]]]) -> tuple[str, int] | None`: iterate `diff_ranges.items()` in insertion order and return `(path, hunks[0][0])` for the first entry with non-empty `hunks`, else `None`.
2. `_demote_suggestion_fences(text: str) -> str`: replace opening ```` ```suggestion ```` fences (case-insensitive, at line start) with ```` ``` ````.
3. Update `_format_out_of_diff_note(loc_label: str, rendered_text: str) -> str`:
   - Keep the existing `[P*]` heading branch (`<details>\n<summary><b>{heading_html}</b> ({loc_html})</summary>\n\n**Location:** `{loc_label}`\n\n{rest}\n\n</details>`).
   - For non-`[P*]` bodies, wrap in `<details>\n<summary><b><code>{html.escape(loc_label)}</code></b></summary>\n\n{rendered_text}\n\n</details>` (using `<b>General</b>` when `loc_label == "General"`), so every relocated finding has a visible title and collapsed body.
4. Update `build_pending_review_payload(...)`:
   - Compute `fallback_anchor = _first_diff_anchor(diff_ranges)` and `has_diff_filter = fallback_anchor is not None`.
   - Maintain `relocated_by_anchor: dict[tuple[str, int], list[tuple[str, str, bool]]]` storing `(formatted_note, source_path, is_pr_wide_or_unmodified)` in insertion order.
   - For any finding that is file-level (`c.line is None`), `c.path == "unknown"`, or fails `_range_in_hunks` when `has_diff_filter` is True:
     - Determine `loc_label` (`c.path` / `"General"` / `f"{c.path}:{s_line}-{c.line}"` / `f"{c.path}:{c.line}"`).
     - Sanitize `rendered_text` with `_demote_suggestion_fences(rendered_text)` and format with `_format_out_of_diff_note(loc_label, sanitized_text)`.
     - If `has_diff_filter`:
       - If `c.path != "unknown"` and `diff_ranges.get(c.path)`: anchor = `(c.path, diff_ranges[c.path][0][0])`, `is_external = False`.
       - Else: anchor = `fallback_anchor`, `is_external = True`.
       - Append to `relocated_by_anchor[anchor]`.
     - Else (no diff hunks available): append to `out_of_diff_notes`.
   - After the loop, emit **one** `GitHubInlineComment(path=anchor_path, line=anchor_line, side="RIGHT", body=...)` per entry in `relocated_by_anchor`:
     - If `len(entries) > 1`: prepend `**PR-Wide & Out-of-Diff Findings**\n\n` if any entry has `is_external=True`, else `**File-Level & Out-of-Diff Findings**\n\n`, and join notes with `\n\n`.
     - If `len(entries) == 1`: use the single formatted `<details>` note directly.
     - Append `inline_footer` once (unless `"ufs-chem-pr-review-mcp"` is already present).
   - In `summary_parts`, only append the `<details><summary><b>File-Level &amp; Out-of-Diff Findings</b></summary>...</details>` section when `out_of_diff_notes` is non-empty.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_local_review_models.py tests/test_mcp_record_tool.py -v`
Expected: PASS (all tests green).

- [ ] **Step 5: Commit Task 1**

```bash
git add docs/superpowers/specs/2026-12-08-anchor-out-of-diff-comments-design.md docs/superpowers/plans/2026-12-08-anchor-out-of-diff-comments.md src/ufs_chem_pr_review_mcp/models/local_review.py tests/test_local_review_models.py tests/test_mcp_record_tool.py
git commit -m "feat: anchor file-level and out-of-diff findings to first diff line"
```

---

### Task 2: Update Review Skill and README Documentation

**Files:**
- Modify: `.agents/skills/review-pr/SKILL.md:299-371`
- Modify: `README.md:248-255`

**Interfaces:**
- Consumes: Final behavior of `build_pending_review_payload` from Task 1.
- Produces: Accurate skill and README documentation describing first-diff-line anchoring, max-one comment per anchor, collapsed `<details>` formatting, and no-diff fallback.

- [ ] **Step 1: Update `.agents/skills/review-pr/SKILL.md` (lines 299-371)**

Update the Phase 7 and Phase 8 descriptions of `review_payload.json` and `review_payload_body.md`:
- State that when `diff_text` is provided, file-level and out-of-diff findings are anchored to the first available right-side diff line of their modified file (or the first modified file in the PR diff for PR-wide/unmodified-file findings), aggregated into at most one inline comment per anchor line with visible titles and collapsed `<details>` bodies (and ` ```suggestion ` fences demoted to plain code blocks).
- State that `File-Level & Out-of-Diff Findings` in `review_payload_body.md` is only included as a fallback when no right-side diff hunks are available, and omitted otherwise.

- [ ] **Step 2: Update `README.md` (line 250)**

Update the note describing `diff_text` handling in `record_review_comments` / `build_pending_review_payload` to match the new inline-anchoring behavior and no-diff fallback.

- [ ] **Step 3: Run full test suite and linters to verify everything passes**

Run: `uv run pytest -v`
Expected: All tests pass with 0 failures.

- [ ] **Step 4: Commit Task 2**

```bash
git add .agents/skills/review-pr/SKILL.md README.md
git commit -m "docs: document first-diff-line anchoring for file-level and out-of-diff findings"
```
