"""Unit tests for local review comments models and markdown parser."""

import pytest
from pydantic import ValidationError

from ufs_chem_pr_review_mcp.models.common import ReviewCategory, SupportedLanguage
from ufs_chem_pr_review_mcp.models.local_review import (
    FindingSeverity,
    LocalReviewCommentInput,
    ReconciliationStats,
    RecordedCommentSummary,
    RecordReviewCommentsInput,
    RecordReviewCommentsResponse,
    build_pending_review_payload,
    generate_synthetic_node_id,
    get_mcp_server_commit_hash,
    parse_diff_right_ranges,
    parse_review_executive_summary,
    parse_review_haiku,
    parse_review_markdown_findings,
    parse_review_model_attribution,
    parse_review_overview,
    parse_review_submodule_ci_status,
    validate_model_name,
)


def test_finding_severity_properties() -> None:
    assert FindingSeverity.P0_BLOCKER.label == "Blocker"
    assert FindingSeverity.P0_BLOCKER.default_criticality == 5

    assert FindingSeverity.P1_MAJOR.label == "Major"
    assert FindingSeverity.P1_MAJOR.default_criticality == 4

    assert FindingSeverity.P2_MODERATE.label == "Moderate"
    assert FindingSeverity.P2_MODERATE.default_criticality == 3

    assert FindingSeverity.P3_MINOR.label == "Minor"
    assert FindingSeverity.P3_MINOR.default_criticality == 1


def test_local_review_comment_input_defaults() -> None:
    c = LocalReviewCommentInput(
        path="chem/rates.F90",
        line=42,
        body="Missing molecular weight factor in rate expression",
    )
    assert c.path == "chem/rates.F90"
    assert c.line == 42
    assert c.category == ReviewCategory.CORRECTNESS
    assert c.severity == FindingSeverity.P2_MODERATE
    assert c.criticality is None
    assert c.resolved_criticality() == 3
    assert c.author_login == "antigravity-review"


def test_local_review_comment_input_explicit_criticality() -> None:
    c = LocalReviewCommentInput(
        path="chem/rates.F90",
        line=42,
        body="Missing molecular weight factor",
        severity=FindingSeverity.P0_BLOCKER,
        criticality=5,
    )
    assert c.resolved_criticality() == 5


def test_record_review_comments_input_validation() -> None:
    # Missing repo and pr_url
    with pytest.raises(
        ValidationError, match="Must provide either pr_url or both repo and pr_number"
    ):
        RecordReviewCommentsInput(
            comments=[LocalReviewCommentInput(path="a.F90", body="issue")]
        )

    # Missing comment source
    with pytest.raises(
        ValidationError,
        match="Must provide at least one of: comments, review_file_path, or markdown_text",
    ):
        RecordReviewCommentsInput(repo="owner/repo", pr_number=1)

    # Valid with pr_url and comments
    inp = RecordReviewCommentsInput(
        pr_url="https://github.com/ufs-community/CATChem/pull/123",
        comments=[LocalReviewCommentInput(path="a.F90", body="issue")],
    )
    assert inp.pr_url == "https://github.com/ufs-community/CATChem/pull/123"
    assert len(inp.comments) == 1

    # Valid with repo, pr_number, and review_file_path
    inp2 = RecordReviewCommentsInput(
        repo="ufs-community/CATChem",
        pr_number=123,
        review_file_path="reviews/pr-123.md",
    )
    assert inp2.repo == "ufs-community/CATChem"
    assert inp2.pr_number == 123


def test_recorded_comment_summary_and_response() -> None:
    summary = RecordedCommentSummary(
        comment_node_id="local-review:owner/repo#123:a.F90:10:abcdef123456",
        path="a.F90",
        line=10,
        category=ReviewCategory.CHEMISTRY_PHYSICS,
        severity=FindingSeverity.P0_BLOCKER,
        priority_label="Blocker",
        criticality=5,
        status="inserted",
    )
    assert summary.priority_label == "Blocker"
    assert summary.criticality == 5

    resp = RecordReviewCommentsResponse(
        repo="owner/repo",
        pr_number=123,
        total_received=1,
        inserted_count=1,
        updated_count=0,
        db_path="data/ufs_chem_reviews.sqlite3",
        recorded_comments=[summary],
    )
    assert resp.total_received == 1
    assert resp.inserted_count == 1
    assert resp.recorded_comments[0].comment_node_id.startswith("local-review:")


def test_reconciliation_stats() -> None:
    stats = ReconciliationStats(
        repo="owner/repo",
        pr_number=123,
        local_comments_found=3,
        reconciled_count=2,
        retained_local_count=1,
    )
    assert stats.local_comments_found == 3
    assert stats.reconciled_count == 2
    assert stats.retained_local_count == 1


def test_generate_synthetic_node_id() -> None:
    id1 = generate_synthetic_node_id(
        repo_name="ufs-community/CATChem",
        pr_number=123,
        path="chem/rates.F90",
        line=42,
        category="chemistry_physics",
        body="Missing factor",
    )
    # Identical parameters yield identical ID
    id2 = generate_synthetic_node_id(
        repo_name="ufs-community/CATChem",
        pr_number=123,
        path="chem/rates.F90",
        line=42,
        category="chemistry_physics",
        body="Missing factor",
    )
    assert id1 == id2
    assert id1.startswith("local-review:ufs-community/CATChem#123:chem/rates.F90:42:")

    # Different body yields distinct ID
    id3 = generate_synthetic_node_id(
        repo_name="ufs-community/CATChem",
        pr_number=123,
        path="chem/rates.F90",
        line=42,
        category="chemistry_physics",
        body="Different issue",
    )
    assert id1 != id3

    # None line uses '0'
    id_no_line = generate_synthetic_node_id(
        repo_name="ufs-community/CATChem",
        pr_number=123,
        path="chem/rates.F90",
        line=None,
        category="chemistry_physics",
        body="Different issue",
    )
    assert ":0:" in id_no_line


def test_parse_review_markdown_findings() -> None:
    sample_report = """# Pull Request Review: [ufs-community/CATChem#123]

## 4. Prioritized Action Items
- [ ] **[P0]** Numerical Instability in Rates — [chem/rates.F90:42](file:///chem/rates.F90#L42)
- [ ] **[P1]** Unchecked allocate status — [chem/driver.F90:110](file:///chem/driver.F90#L110)
- [ ] **[P2]** Ponytail Dead Code — [chem/utils.F90:15](file:///chem/utils.F90#L15)
- [ ] **[P3]** Typo in comment — [chem/init.F90:5](file:///chem/init.F90#L5)

## 5. Detailed Findings & Machine-Applicable Suggestions

### [P0] Numerical Instability in Rates
- **Location**: [chem/rates.F90:42](file:///path/to/chem/rates.F90#L42)
- **Problem**: Missing molecular weight scaling factor in chemistry photolysis rate.
- **Rationale**: Atmospheric chemistry conservation requires scaling.
- **1-Click Suggestion**:
```suggestion
rate = 1.0_rk * temp * mw_scale
```

### [P1] Missing Allocation Status Check
- **Location**: [chem/driver.F90:110](file:///path/to/chem/driver.F90#L110)
- **Problem**: Memory allocation without stat=rc or errmsg.
- **Rationale**: NOAA OMD standards require allocate checks.

### [P2] Ponytail Over-Engineering: Delete Redundant Wrapper
- **Location**: [chem/utils.F90:15](file:///path/to/chem/utils.F90#L15)
- **Problem**: Wrapper function with single caller.
- **Rationale**: YAGNI simplification.

### [P3] Typo in initialization log
- **Location**: [chem/init.F90:5](file:///path/to/chem/init.F90#L5)
- **Problem**: Misleading log message.
"""

    findings = parse_review_markdown_findings(sample_report)
    assert len(findings) == 4

    p0 = findings[0]
    assert p0.severity == FindingSeverity.P0_BLOCKER
    assert p0.path == "chem/rates.F90"
    assert p0.line == 42
    assert p0.category == ReviewCategory.CHEMISTRY_PHYSICS
    assert p0.language == SupportedLanguage.FORTRAN
    assert p0.suggested_change == "rate = 1.0_rk * temp * mw_scale"
    assert "**[P0 - Blocker] Numerical Instability in Rates**" in p0.body

    p1 = findings[1]
    assert p1.severity == FindingSeverity.P1_MAJOR
    assert p1.path == "chem/driver.F90"
    assert p1.line == 110
    assert p1.category == ReviewCategory.CORRECTNESS
    assert "**[P1 - Major]" in p1.body

    p2 = findings[2]
    assert p2.severity == FindingSeverity.P2_MODERATE
    assert p2.path == "chem/utils.F90"
    assert p2.line == 15
    assert p2.category == ReviewCategory.OVERENGINEERING
    assert "**[P2 - Moderate]" in p2.body

    p3 = findings[3]
    assert p3.severity == FindingSeverity.P3_MINOR
    assert p3.path == "chem/init.F90"
    assert p3.line == 5
    assert (
        p3.category == ReviewCategory.STYLE_DOCS
        or p3.category == ReviewCategory.CORRECTNESS
    )
    assert "**[P3 - Minor]" in p3.body


def test_parse_review_markdown_additional_branches() -> None:
    # Test path with leading slash, ESMF_NUOPC category, and fallback category
    report = """### [P1] NUOPC FieldBundle State Leaking
- **Location**: [/nuopc/cap.F90:80](file:///nuopc/cap.F90#L80)
- **Problem**: State object not cleanly finalized across grid timesteps.
- **Rationale**: ESMF NUOPC compliance.

### [P3] Generic Observation
- **Location**: [notes.txt:1](file:///notes.txt#L1)
- **Problem**: Uncategorized note without known domain triggers.
- **Rationale**: General remark.
"""
    findings = parse_review_markdown_findings(report)
    assert len(findings) == 2
    assert findings[0].path == "nuopc/cap.F90"
    assert findings[0].category == ReviewCategory.ESMF_NUOPC
    assert findings[1].category == ReviewCategory.CORRECTNESS


def test_parse_review_markdown_ranges_and_build_pending_payload() -> None:
    report = """### [P0] Range Finding With Recommended Post Location
- **Location**: `src/mod.cpp:10-30`
- **Recommended Post Location**: `src/mod.cpp:12-18`
- **Tag**: `[memory-safety]`

**[P0]: Range issue**

Fix this range.
```suggestion
int x = 0;
```
---

### [P2] Unanchored General Finding
No location bullet here.
"""
    findings = parse_review_markdown_findings(report)
    assert len(findings) == 2
    assert findings[0].path == "src/mod.cpp"
    assert findings[0].start_line == 12
    assert findings[0].line == 18
    assert "- **Recommended Post Location**:" not in findings[0].body
    assert not findings[0].body.endswith("---")
    assert findings[1].path == "unknown"
    assert findings[1].line is None

    # Test build_pending_review_payload without diff_text
    payload_no_diff = build_pending_review_payload(
        findings, commit_id="abc1234", model_name="Gemini 2.5 Pro"
    )
    raw_no_diff = payload_no_diff.to_gh_api_json()
    assert '"event"' not in raw_no_diff
    assert len(payload_no_diff.comments) == 1
    assert payload_no_diff.comments[0].start_line == 12
    assert payload_no_diff.comments[0].line == 18
    assert payload_no_diff.body is not None
    assert (
        "<details>\n<summary><b>File-Level &amp; Out-of-Diff Findings</b></summary>"
        in payload_no_diff.body
    )
    assert "### File-Level & Out-of-Diff Findings" not in payload_no_diff.body

    # Test build_pending_review_payload with diff_text filtering
    diff_text = """diff --git a/src/mod.cpp b/src/mod.cpp
--- a/src/mod.cpp
+++ b/src/mod.cpp
@@ -10,10 +10,12 @@
+int a = 1;
diff --git a/src/other.cpp b/src/other.cpp
--- a/src/other.cpp
+++ b/src/other.cpp
@@ -50 +50 @@
+int b = 2;
"""
    ranges = parse_diff_right_ranges(diff_text)
    assert ranges["src/mod.cpp"] == [(10, 21)]
    assert ranges["src/other.cpp"] == [(50, 50)]

    extra_comments = [
        *findings,
        # Partial range outside hunk start, but end line inside hunk and no suggestion -> attaches to end line
        LocalReviewCommentInput(
            path="src/mod.cpp",
            start_line=2,
            line=15,
            body="End line is in hunk",
        ),
        # Outside diff hunk completely -> goes to out_of_diff_notes
        LocalReviewCommentInput(
            path="src/mod.cpp",
            start_line=100,
            line=105,
            body="Outside diff hunk",
        ),
    ]
    payload_with_diff = build_pending_review_payload(
        extra_comments, diff_text=diff_text, model_name="Gemini 2.5 Pro"
    )
    assert len(payload_with_diff.comments) == 3
    assert payload_with_diff.comments[0].start_line == 12
    assert payload_with_diff.comments[0].line == 18
    assert payload_with_diff.comments[1].start_line is None
    assert payload_with_diff.comments[1].line == 15
    relocated = payload_with_diff.comments[2]
    assert relocated.path == "src/mod.cpp"
    assert relocated.line == 10
    assert relocated.start_line is None
    assert (
        "`src/mod.cpp:100-105`" in relocated.body
        or "<code>src/mod.cpp:100-105</code>" in relocated.body
    )
    assert payload_with_diff.body is not None
    assert "File-Level &amp; Out-of-Diff Findings" not in payload_with_diff.body


def test_get_mcp_server_commit_hash_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    def mock_run_nonzero(
        *args: object, **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["git"], returncode=1, stdout="", stderr="err"
        )

    monkeypatch.setattr(subprocess, "run", mock_run_nonzero)
    assert get_mcp_server_commit_hash() == "unknown"

    def mock_run_error(
        *args: object, **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        raise OSError("git not found")

    monkeypatch.setattr(subprocess, "run", mock_run_error)
    assert get_mcp_server_commit_hash() == "unknown"


def test_build_pending_review_payload_links_commit_hash() -> None:
    sha = "ef332888632dd4d4afa20891a1319da37bfedf0f"
    payload = build_pending_review_payload(
        [LocalReviewCommentInput(path="a.F90", line=1, body="issue")],
        mcp_commit_hash=sha,
        model_name="Gemini 2.5 Pro",
    )
    assert payload.body is not None
    assert (
        f"Machine-generated comments by [ufs-chem-pr-review-mcp](https://github.com/benkozi/ufs-chem-pr-review-mcp) @ [{sha[:8]}](https://github.com/benkozi/ufs-chem-pr-review-mcp/commit/{sha})"
        in payload.body
    )
    assert (
        f"*Note: this comment generated by [ufs-chem-pr-review-mcp](https://github.com/benkozi/ufs-chem-pr-review-mcp) @ [{sha[:8]}](https://github.com/benkozi/ufs-chem-pr-review-mcp/commit/{sha})*"
        in payload.comments[0].body
    )

    unknown_payload = build_pending_review_payload(
        [LocalReviewCommentInput(path="a.F90", line=1, body="issue")],
        mcp_commit_hash="unknown",
        model_name="Gemini 2.5 Pro",
    )
    assert unknown_payload.body is not None
    assert (
        "Machine-generated comments by [ufs-chem-pr-review-mcp](https://github.com/benkozi/ufs-chem-pr-review-mcp) @ unknown"
        in unknown_payload.body
    )
    assert (
        "*Note: this comment generated by [ufs-chem-pr-review-mcp](https://github.com/benkozi/ufs-chem-pr-review-mcp) @ unknown*"
        in unknown_payload.comments[0].body
    )


def test_build_pending_review_payload_includes_model_and_vendor() -> None:
    sha = "ef332888632dd4d4afa20891a1319da37bfedf0f"
    payload = build_pending_review_payload(
        [LocalReviewCommentInput(path="a.F90", line=1, body="issue")],
        mcp_commit_hash=sha,
        model_vendor="Google DeepMind",
        model_name="Gemini 2.5 Pro",
        thinking_effort="Medium",
        executive_summary=[
            "**Verdict**: REQUEST CHANGES",
            "**Findings**: 2 Majors (P1), 2 Moderates (P2), 2 Nits (P3)",
            "**Key Bug**: Bicubic selective geometry discovery uses k=16 instead of 64 wet cells",
            "**CI Gating**: Distributed MPI tests lack CTest LABELS",
            "**Ponytail**: ~76 lines removable across unit test harnesses",
            "**Extra Bullet 6**: Should be truncated to max 5 bullets",
        ],
    )
    assert payload.body is not None
    assert (
        "*SI Model & Vendor: Google DeepMind / Gemini 2.5 Pro (Thinking Effort: Medium)*"
        in payload.body
    )
    assert "*\n*SI Model & Vendor:" in payload.body
    assert (
        "*SI Model & Vendor: Google DeepMind / Gemini 2.5 Pro (Thinking Effort: Medium)*\n"
        "*Pending code review (1 inline diff comment(s), 0 file/out-of-diff finding(s)).*"
        in payload.body
    )
    assert "<br>" not in payload.body
    assert "<details>\n<summary><b>Overview</b></summary>" in payload.body
    assert "### Overview" not in payload.body
    assert "### Executive Summary" not in payload.body
    assert "#### Overview" not in payload.body
    assert "- **Verdict**: REQUEST CHANGES" in payload.body
    assert (
        "- **Ponytail**: ~76 lines removable across unit test harnesses" in payload.body
    )
    assert "Extra Bullet 6" not in payload.body

    md = (
        "## 1. Executive Summary & Verdict\n"
        "- **Verdict**: REQUEST CHANGES\n"
        "- **Target Repo & PR**: [NOAA-EMC/HELM#39](https://github.com/NOAA-EMC/HELM/pull/39)\n"
        "- **Pinned Revision**: `c3f9e75..dbe8592` (120 changed files)\n"
        "- **SI Model & Vendor**: Google DeepMind / Gemini 2.5 Pro (Thinking Effort: Medium)\n"
        "- **Lines Removable (Ponytail)**: ~76 lines\n"
        "- **Findings Summary**: 0 P0, 2 P1, 2 P2, 2 P3\n"
        "- **High-Level Takeaway**: Core kernels are solid; fix bicubic discovery and Dask serialization.\n"
        "## 2. Existing PR Review Discussions\n"
    )
    assert (
        parse_review_model_attribution(md)
        == "Google DeepMind / Gemini 2.5 Pro (Thinking Effort: Medium)"
    )
    extracted_bullets = parse_review_executive_summary(md)
    assert len(extracted_bullets) == 5
    assert extracted_bullets[0] == "**Verdict**: REQUEST CHANGES"


def test_parse_review_executive_summary_edge_cases() -> None:
    assert parse_review_executive_summary("No executive summary section here.") == []

    md = (
        "## 1. Executive Summary & Verdict\n"
        "\n"
        "Introductory prose line to skip.\n"
        "- **Change Groups Reviewed**:\n"
        "  - Group A: Core kernels\n"
        "  - Group B: Tests\n"
        "- **Key Risks**:\n"
        "  - Risk 1\n"
        "  * Risk 2\n"
        "- **Overview** summary\n"
        "  continued on next indented line.\n"
        "## 2. Next Section\n"
    )
    bullets = parse_review_executive_summary(md)
    assert bullets == [
        "**Key Risks**: Risk 1; Risk 2",
        "**Overview** summary continued on next indented line.",
    ]


def test_build_pending_review_payload_model_attribution_and_string_summary() -> None:
    sha = "ef332888632dd4d4afa20891a1319da37bfedf0f"
    comment = [LocalReviewCommentInput(path="a.F90", line=1, body="issue")]

    # model_name only + string executive_summary with heading and bullet prefixes
    p_name = build_pending_review_payload(
        comment,
        mcp_commit_hash=sha,
        model_name="Gemini 2.5 Pro",
        executive_summary="# Ignored Heading\n- First bullet\n* Second bullet\n",
    )
    assert p_name.body is not None
    assert "*SI Model & Vendor: Gemini 2.5 Pro*\n*Pending code review" in p_name.body
    assert "<br>" not in p_name.body
    assert "- First bullet\n- Second bullet" in p_name.body

    # model_name + thinking_effort without model_vendor
    p_effort = build_pending_review_payload(
        comment,
        mcp_commit_hash=sha,
        model_name="Gemini 2.5 Pro",
        thinking_effort="High",
    )
    assert p_effort.body is not None
    assert (
        "*SI Model & Vendor: Gemini 2.5 Pro (Thinking Effort: High)*\n*Pending code review"
        in p_effort.body
    )
    assert "<br>" not in p_effort.body


@pytest.mark.parametrize(
    "valid_name",
    [
        "Gemini 2.5 Pro",
        "Gemini 4 Neon",
        "Google / Gemini 4 Neon (Thinking Effort: Medium)",
        "Google DeepMind / Gemini 2.5 Pro (Thinking Effort: High)",
        "Claude Opus 4.6",
        "GPT-5.4",
    ],
)
def test_validate_model_name_accepts_specific_names(valid_name: str) -> None:
    assert validate_model_name(valid_name) == valid_name


@pytest.mark.parametrize("empty_name", [None, "", "   "])
def test_validate_model_name_rejects_empty_or_none(empty_name: str | None) -> None:
    with pytest.raises(ValueError, match="required and cannot be empty"):
        validate_model_name(empty_name)


@pytest.mark.parametrize(
    "generic_name",
    [
        "Gemini",
        "Google Gemini",
        "Google DeepMind Gemini",
        "Google / Gemini (Thinking Effort: Medium)",
        "Google DeepMind / Gemini (Thinking Effort: High)",
        "Claude",
        "Anthropic / Claude",
        "OpenAI GPT",
        "Unknown",
        "(Thinking Effort: Medium)",
        "/",
    ],
)
def test_validate_model_name_rejects_generic_names(generic_name: str) -> None:
    with pytest.raises(ValueError, match="too generic"):
        validate_model_name(generic_name)

    with pytest.raises(ValueError, match="too generic"):
        build_pending_review_payload(
            [LocalReviewCommentInput(path="a.F90", line=1, body="issue")],
            mcp_commit_hash="ef332888632dd4d4afa20891a1319da37bfedf0f",
            model_vendor="Google",
            model_name=generic_name,
        )


def test_parse_review_submodule_ci_status_and_payload_rendering() -> None:
    assert parse_review_submodule_ci_status("No submodule section here.") is None
    assert (
        parse_review_submodule_ci_status(
            "### Updated Submodule CI Status\nNo updated submodules in this PR.\n## 4. Next\n"
        )
        is None
    )

    md = (
        "## 3. GitHub Actions CI Checks & Test Coverage/Gating Analysis\n"
        "- **False Confidence / Gating Explanation**: None.\n\n"
        "### Updated Submodule CI Status\n"
        "| Submodule (Depth) | Repo | Hash Update | CI Running? | CI Status Summary |\n"
        "| :--- | :--- | :--- | :--- | :--- |\n"
        "| `src/cece` (L1) | `ufs-community/CECE` | `1a2b3c4..9f8e7d6` | Yes (`2` running) | `RUNNING` — 2 in progress, 3 passed |\n\n"
        "## 4. Prioritized Action Items\n"
    )
    extracted = parse_review_submodule_ci_status(md)
    assert extracted is not None
    assert "`src/cece` (L1)" in extracted
    assert "Prioritized Action Items" not in extracted

    payload = build_pending_review_payload(
        [LocalReviewCommentInput(path="a.F90", line=1, body="issue")],
        mcp_commit_hash="ef332888632dd4d4afa20891a1319da37bfedf0f",
        model_name="Gemini 2.5 Pro",
        executive_summary=["**Verdict**: COMMENT"],
        submodule_ci_report=f"### Updated Submodule CI Status\n\n{extracted}",
    )
    assert payload.body is not None
    assert "### Updated Submodule CI Status" not in payload.body
    assert (
        "<details>\n<summary><b>Updated Submodule CI Status</b></summary>"
        in payload.body
    )
    assert "`ufs-community/CECE`" in payload.body
    assert "</details>" in payload.body
    assert payload.body.index(
        "<summary><b>Overview</b></summary>"
    ) < payload.body.index("<summary><b>Updated Submodule CI Status</b></summary>")

    payload_no_sub = build_pending_review_payload(
        [LocalReviewCommentInput(path="a.F90", line=1, body="issue")],
        mcp_commit_hash="ef332888632dd4d4afa20891a1319da37bfedf0f",
        model_name="Gemini 2.5 Pro",
        executive_summary=["**Verdict**: COMMENT"],
    )
    assert payload_no_sub.body is not None
    assert "### Updated Submodule CI Status" not in payload_no_sub.body
    assert "### File-Level & Out-of-Diff Findings" not in payload_no_sub.body
    assert (
        "<details>\n"
        "<summary><b>Updated Submodule CI Status</b> (No submodules present or updated)</summary>\n\n"
        "No submodules present or updated.\n\n"
        "</details>"
    ) in payload_no_sub.body
    assert "File-Level &amp; Out-of-Diff Findings" not in payload_no_sub.body


def test_parse_review_overview_and_non_bullet_payload_rendering() -> None:
    assert parse_review_overview("No executive summary section here.") is None
    assert (
        parse_review_overview("## 1. Executive Summary & Verdict\n- **Verdict**: OK\n")
        is None
    )

    md = (
        "## 1. Executive Summary & Verdict\n\n"
        "### Overview\n"
        "This PR simplifies CI checks cleanly and removes 146 lines of shell code.\n\n"
        "- **Verdict**: REQUEST CHANGES\n"
        "## 2. Next Section\n"
    )
    overview = parse_review_overview(md)
    assert (
        overview
        == "This PR simplifies CI checks cleanly and removes 146 lines of shell code."
    )

    payload = build_pending_review_payload(
        [LocalReviewCommentInput(path="a.F90", line=1, body="issue")],
        mcp_commit_hash="ef332888632dd4d4afa20891a1319da37bfedf0f",
        model_name="Gemini 2.5 Pro",
        overview="- **Overview**: This PR simplifies CI checks cleanly.",
        executive_summary=["**Verdict**: REQUEST CHANGES"],
    )
    assert payload.body is not None
    assert (
        "<details>\n"
        "<summary><b>Overview</b></summary>\n\n"
        "This PR simplifies CI checks cleanly.\n\n"
        "- **Verdict**: REQUEST CHANGES\n\n"
        "</details>"
    ) in payload.body
    assert "### Overview" not in payload.body
    assert "### Executive Summary" not in payload.body
    assert "#### Overview" not in payload.body
    assert "- This PR simplifies CI checks cleanly." not in payload.body


def test_parse_review_haiku_and_rendering_above_overview() -> None:
    assert parse_review_haiku("No executive summary section here.") is None
    assert (
        parse_review_haiku("## 1. Executive Summary & Verdict\n### Overview\nHi.\n")
        is None
    )

    md = (
        "## 1. Executive Summary & Verdict\n\n"
        "### Haiku\n"
        "> *Ocean winds arise,*\n"
        "> *Sulfur drifts into the sky,*\n"
        "> *Clean flux meets the sea.*\n\n"
        "### Overview\n"
        "This PR adds GOCART DMS emissions cleanly.\n\n"
        "- **Verdict**: REQUEST CHANGES\n"
        "## 2. Next Section\n"
    )
    haiku = parse_review_haiku(md)
    assert haiku == (
        "> *Ocean winds arise,*\n"
        "> *Sulfur drifts into the sky,*\n"
        "> *Clean flux meets the sea.*"
    )
    assert parse_review_overview(md) == "This PR adds GOCART DMS emissions cleanly."

    payload = build_pending_review_payload(
        [LocalReviewCommentInput(path="a.F90", line=1, body="issue")],
        mcp_commit_hash="ef332888632dd4d4afa20891a1319da37bfedf0f",
        model_name="Gemini 2.5 Pro",
        haiku="Ocean winds arise,\nSulfur drifts into the sky,\nClean flux meets the sea.",
        overview="This PR adds GOCART DMS emissions cleanly.",
        executive_summary=["**Verdict**: REQUEST CHANGES"],
    )
    assert payload.body is not None
    expected_haiku = (
        "> *Ocean winds arise,*\n"
        "> *Sulfur drifts into the sky,*\n"
        "> *Clean flux meets the sea.*"
    )
    assert expected_haiku in payload.body
    assert payload.body.index(expected_haiku) < payload.body.index(
        "<details>\n<summary><b>Overview</b></summary>"
    )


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
        comments,
        diff_text=diff_text,
        mcp_commit_hash="abc1234567890",
        model_name="Gemini 2.5 Pro",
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
        comments,
        diff_text=diff_text,
        mcp_commit_hash="abc1234567890",
        model_name="Gemini 2.5 Pro",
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
        ),
        LocalReviewCommentInput(
            path="old.F90",
            line=2,
            body="**[P1 - Major] Deleted line check**\n\nVerify callers updated.",
        ),
    ]
    payload = build_pending_review_payload(
        comments,
        diff_text=diff_text,
        mcp_commit_hash="abc1234567890",
        model_name="Gemini 2.5 Pro",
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
    assert (
        "<summary><b>[P1 - Major] Deleted line check</b> (<code>old.F90:2</code>)</summary>"
        in payload.body
    )


def test_build_pending_review_payload_demotes_four_backtick_suggestion_in_body() -> (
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
            line=99,
            body=(
                "**[P1 - Major] Out-of-hunk four-backtick suggestion**\n\n"
                "Fix this:\n\n"
                "````suggestion\n"
                "integer :: k = 0\n"
                "````"
            ),
        )
    ]
    payload = build_pending_review_payload(
        comments,
        diff_text=diff_text,
        mcp_commit_hash="abc1234567890",
        model_name="Gemini 2.5 Pro",
    )
    assert len(payload.comments) == 1
    assert "````suggestion" not in payload.comments[0].body
    assert "````\ninteger :: k = 0\n````" in payload.comments[0].body


def test_parse_and_render_friendly_summary_with_detail_collapse() -> None:
    report = """### [P1] `_find_regression_log` ignores `-w` weekly log
- **Location**: `src/evaluate.py:10-15`
- **Recommended Post Location**: Inline on `src/evaluate.py` (lines `10-15`)
- **Tag**: `[correctness / bug]`
- **Summary**: When `skip_baseline` (`-w`) is enabled, `rt.sh` writes to `RegressionTests_weekly_<machine>.log` instead of `RegressionTests_<machine>.log`. Right now `_find_regression_log` checks the non-weekly name first, so it can read a stale log. Passing `skip_baseline` into `_find_regression_log` fixes this cleanly. Fourth sentence should be truncated.

**Correctness: `skip_baseline` reads wrong log**

Detailed technical rationale here.

**Suggested fix:** Pass `skip_baseline` to `_find_regression_log`.

**Test:** Add a unit test with both logs present.

````suggestion
    expected = logs_dir / filename
````
"""
    findings = parse_review_markdown_findings(report)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.summary is not None
    assert "- **Summary**:" not in finding.body
    assert finding.suggested_change == "    expected = logs_dir / filename"

    diff_text = """diff --git a/src/evaluate.py b/src/evaluate.py
--- a/src/evaluate.py
+++ b/src/evaluate.py
@@ -10,6 +10,7 @@
+    expected = logs_dir / filename
"""
    payload = build_pending_review_payload(
        findings,
        diff_text=diff_text,
        mcp_commit_hash="abc1234567890",
        model_name="Gemini 2.5 Pro",
    )
    assert len(payload.comments) == 1
    body = payload.comments[0].body
    assert body.startswith(
        "**[P1 - Major]** When `skip_baseline` (`-w`) is enabled, `rt.sh` writes to "
        "`RegressionTests_weekly_<machine>.log` instead of `RegressionTests_<machine>.log`. "
        "Right now `_find_regression_log` checks the non-weekly name first, so it can read a stale log. "
        "Passing `skip_baseline` into `_find_regression_log` fixes this cleanly."
    )
    assert "Fourth sentence should be truncated." not in body
    assert "<details>\n<summary><b>Detail</b></summary>" in body
    assert "Detailed technical rationale here." in body
    # Suggestion block must remain outside </details> for 1-click GitHub commits
    assert body.index("</details>") < body.index("````suggestion")
    assert body.index("````suggestion") < body.index("*Note: this comment generated by")


def test_friendly_summary_edge_cases_and_haiku_submodule_normalization() -> None:
    diff_text = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1,2 +1,3 @@
+x = 1
"""
    # Short summary (<3 sentences) with bullet prefix, closing quote punctuation, and explicit badge
    comments = [
        LocalReviewCommentInput(
            path="src/app.py",
            line=1,
            severity=FindingSeverity.P2_MODERATE,
            summary='- **[P2 - Moderate]** Avoid "magic." Keep it simple.',
            body="Detailed rationale.",
        ),
        # Summary that normalizes to empty (whitespace-only) falls back to plain body
        LocalReviewCommentInput(
            path="src/app.py",
            line=2,
            severity=FindingSeverity.P3_MINOR,
            summary="   ",
            body="Plain body without detail wrapper.",
        ),
    ]
    payload = build_pending_review_payload(
        comments,
        diff_text=diff_text,
        mcp_commit_hash="abc1234567890",
        model_name="Gemini 2.5 Pro",
    )
    assert len(payload.comments) == 2
    first_body = payload.comments[0].body
    assert first_body.startswith('**[P2 - Moderate]** Avoid "magic." Keep it simple.')
    assert "<summary><b>Detail</b></summary>" in first_body

    second_body = payload.comments[1].body
    assert second_body.startswith("Plain body without detail wrapper.")
    assert "<summary><b>Detail</b></summary>" not in second_body

    # Haiku normalization: blank lines, bullet prefixes, and empty-after-cleaning
    md_haiku_bullets = (
        "## 1. Executive Summary & Verdict\n\n"
        "### Haiku\n"
        "- First line of verse,\n\n"
        "* Second line with star,\n"
        "> _Third line quoted._\n"
        "## 2. Next\n"
    )
    assert parse_review_haiku(md_haiku_bullets) == (
        "> *First line of verse,*\n> *Second line with star,*\n> *Third line quoted.*"
    )
    md_haiku_empty = (
        "## 1. Executive Summary & Verdict\n\n### Haiku\n> \n> \n## 2. Next\n"
    )
    assert parse_review_haiku(md_haiku_empty) is None

    # Empty submodule CI status section returns None
    md_empty_sub = "### Updated Submodule CI Status\n\n## 4. Next\n"
    assert parse_review_submodule_ci_status(md_empty_sub) is None


def test_multiline_selection_clamped_to_max_10_lines_preserving_suggestions() -> None:
    diff_text = """diff --git a/scripts/baseline.sh b/scripts/baseline.sh
--- /dev/null
+++ b/scripts/baseline.sh
@@ -0,0 +1,166 @@
+#!/bin/bash
diff --git a/src/example.py b/src/example.py
--- a/src/example.py
+++ b/src/example.py
@@ -1,5 +1,20 @@
+line1
diff --git a/src/short_hunk.py b/src/short_hunk.py
--- a/src/short_hunk.py
+++ b/src/short_hunk.py
@@ -1,4 +1,4 @@
+a = 1
@@ -20,3 +20,3 @@
+b = 2
"""
    comments = [
        # 166-line non-suggestion comment -> clamped from top to 1..10
        LocalReviewCommentInput(
            path="scripts/baseline.sh",
            start_line=1,
            line=166,
            severity=FindingSeverity.P2_MODERATE,
            body="Delete obsolete baseline script.",
        ),
        # Exactly 10 lines -> preserved as 1..10
        LocalReviewCommentInput(
            path="src/example.py",
            start_line=1,
            line=10,
            severity=FindingSeverity.P2_MODERATE,
            body="Ten-line range stays intact.",
        ),
        # 14-line comment WITH suggestion block -> NOT clamped so 1-click commit stays valid
        LocalReviewCommentInput(
            path="src/example.py",
            start_line=1,
            line=14,
            severity=FindingSeverity.P1_MAJOR,
            body="Replace 14-line block.",
            suggested_change="clean_call()",
        ),
        # Multi-line spanning across split hunks where clamped 1..10 exceeds hunk 1..4 -> single line at start_line=1
        LocalReviewCommentInput(
            path="src/short_hunk.py",
            start_line=1,
            line=21,
            severity=FindingSeverity.P2_MODERATE,
            body="Split-hunk range falls back to start_line.",
        ),
    ]
    payload = build_pending_review_payload(
        comments,
        diff_text=diff_text,
        mcp_commit_hash="abc1234567890",
        model_name="Gemini 2.5 Pro",
    )
    assert len(payload.comments) == 4

    c0, c1, c2, c3 = payload.comments
    assert (c0.start_line, c0.line) == (1, 10)
    assert (c1.start_line, c1.line) == (1, 10)
    assert (c2.start_line, c2.line) == (1, 14)
    assert (c3.start_line, c3.line) == (None, 1)

    # max_selection_lines=1 collapses multi-line non-suggestion comments to a single line at start_line
    single_line_payload = build_pending_review_payload(
        [comments[0]],
        diff_text=diff_text,
        mcp_commit_hash="abc1234567890",
        model_name="Gemini 2.5 Pro",
        max_selection_lines=1,
    )
    assert len(single_line_payload.comments) == 1
    assert (
        single_line_payload.comments[0].start_line,
        single_line_payload.comments[0].line,
    ) == (None, 1)
