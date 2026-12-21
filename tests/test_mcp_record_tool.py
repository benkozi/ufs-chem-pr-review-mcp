"""Tests for record_review_comments tool on the FastMCP server."""

import json
from pathlib import Path
from typing import Any

import pytest
from mcp.server.fastmcp import FastMCP

from ufs_chem_pr_review_mcp.db.repository import ReviewDatabase
from ufs_chem_pr_review_mcp.models.common import ReviewCategory
from ufs_chem_pr_review_mcp.models.local_review import FindingSeverity
from ufs_chem_pr_review_mcp.server import create_mcp_server


def _tool_text(res: Any) -> str:
    """Extract string text from FastMCP tool call result."""
    content_list, _ = res
    item = content_list[0]
    return getattr(item, "text", str(item))


@pytest.fixture
def mcp_app(tmp_path: Path) -> FastMCP:
    db_path = tmp_path / "test_reviews.sqlite3"
    db = ReviewDatabase(db_path, create_if_missing=True)
    db.init_schema()
    return create_mcp_server(db_path=db_path)


@pytest.mark.asyncio
async def test_record_review_comments_missing_target(mcp_app: FastMCP) -> None:
    res = await mcp_app.call_tool(
        "record_review_comments",
        {"comments": [{"path": "a.F90", "body": "test"}]},
    )
    data = json.loads(_tool_text(res))
    assert "error" in data
    assert "Must provide pr_url or both repo and pr_number" in data["message"]


@pytest.mark.asyncio
async def test_record_review_comments_invalid_url(mcp_app: FastMCP) -> None:
    res = await mcp_app.call_tool(
        "record_review_comments",
        {"pr_url": "not-a-valid-url", "comments": [{"path": "a.F90", "body": "test"}]},
    )
    data = json.loads(_tool_text(res))
    assert "error" in data
    assert "Invalid pr_url" in data["message"]


@pytest.mark.asyncio
async def test_record_review_comments_no_findings(mcp_app: FastMCP) -> None:
    res = await mcp_app.call_tool(
        "record_review_comments",
        {"repo": "ufs-community/CATChem", "pr_number": 123},
    )
    data = json.loads(_tool_text(res))
    assert "error" in data
    assert "No findings" in data["error"]


@pytest.mark.asyncio
async def test_record_review_comments_nonexistent_file(mcp_app: FastMCP) -> None:
    res = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 123,
            "review_file_path": "/nonexistent/path/review.md",
        },
    )
    data = json.loads(_tool_text(res))
    assert "error" in data
    assert "No findings" in data["error"]


@pytest.mark.asyncio
async def test_record_review_comments_with_structured_comments(
    mcp_app: FastMCP, tmp_path: Path
) -> None:
    comments = [
        {
            "path": "chem/rates.F90",
            "line": 42,
            "body": "Missing molecular weight factor in rate expression",
            "category": ReviewCategory.CHEMISTRY_PHYSICS.value,
            "severity": FindingSeverity.P0_BLOCKER.value,
            "suggested_change": "rate = 1.0_rk * temp * mw_scale",
        },
        {
            "path": "chem/utils.F90",
            "line": 15,
            "body": "Delete redundant single-caller wrapper",
            "category": ReviewCategory.OVERENGINEERING.value,
            "severity": FindingSeverity.P2_MODERATE.value,
        },
    ]

    res = await mcp_app.call_tool(
        "record_review_comments",
        {
            "pr_url": "https://github.com/ufs-community/CATChem/pull/123",
            "comments": comments,
            "model_name": "Gemini 2.5 Pro",
        },
    )
    data = json.loads(_tool_text(res))
    assert data["repo"] == "ufs-community/CATChem"
    assert data["pr_number"] == 123
    assert data["total_received"] == 2
    assert data["inserted_count"] == 2
    assert data["updated_count"] == 0
    assert len(data["recorded_comments"]) == 2
    assert data["recorded_comments"][0]["priority_label"] == "Blocker"
    assert data["recorded_comments"][0]["criticality"] == 5
    assert data["recorded_comments"][1]["priority_label"] == "Moderate"
    assert data["recorded_comments"][1]["criticality"] == 3


@pytest.mark.asyncio
async def test_record_review_comments_with_markdown_file(
    mcp_app: FastMCP, tmp_path: Path
) -> None:
    md_path = tmp_path / "review-123.md"
    md_path.write_text(
        """# Pull Request Review: [ufs-community/CATChem#123]

## 5. Detailed Findings & Machine-Applicable Suggestions

### [P0] Numerical Instability in Rates
- **Location**: [chem/rates.F90:42](file:///path/to/chem/rates.F90#L42)
- **Problem**: Missing molecular weight scaling factor in chemistry photolysis rate.
- **Rationale**: Atmospheric chemistry conservation requires scaling.
- **1-Click Suggestion**:
```suggestion
rate = 1.0_rk * temp * mw_scale
```

### [P2] Ponytail Dead Code: Remove Wrapper
- **Location**: [chem/utils.F90:15](file:///path/to/chem/utils.F90#L15)
- **Problem**: Dead wrapper function.
- **Rationale**: YAGNI simplification.
""",
        encoding="utf-8",
    )

    res = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 123,
            "review_file_path": str(md_path),
            "model_name": "Gemini 2.5 Pro",
            "diff_text": """diff --git a/chem/rates.F90 b/chem/rates.F90
--- a/chem/rates.F90
+++ b/chem/rates.F90
@@ -40,5 +40,5 @@
 rate = 1.0 * temp
diff --git a/chem/utils.F90 b/chem/utils.F90
--- a/chem/utils.F90
+++ b/chem/utils.F90
@@ -10,10 +10,10 @@
 end subroutine
 """,
        },
    )
    data = json.loads(_tool_text(res))
    assert data["total_received"] == 2
    assert data["inserted_count"] == 2
    assert data["recorded_comments"][0]["priority_label"] == "Blocker"
    assert data["recorded_comments"][1]["priority_label"] == "Moderate"
    assert data["review_payload_path"] == str(
        (tmp_path / "review_payload.json").resolve()
    )
    payload_json = json.loads(
        (tmp_path / "review_payload.json").read_text(encoding="utf-8")
    )
    assert "event" not in payload_json
    assert len(payload_json["comments"]) == 2
    assert data["review_payload_path"] == str(
        (tmp_path / "review_payload.json").resolve()
    )
    payload_json = json.loads(
        (tmp_path / "review_payload.json").read_text(encoding="utf-8")
    )
    assert "event" not in payload_json
    assert len(payload_json["comments"]) == 2

    # Search FTS5
    search_res = await mcp_app.call_tool(
        "search_review_history",
        {"query": "photolysis", "repo": "ufs-community/CATChem"},
    )
    search_data = json.loads(_tool_text(search_res))
    assert len(search_data) == 1
    assert search_data[0]["line"] == 42


@pytest.mark.asyncio
async def test_record_review_comments_filters_out_of_diff_hunks(
    mcp_app: FastMCP, tmp_path: Path
) -> None:
    md_path = tmp_path / "review-diff-filter.md"
    md_path.write_text(
        """# Pull Request Review: [ufs-community/CATChem#999]

## 5. Detailed Findings & Machine-Applicable Suggestions

### [P1] In-Hunk Finding
- **Location**: `src/core.cpp:15`
- **Recommended Post Location**: Inline on `src/core.cpp` (line `15`)
- **Tag**: `[correctness]`

**Correctness: In-hunk issue**

Testing in-hunk.

**Suggested fix:** fix.

**Test:** test.

### [P2] Out-of-Hunk Finding
- **Location**: `src/core.cpp:250`
- **Recommended Post Location**: Inline on `src/core.cpp` (line `250`)
- **Tag**: `[robustness]`

**Robustness: Out-of-hunk issue**

Testing out-of-hunk.

**Suggested fix:** fix.

**Test:** test.
""",
        encoding="utf-8",
    )

    diff_text = """diff --git a/src/core.cpp b/src/core.cpp
--- a/src/core.cpp
+++ b/src/core.cpp
@@ -10,10 +10,10 @@
 void run() {
+    int x = 1;
 }
"""

    res = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 999,
            "review_file_path": str(md_path),
            "diff_text": diff_text,
            "model_name": "Gemini 2.5 Pro",
        },
    )
    data = json.loads(_tool_text(res))
    assert data["total_received"] == 2
    payload_json = json.loads(
        (tmp_path / "review_payload.json").read_text(encoding="utf-8")
    )
    # Both findings are inline: in-hunk on line 15, out-of-hunk anchored to first diff line (10)
    assert len(payload_json["comments"]) == 2
    assert payload_json["comments"][0]["line"] == 15
    relocated = payload_json["comments"][1]
    assert relocated["path"] == "src/core.cpp"
    assert relocated["line"] == 10
    assert "<details>" in relocated["body"]
    assert (
        "<summary><b>[P2 - Moderate] Out-of-Hunk Finding</b> (<code>src/core.cpp:250</code>)</summary>"
        in relocated["body"]
    )
    assert "</details>" in relocated["body"]
    assert "`src/core.cpp:250`" in relocated["body"]
    # The top-level body is written to review_payload_body.md for copy-paste submission
    assert "body" not in payload_json
    body_path = tmp_path / "review_payload_body.md"
    assert data["review_body_path"] == str(body_path.resolve())
    body_md = body_path.read_text(encoding="utf-8")
    assert "File-Level &amp; Out-of-Diff Findings" not in body_md
    assert "### File-Level & Out-of-Diff Findings" not in body_md


@pytest.mark.asyncio
async def test_record_review_comments_with_raw_markdown_text(
    mcp_app: FastMCP,
) -> None:
    raw_text = """### [P1] Missing Allocation Status Check
- **Location**: [chem/driver.F90:110](file:///path/to/chem/driver.F90#L110)
- **Problem**: Memory allocation without stat=rc.
- **Rationale**: NOAA OMD standards require allocate checks.
"""
    res = await mcp_app.call_tool(
        "record_review_comments",
        {
            "pr_url": "https://github.com/ufs-community/CATChem/pull/456",
            "markdown_text": raw_text,
            "model_name": "Gemini 2.5 Pro",
        },
    )
    data = json.loads(_tool_text(res))
    assert data["repo"] == "ufs-community/CATChem"
    assert data["pr_number"] == 456
    assert data["total_received"] == 1
    assert data["inserted_count"] == 1
    assert data["recorded_comments"][0]["priority_label"] == "Major"
    assert data["recorded_comments"][0]["criticality"] == 4


@pytest.mark.asyncio
async def test_record_review_comments_auto_fetches_diff(
    mcp_app: FastMCP, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from ufs_chem_pr_review_mcp.ingest.client import GitHubClient

    md_path = tmp_path / "review-auto-diff.md"
    md_path.write_text(
        """### [P1] Auto Diff Test
- **Location**: `src/core.cpp:12`
- **Problem**: Test problem.
""",
        encoding="utf-8",
    )

    sample_diff = """diff --git a/src/core.cpp b/src/core.cpp
--- a/src/core.cpp
+++ b/src/core.cpp
@@ -10,5 +10,5 @@
 int a = 1;
"""

    # 1. GitHubClient.get_pr_diff succeeds
    monkeypatch.setattr(GitHubClient, "get_pr_diff", lambda self, repo, pr: sample_diff)
    res1 = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 101,
            "review_file_path": str(md_path),
            "model_name": "Gemini 2.5 Pro",
        },
    )
    data1 = json.loads(_tool_text(res1))
    assert data1["review_payload_path"] is not None

    # 2. Without overwrite=True, writing into the same directory refuses to clobber
    res_blocked = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 102,
            "review_file_path": str(md_path),
            "model_name": "Gemini 2.5 Pro",
        },
    )
    data_blocked = json.loads(_tool_text(res_blocked))
    assert "Refusing to overwrite" in data_blocked["error"]

    # 3. GitHubClient.get_pr_diff fails, fallback to gh pr diff succeeds (explicit overwrite=True)
    def raise_client_err(self: Any, repo: str, pr: int) -> str:
        raise RuntimeError("API error")

    monkeypatch.setattr(GitHubClient, "get_pr_diff", raise_client_err)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            args=["gh"], returncode=0, stdout=sample_diff, stderr=""
        ),
    )
    res2 = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 102,
            "review_file_path": str(md_path),
            "model_name": "Gemini 2.5 Pro",
            "overwrite": True,
        },
    )
    data2 = json.loads(_tool_text(res2))
    assert data2["review_payload_path"] is not None

    # 4. Both GitHubClient.get_pr_diff and subprocess.run fail
    def raise_subproc_err(*a: Any, **kw: Any) -> Any:
        raise OSError("gh not found")

    monkeypatch.setattr(subprocess, "run", raise_subproc_err)
    res3 = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 103,
            "review_file_path": str(md_path),
            "model_name": "Gemini 2.5 Pro",
            "overwrite": True,
        },
    )
    data3 = json.loads(_tool_text(res3))
    assert data3["review_payload_path"] is not None


@pytest.mark.asyncio
async def test_record_review_comments_extracts_model_attribution_and_summary(
    mcp_app: FastMCP, tmp_path: Path
) -> None:
    md_path = tmp_path / "review-with-meta.md"
    md_path.write_text(
        """# Pull Request Review: [ufs-community/CATChem#777]

## 1. Executive Summary & Verdict

### Overview
This PR hardens the core module with clear boundaries and solid tests.

- **Verdict**: REQUEST CHANGES
- **SI Model & Vendor**: Google DeepMind / Gemini 2.5 Pro (Thinking Effort: Medium)

## 5. Detailed Findings & Machine-Applicable Suggestions

### [P1] Sample Finding
- **Location**: `src/core.cpp:12`
- **Problem**: Test problem.
""",
        encoding="utf-8",
    )
    sample_diff = """diff --git a/src/core.cpp b/src/core.cpp
--- a/src/core.cpp
+++ b/src/core.cpp
@@ -10,5 +10,5 @@
 int a = 1;
"""
    res = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 777,
            "review_file_path": str(md_path),
            "diff_text": sample_diff,
        },
    )
    data = json.loads(_tool_text(res))
    assert data["review_body_path"] is not None
    body_md = Path(data["review_body_path"]).read_text(encoding="utf-8")
    assert (
        "SI Model & Vendor: Google DeepMind / Gemini 2.5 Pro (Thinking Effort: Medium)"
        in body_md
    )
    assert (
        "<details>\n"
        "<summary><b>Overview</b></summary>\n\n"
        "This PR hardens the core module with clear boundaries and solid tests.\n\n"
        "- **Verdict**: REQUEST CHANGES\n\n"
        "</details>"
    ) in body_md
    assert "### Overview" not in body_md
    assert "### Executive Summary" not in body_md
    assert "#### Overview" not in body_md


@pytest.mark.asyncio
async def test_record_review_comments_extracts_submodule_ci_status(
    mcp_app: FastMCP, tmp_path: Path
) -> None:
    md_path = tmp_path / "review-with-submodules.md"
    md_path.write_text(
        """# Pull Request Review: [ufs-community/CATChem#888]

## 1. Executive Summary & Verdict
- **Verdict**: COMMENT
- **SI Model & Vendor**: Google DeepMind / Gemini 2.5 Pro (Thinking Effort: Medium)

## 3. GitHub Actions CI Checks & Test Coverage/Gating Analysis

### Updated Submodule CI Status

| Submodule (Depth) | Repo | Hash Update | CI Running? | CI Status Summary |
| :--- | :--- | :--- | :--- | :--- |
| `src/cece` (L1) | `ufs-community/CECE` | `1a2b3c4..9f8e7d6` | Yes (`1` running) | `RUNNING` — 1 in progress, 2 passed |
| `src/cece/extern/helm` (L2) | `NOAA-EMC/HELM` | `abc1234..def5678` | No | `PASSED` — 4/4 checks passed |

## 5. Detailed Findings & Machine-Applicable Suggestions

### [P2] Sample Finding
- **Location**: `src/core.cpp:12`
- **Problem**: Test problem.
""",
        encoding="utf-8",
    )
    sample_diff = """diff --git a/src/core.cpp b/src/core.cpp
--- a/src/core.cpp
+++ b/src/core.cpp
@@ -10,5 +10,5 @@
 int a = 1;
"""
    res = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 888,
            "review_file_path": str(md_path),
            "diff_text": sample_diff,
        },
    )
    data = json.loads(_tool_text(res))
    assert data["review_body_path"] is not None
    body_md = Path(data["review_body_path"]).read_text(encoding="utf-8")
    assert "<details>\n<summary><b>Updated Submodule CI Status</b></summary>" in body_md
    assert "### Updated Submodule CI Status" not in body_md
    assert "`src/cece` (L1)" in body_md
    assert "`src/cece/extern/helm` (L2)" in body_md


@pytest.mark.asyncio
async def test_record_review_comments_extracts_and_renders_haiku_above_overview(
    mcp_app: FastMCP, tmp_path: Path
) -> None:
    md_path = tmp_path / "review-with-haiku.md"
    md_path.write_text(
        """# Pull Request Review: [ufs-community/CECE#208]

## 1. Executive Summary & Verdict

### Haiku
> *Ocean winds arise,*
> *Sulfur drifts into the sky,*
> *Clean flux meets the sea.*

### Overview
This PR adds native Kokkos GOCART2G DMS emissions.

- **Verdict**: REQUEST CHANGES
- **SI Model & Vendor**: Google / Gemini 4 Neon (Thinking Effort: Medium)

## 5. Detailed Findings & Machine-Applicable Suggestions

### [P1] Sample Finding
- **Location**: `src/core.cpp:12`
- **Problem**: Test problem.
""",
        encoding="utf-8",
    )
    sample_diff = """diff --git a/src/core.cpp b/src/core.cpp
--- a/src/core.cpp
+++ b/src/core.cpp
@@ -10,5 +10,5 @@
 int a = 1;
"""
    res = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CECE",
            "pr_number": 208,
            "review_file_path": str(md_path),
            "diff_text": sample_diff,
        },
    )
    data = json.loads(_tool_text(res))
    assert data["review_body_path"] is not None
    body_md = Path(data["review_body_path"]).read_text(encoding="utf-8")
    expected_haiku = (
        "> *Ocean winds arise,*\n"
        "> *Sulfur drifts into the sky,*\n"
        "> *Clean flux meets the sea.*"
    )
    assert expected_haiku in body_md
    assert body_md.index(expected_haiku) < body_md.index(
        "<details>\n<summary><b>Overview</b></summary>"
    )
    assert "### Haiku" not in body_md


@pytest.mark.asyncio
async def test_record_review_comments_db_less_still_writes_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_DB_PATH", raising=False)
    app = create_mcp_server()
    payload_path = tmp_path / "review_payload.json"
    res = await app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 77,
            "comments": [
                {
                    "path": "chem/rates.F90",
                    "line": 10,
                    "body": "Use double precision literal",
                }
            ],
            "payload_output_path": str(payload_path),
            "diff_text": "diff --git a/chem/rates.F90 b/chem/rates.F90\n--- a/chem/rates.F90\n+++ b/chem/rates.F90\n@@ -8,4 +8,4 @@\n+  rate = 1.0\n",
            "model_name": "Gemini 2.5 Pro",
            "overview": "Adds rate calculation.",
        },
    )
    data = json.loads(_tool_text(res))
    assert data["database_enabled"] is False
    assert data["db_path"] is None
    assert data["inserted_count"] == 0
    assert data["updated_count"] == 0
    assert data["recorded_comments"] == []
    assert payload_path.is_file()
    assert Path(data["review_body_path"]).is_file()


@pytest.mark.asyncio
async def test_record_review_comments_rejects_generic_model_name(
    mcp_app: FastMCP, tmp_path: Path
) -> None:
    payload_path = tmp_path / "review_payload.json"
    res_direct = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CECE",
            "pr_number": 205,
            "comments": [
                {
                    "path": "src/driver/cece_driver_facade.cpp",
                    "line": 10,
                    "body": "Check sim_dt.valid",
                }
            ],
            "payload_output_path": str(payload_path),
            "model_vendor": "Google",
            "model_name": "Gemini",
            "thinking_effort": "Medium",
        },
    )
    data_direct = json.loads(_tool_text(res_direct))
    assert data_direct["error"] == "Invalid model_name"
    assert "too generic" in data_direct["message"]
    assert not payload_path.exists()

    md_path = tmp_path / "review-generic-model.md"
    md_path.write_text(
        """# Pull Request Review: [ufs-community/CECE#205]

## 1. Executive Summary & Verdict
- **Verdict**: REQUEST CHANGES
- **SI Model & Vendor**: Google / Gemini (Thinking Effort: Medium)

## 5. Detailed Findings & Machine-Applicable Suggestions

### [P1] Sample Finding
- **Location**: `src/core.cpp:12`
- **Problem**: Test problem.
""",
        encoding="utf-8",
    )
    res_md = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CECE",
            "pr_number": 205,
            "review_file_path": str(md_path),
        },
    )
    data_md = json.loads(_tool_text(res_md))
    assert data_md["error"] == "Invalid model_name"
    assert "too generic" in data_md["message"]
    assert not (tmp_path / "review_payload.json").exists()

    # Omitting model_name (and lacking SI Model & Vendor in markdown) is also rejected
    res_missing = await mcp_app.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CECE",
            "pr_number": 205,
            "comments": [
                {
                    "path": "src/driver/cece_driver_facade.cpp",
                    "line": 10,
                    "body": "Check sim_dt.valid",
                }
            ],
            "payload_output_path": str(payload_path),
        },
    )
    data_missing = json.loads(_tool_text(res_missing))
    assert data_missing["error"] == "Invalid model_name"
    assert "required and cannot be empty" in data_missing["message"]
    assert not payload_path.exists()
