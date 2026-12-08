# Anchor File-Level & Out-of-Diff Findings to First Available Diff Line

## Intent & Why
Reviewers frequently skip file-level and out-of-diff findings when they are buried inside the top-level review summary (`review_payload_body.md`). Anchoring these findings directly onto the PR diff ensures they are seen in context, while capping each target file's first diff line to at most one aggregated comment prevents line 1 from becoming cluttered.

## Goals, Non-Goals & Anti-Goals
- **Goals:**
  - Surface every file-level and out-of-diff finding as an inline comment on the PR diff whenever right-side diff hunks exist.
  - Keep findings anchored to their own modified file when possible, and separate from PR-wide / unmodified-file findings.
  - Strictly enforce at most **one** relocated comment on any target file's first available diff line.
  - Keep the title of every relocated finding immediately visible while collapsing its body when bundled (and collapsing all non-modified-file findings).
- **Non-Goals:**
  - Changing how normal in-diff inline comments are formatted or posted.
  - Changing database ingestion or synthetic node ID generation.
- **Anti-Goals:**
  - Never post a GitHub ` ```suggestion ` block on a relocated line (which would offer a 1-click patch against the wrong line).
  - Never trigger GitHub HTTP 422 (`Line could not be resolved`) when `diff_text` is missing or has no right-side hunks.

## Constraints
- `parse_diff_right_ranges()` in `src/ufs_chem_pr_review_mcp/models/local_review.py` preserves diff file order (Python `dict` insertion order) and extracts `(start, end)` right-side hunk ranges.
- GitHub REST API requires every inline comment's `(path, line, side="RIGHT")` to lie inside a right-side diff hunk.

## Approaches Considered
1. **Uncollapsed separate inline comments per finding on line 1:** Easy to read, but stacks vertically and makes line 1 busy when multiple findings land on the same file or first PR file.
2. **All relocated comments collapsed individually:** Shorter vertically, but still creates multiple stacked comment threads on the same line.
3. **Max-one aggregated comment per target file's first diff line (Selected):**
   - Keeps each modified file's file-level/out-of-diff findings on that file's first diff line, and groups PR-wide / unmodified-file findings onto the first diff line of the first modified file in the PR diff.
   - Enforces at most **one** relocated comment on any file's first diff line, with each finding's title visible and body collapsed (`<details><summary><b>...</b></summary>...</details>`).

## Design

### Anchor Resolution (in `build_pending_review_payload`)
Given `diff_ranges = parse_diff_right_ranges(diff_text)`:
1. **In-diff findings** (`c.line is not None`, `c.path != "unknown"`, and line/range lies within `diff_ranges[c.path]`): unchanged—posted as individual uncollapsed `GitHubInlineComment`s.
2. **Relocated findings** (file-level `c.line is None`, `c.path == "unknown"`, or `c.line` outside `diff_ranges.get(c.path, [])`):
   - **Modified-file target:** If `c.path` has at least one right-side hunk in `diff_ranges`, anchor to `(c.path, diff_ranges[c.path][0][0])`.
   - **Unmodified-file / PR-wide target:** Otherwise, if *any* file in `diff_ranges` has a right-side hunk, anchor to `(first_file, first_hunk_start)`—the first file with non-empty hunks in `diff_ranges` and its first right-side line.
   - **No-diff fallback:** If `diff_ranges` has no right-side hunks (e.g., `diff_text` is `None`/empty or delete-only PR), fall back to `out_of_diff_notes` in `review_payload_body.md` as before.

### Grouping & Formatting (Max 1 Relocated Comment per Anchor)
- Group all relocated findings by their resolved anchor `(anchor_path, anchor_line)` preserving input order.
- Each `(anchor_path, anchor_line)` emits **exactly one** `GitHubInlineComment` on `side="RIGHT"` with `start_line=None`:
  - Any ` ```suggestion ` fence inside a relocated finding is demoted to a plain ` ``` ` code block so GitHub never offers a 1-click commit on the wrong line.
  - Each finding inside the comment is rendered with its title visible and its contents collapsed via `_format_out_of_diff_note(loc_label, sanitized_text)`:
    ```markdown
    <details>
    <summary><b>[P1 - Major] Finding Title</b> (<code>path/to/file.F90:42</code>)</summary>

    **Location:** `path/to/file.F90:42`

    ...details...

    </details>
    ```
  - When an anchor has multiple findings, separate their `<details>` blocks with `\n\n` and precede the comment with a brief header (`**File-Level & Out-of-Diff Findings**` when all findings belong to `anchor_path`, or `**PR-Wide & Out-of-Diff Findings**` when non-modified-file findings are included).
  - Append the standard `inline_footer` once at the bottom of the aggregated comment.
- **Summary body (`review_payload_body.md`):**
  - Update the pending count line to reflect inline comments vs. any remaining top-level fallback notes (when no diff was available).
  - Omit the `<details><summary><b>File-Level &amp; Out-of-Diff Findings</b>...</summary>` section when `out_of_diff_notes` is empty, keeping the summary body clean; retain it only when the no-diff fallback is triggered.

### Files Touched
- `src/ufs_chem_pr_review_mcp/models/local_review.py`
- `.agents/skills/review-pr/SKILL.md`
- `README.md` (if it documents `File-Level & Out-of-Diff Findings`)
- `tests/test_local_review_models.py`
- `tests/test_mcp_record_tool.py`
