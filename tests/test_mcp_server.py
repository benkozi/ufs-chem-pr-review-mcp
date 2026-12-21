"""Unit tests for MCP server tools, resources, and prompts."""

import json
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import respx
from mcp.server.fastmcp import FastMCP

from ufs_chem_pr_review_mcp.db.repository import ReviewDatabase
from ufs_chem_pr_review_mcp.models.mcp_tools import GuidelineResourceInfo
from ufs_chem_pr_review_mcp.server import create_mcp_server
from ufs_chem_pr_review_mcp.server import main as server_main


def _tool_text(res: Any) -> str:
    """Extract string text from FastMCP tool call result."""
    content_list, _ = res
    item = content_list[0]
    return getattr(item, "text", str(item))


def _res_text(res: Any) -> str:
    """Extract string content from FastMCP read_resource result."""
    items = list(res)
    item = items[0]
    return getattr(item, "content", str(item))


@pytest.fixture
def mcp_server_fixture(tmp_db_path: Path) -> FastMCP:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    db.upsert_repository(
        "ufs-community/CATChem", "https://github.com/ufs-community/CATChem", "develop"
    )
    return create_mcp_server(db_path=tmp_db_path)


@pytest.mark.asyncio
async def test_evaluate_diff_tool(mcp_server_fixture: FastMCP) -> None:
    diff_text = """diff --git a/chem/rates.F90 b/chem/rates.F90
--- a/chem/rates.F90
+++ b/chem/rates.F90
@@ -10,3 +10,4 @@
+  rate = 1.0 * temp
"""
    result = await mcp_server_fixture.call_tool(
        "evaluate_diff",
        {
            "diff_text": diff_text,
            "target_repo": "ufs-community/CATChem",
            "output_format": "markdown",
            "review_mode": "summary_and_inline",
            "include_ponytail_audit": True,
            "max_context_comments": 10,
        },
    )
    assert result is not None
    content_text = _tool_text(result)
    assert "rate = 1.0_rk" in content_text or "1.0_rk" in content_text
    assert "Critical Summary" in content_text or "findings" in content_text.lower()


@pytest.mark.asyncio
@respx.mock
async def test_evaluate_pr_tool(mcp_server_fixture: FastMCP) -> None:
    # Mock GitHub PR diff
    respx.get("https://api.github.com/repos/ufs-community/CATChem/pulls/12").respond(
        text="diff --git a/chem/rates.F90 b/chem/rates.F90\n--- a/chem/rates.F90\n+++ b/chem/rates.F90\n@@ -10,3 +10,4 @@\n+  rate = 1.0 * temp\n",
        headers={"content-type": "application/vnd.github.v3.diff"},
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/12/comments"
    ).respond(json=[])
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/issues/12/comments"
    ).respond(json=[])
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/12/reviews"
    ).respond(json=[])
    result = await mcp_server_fixture.call_tool(
        "evaluate_pr",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 12,
            "output_format": "github_json",
            "review_mode": "summary_and_inline",
            "include_ponytail_audit": True,
            "max_context_comments": 10,
        },
    )
    assert result is not None
    payload = json.loads(_tool_text(result))
    assert "comments" in payload
    assert "event" not in payload


@pytest.mark.asyncio
async def test_search_review_history_tool(mcp_server_fixture: FastMCP) -> None:
    result = await mcp_server_fixture.call_tool(
        "search_review_history",
        {
            "query": "molecular weight",
            "repo": "ufs-community/CATChem",
            "limit": 5,
        },
    )
    assert result is not None
    data = json.loads(_tool_text(result))
    assert isinstance(data, list)


@pytest.mark.asyncio
async def test_get_repo_review_stats_tool(mcp_server_fixture: FastMCP) -> None:
    result = await mcp_server_fixture.call_tool(
        "get_repo_review_stats",
        {"repo": "ufs-community/CATChem"},
    )
    assert result is not None
    stats = json.loads(_tool_text(result))
    assert stats["repo_name"] == "ufs-community/CATChem"
    assert "total_prs" in stats


@pytest.mark.asyncio
async def test_format_review_output_tool(mcp_server_fixture: FastMCP) -> None:
    findings = [
        {
            "path": "chem/rates.F90",
            "line": 11,
            "body": "Use double precision literal 1.0_rk",
            "category": "chemistry_physics",
            "criticality": 4,
            "suggested_change": "rate = 1.0_rk * temp",
        }
    ]
    # Test patch output
    patch_result = await mcp_server_fixture.call_tool(
        "format_review_output",
        {
            "findings": findings,
            "critical_summary": "All good except 1 precision nit.",
            "output_format": "patch",
        },
    )
    assert "diff --git" in _tool_text(patch_result) or "--- a/" in _tool_text(
        patch_result
    )

    # Test github_json output
    json_result = await mcp_server_fixture.call_tool(
        "format_review_output",
        {
            "findings": findings,
            "critical_summary": "Summary text",
            "output_format": "github_json",
        },
    )
    payload = json.loads(_tool_text(json_result))
    assert payload["body"] == "Summary text"
    assert len(payload["comments"]) == 1
    assert "```suggestion" in payload["comments"][0]["body"]


@pytest.mark.asyncio
async def test_generate_patch_tool(mcp_server_fixture: FastMCP) -> None:
    patches = [
        {
            "file_path": "chem/rates.F90",
            "start_line": 5,
            "end_line": 5,
            "original_code": "1.0",
            "replacement_code": "1.0_rk",
            "unified_hunk": "@@ -5,1 +5,1 @@\n-1.0\n+1.0_rk\n",
        }
    ]
    result = await mcp_server_fixture.call_tool(
        "generate_patch",
        {"patches": patches},
    )
    assert result is not None
    patch_data = json.loads(_tool_text(result))
    assert "--- a/chem/rates.F90" in patch_data["patch_text"]
    assert patch_data["total_additions"] == 1


@pytest.mark.asyncio
async def test_resources_and_prompts(mcp_server_fixture: FastMCP) -> None:
    # Test repositories resource
    repo_resource = await mcp_server_fixture.read_resource("ufs-chem://repositories")
    assert repo_resource is not None
    assert "ufs-community/CATChem" in _res_text(repo_resource)

    # Test guidelines list resource
    all_guidelines = await mcp_server_fixture.read_resource("ufs-chem://guidelines")
    assert all_guidelines is not None
    guidelines_list = json.loads(_res_text(all_guidelines))
    assert isinstance(guidelines_list, list)
    parsed_infos = [GuidelineResourceInfo.model_validate(g) for g in guidelines_list]
    assert len(parsed_infos) >= 14
    categories = [g.category for g in parsed_infos]
    assert "fortran" in categories
    assert "cpp" in categories
    assert "ee2" in categories
    assert "code-review-generic" in categories
    assert "makefile" in categories
    assert "cmake" in categories
    assert "ee2-review-gate" in categories
    assert "github-actions" in categories
    assert "rdhpcs-hpc" in categories
    for info in parsed_infos:
        assert info.upstream_source == "NOAA-EMC/omd-skills"
        assert info.uri.startswith("ufs-chem://guidelines/")

    # Test file-backed guidelines resources
    fortran_guide = await mcp_server_fixture.read_resource(
        "ufs-chem://guidelines/fortran"
    )
    assert "Flux" in _res_text(fortran_guide)
    assert "Interaction Loop Sequence" in _res_text(fortran_guide)

    cpp_guide = await mcp_server_fixture.read_resource("ufs-chem://guidelines/cpp")
    assert "Forge" in _res_text(cpp_guide)
    assert "Interaction Loop Sequence" in _res_text(cpp_guide)

    ee2_guide = await mcp_server_fixture.read_resource("ufs-chem://guidelines/ee2")
    assert "Environment Equivalence" in _res_text(ee2_guide)

    # Test new omd-skills file-backed guidelines resources
    code_review_guide = await mcp_server_fixture.read_resource(
        "ufs-chem://guidelines/code-review-generic"
    )
    assert "Generic Code Review Instructions" in _res_text(code_review_guide)

    make_guide = await mcp_server_fixture.read_resource(
        "ufs-chem://guidelines/makefile"
    )
    assert "Makefile Development Instructions" in _res_text(make_guide)

    cmake_guide = await mcp_server_fixture.read_resource("ufs-chem://guidelines/cmake")
    assert "CMake and ecbuild Guidelines" in _res_text(cmake_guide)
    assert "Test Gating" in _res_text(cmake_guide)

    ee2_gate_guide = await mcp_server_fixture.read_resource(
        "ufs-chem://guidelines/ee2-review-gate"
    )
    assert "20-Item EE2 Review Gate" in _res_text(ee2_gate_guide)
    assert "Portability Routing" in _res_text(ee2_gate_guide)

    gha_guide = await mcp_server_fixture.read_resource(
        "ufs-chem://guidelines/github-actions"
    )
    assert "GitHub Actions CI/CD Review Guidelines" in _res_text(gha_guide)
    assert "Script Injection" in _res_text(gha_guide)

    hpc_guide = await mcp_server_fixture.read_resource(
        "ufs-chem://guidelines/rdhpcs-hpc"
    )
    assert "NOAA RDHPCS & HPC Workload Manager Guidelines" in _res_text(hpc_guide)
    assert "Directive Consistency" in _res_text(hpc_guide)

    unknown_guide = await mcp_server_fixture.read_resource(
        "ufs-chem://guidelines/nonexistent"
    )
    assert "No specific guidelines registered" in _res_text(unknown_guide)

    # Test guidelines resource fallback dictionary
    guide_resource = await mcp_server_fixture.read_resource(
        "ufs-chem://guidelines/chemistry_physics"
    )
    assert guide_resource is not None
    assert "molecular weight" in _res_text(guide_resource).lower()

    # Test review_pr prompt
    prompt = await mcp_server_fixture.get_prompt(
        "review_pr",
        arguments={"repo": "ufs-community/CATChem", "pr_number": "42"},
    )
    assert prompt is not None
    msg_content = prompt.messages[0].content
    assert "evaluate_pr" in getattr(msg_content, "text", str(msg_content))
    assert "Flux Fortran" in getattr(msg_content, "text", str(msg_content))


@pytest.mark.asyncio
async def test_evaluate_diff_multi_file_and_ponytail(
    mcp_server_fixture: FastMCP,
) -> None:
    multi_diff = """diff --git a/chem/first.F90 b/chem/first.F90
--- a/chem/first.F90
+++ b/chem/first.F90
@@ -1,5 +1,6 @@
+  ! x = old_code(1, 2)
diff --git a/chem/second.F90 b/chem/second.F90
--- a/chem/second.F90
+++ b/chem/second.F90
@@ -10,3 +10,4 @@
+  rate = 1.0 * temp
"""
    # 1. output_format="patch"
    res_patch = await mcp_server_fixture.call_tool(
        "evaluate_diff",
        {
            "diff_text": multi_diff,
            "target_repo": "ufs-community/CATChem",
            "output_format": "patch",
        },
    )
    assert "diff --git" in _tool_text(res_patch)

    # 2. output_format="github_json"
    res_json = await mcp_server_fixture.call_tool(
        "evaluate_diff",
        {
            "diff_text": multi_diff,
            "target_repo": "ufs-community/CATChem",
            "output_format": "github_json",
        },
    )
    payload = json.loads(_tool_text(res_json))
    assert "event" not in payload
    assert any(c["path"] == "chem/first.F90" for c in payload["comments"])

    # 3. output_format="markdown"
    res_md = await mcp_server_fixture.call_tool(
        "evaluate_diff",
        {
            "diff_text": multi_diff,
            "target_repo": "ufs-community/CATChem",
            "output_format": "markdown",
        },
    )
    assert "Net lines removable estimate" in _tool_text(res_md)
    assert "chem/first.F90" in _tool_text(res_md)


@pytest.mark.asyncio
async def test_evaluate_diff_clean_code(mcp_server_fixture: FastMCP) -> None:
    clean_diff = """diff --git a/chem/clean.F90 b/chem/clean.F90
--- a/chem/clean.F90
+++ b/chem/clean.F90
@@ -1,2 +1,3 @@
+  real(rk) :: rate = 1.0_rk
"""
    res = await mcp_server_fixture.call_tool(
        "evaluate_diff",
        {
            "diff_text": clean_diff,
            "target_repo": "ufs-community/CATChem",
            "output_format": "markdown",
        },
    )
    assert (
        "No critical issues or domain violations identified. Code looks clean."
        in _tool_text(res)
    )
    assert "Lean already. Ship." in _tool_text(res)


@pytest.mark.asyncio
@respx.mock
async def test_evaluate_pr_formats_and_error(mcp_server_fixture: FastMCP) -> None:
    # Test patch format
    respx.get("https://api.github.com/repos/ufs-community/CATChem/pulls/20").respond(
        text="diff --git a/chem/rates.F90 b/chem/rates.F90\n--- a/chem/rates.F90\n+++ b/chem/rates.F90\n@@ -1,2 +1,3 @@\n+  x = 1.0 * y\n",
        headers={"content-type": "application/vnd.github.v3.diff"},
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/20/comments"
    ).respond(json=[])
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/issues/20/comments"
    ).respond(json=[])
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/20/reviews"
    ).respond(json=[])

    res_patch = await mcp_server_fixture.call_tool(
        "evaluate_pr",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 20,
            "output_format": "patch",
        },
    )
    assert "diff --git" in _tool_text(res_patch)

    # Test markdown format
    res_md = await mcp_server_fixture.call_tool(
        "evaluate_pr",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 20,
            "output_format": "markdown",
        },
    )
    assert "Code Review Summary" in _tool_text(res_md)

    # Test error handling on GitHub failure
    respx.get("https://api.github.com/repos/ufs-community/CATChem/pulls/999").respond(
        status_code=500,
        text="Internal Server Error",
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/999/files"
    ).respond(
        status_code=500,
        text="Internal Server Error",
    )
    res_err = await mcp_server_fixture.call_tool(
        "evaluate_pr",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 999,
        },
    )
    err_data = json.loads(_tool_text(res_err))
    assert "error" in err_data
    assert "Failed to fetch PR diff from GitHub" in err_data["message"]


@pytest.mark.asyncio
@respx.mock
async def test_evaluate_pr_with_url(mcp_server_fixture: FastMCP) -> None:
    respx.get("https://api.github.com/repos/ufs-community/CATChem/pulls/50").respond(
        text="diff --git a/chem/clean.F90 b/chem/clean.F90\n--- a/chem/clean.F90\n+++ b/chem/clean.F90\n@@ -1,2 +1,3 @@\n+  real(rk) :: rate = 1.0_rk\n",
        headers={"content-type": "application/vnd.github.v3.diff"},
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/50/comments"
    ).respond(json=[])
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/issues/50/comments"
    ).respond(json=[])
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/50/reviews"
    ).respond(json=[])

    res = await mcp_server_fixture.call_tool(
        "evaluate_pr",
        {
            "pr_url": "https://github.com/ufs-community/CATChem/pull/50",
            "output_format": "json",
        },
    )
    data = json.loads(_tool_text(res))
    assert data["repo"] == "ufs-community/CATChem"
    assert data["pr_number"] == 50
    assert "existing_pr_comments" in data


@pytest.mark.asyncio
@respx.mock
async def test_evaluate_pr_with_existing_and_pending_comments(
    mcp_server_fixture: FastMCP,
) -> None:
    respx.get("https://api.github.com/repos/ufs-community/CATChem/pulls/77").respond(
        text="diff --git a/chem/rates.F90 b/chem/rates.F90\n--- a/chem/rates.F90\n+++ b/chem/rates.F90\n@@ -1,2 +1,3 @@\n+  x = 1.0 * y\n",
        headers={"content-type": "application/vnd.github.v3.diff"},
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/77/comments"
    ).respond(
        json=[
            {
                "id": 1001,
                "user": {"login": "peer_reviewer"},
                "body": "Check molecular weight ratio here. " + "A" * 150,
                "created_at": "2026-10-21T01:00:00Z",
                "path": "chem/rates.F90",
                "line": 2,
                "side": "RIGHT",
                "pull_request_review_id": 888,
                "in_reply_to_id": None,
            }
        ]
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/issues/77/comments"
    ).respond(
        json=[
            {
                "id": 2001,
                "user": {"login": "issue_author"},
                "body": "Working on CI test failures.",
                "created_at": "2026-10-21T02:00:00Z",
            }
        ]
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/77/reviews"
    ).respond(
        json=[
            {
                "id": 999,
                "state": "PENDING",
                "user": {"login": "user_dev"},
            }
        ]
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/77/reviews/999/comments"
    ).respond(
        json=[
            {
                "id": 3001,
                "user": {"login": "user_dev"},
                "body": "Need to check divide-by-zero on radius.",
                "created_at": "2026-10-21T03:00:00Z",
                "path": "chem/rates.F90",
                "line": 2,
            }
        ]
    )

    res_md = await mcp_server_fixture.call_tool(
        "evaluate_pr",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 77,
            "output_format": "markdown",
        },
    )
    text = _tool_text(res_md)
    assert "Existing PR Discussions & Pending Drafts" in text
    assert "@peer_reviewer" in text
    assert "@issue_author" in text
    assert "[PENDING REVIEW DRAFT] **@user_dev**" in text


@pytest.mark.asyncio
async def test_evaluate_pr_invalid_arguments(mcp_server_fixture: FastMCP) -> None:
    # Invalid pr_url
    res_bad_url = await mcp_server_fixture.call_tool(
        "evaluate_pr",
        {"pr_url": "invalid-url"},
    )
    data = json.loads(_tool_text(res_bad_url))
    assert "error" in data
    assert "Invalid pr_url provided" in data["message"]

    # Missing arguments
    res_missing = await mcp_server_fixture.call_tool(
        "evaluate_pr",
        {},
    )
    data_missing = json.loads(_tool_text(res_missing))
    assert "Missing arguments" in data_missing["error"]


def test_parse_existing_comments_edge_cases() -> None:
    from ufs_chem_pr_review_mcp.server import _parse_existing_comments

    pr_comments: list[dict[str, Any]] = [
        {"id": 1, "user": None, "body": "c1", "path": "f.F90", "line": 1},
        {"id": 1, "user": {"login": "dev"}, "body": "dup"},
    ]
    issue_comments: list[dict[str, Any]] = [
        {"id": 1, "body": "dup from issue"},
        {"id": 2, "user": "not-dict", "body": "c2"},
    ]
    pending_comments: list[dict[str, Any]] = [
        {"id": 2, "body": "dup from pending"},
        {
            "id": 3,
            "user": {"login": "me"},
            "body": "c3",
            "path": "f.F90",
            "original_line": 5,
        },
    ]

    parsed = _parse_existing_comments(pr_comments, issue_comments, pending_comments)
    assert len(parsed) == 3
    assert parsed[0].comment_id == 1
    assert parsed[0].author == "unknown"
    assert parsed[1].comment_id == 2
    assert parsed[1].author == "unknown"
    assert parsed[2].comment_id == 3
    assert parsed[2].author == "me"
    assert parsed[2].line == 5
    assert parsed[2].is_pending is True


@pytest.mark.asyncio
async def test_format_review_output_markdown(mcp_server_fixture: FastMCP) -> None:
    findings = [
        {
            "path": "chem/rates.F90",
            "line": 15,
            "body": "Precision nit",
            "suggested_change": "rate = 1.0_rk",
        }
    ]
    res = await mcp_server_fixture.call_tool(
        "format_review_output",
        {
            "findings": findings,
            "critical_summary": "Summary details",
            "output_format": "markdown",
        },
    )
    text = _tool_text(res)
    assert "## Code Review Summary" in text
    assert "```suggestion\n  rate = 1.0_rk\n  ```" in text


def test_server_main_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_mcp = MagicMock()
    monkeypatch.setattr(
        "ufs_chem_pr_review_mcp.server.create_mcp_server", lambda: mock_mcp
    )
    server_main()
    mock_mcp.run.assert_called_once_with(transport="stdio")


@pytest.mark.asyncio
async def test_db_less_mode_when_env_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_DB_PATH", raising=False)
    cfg_file = tmp_path / "repositories.yaml"
    cfg_file.write_text(
        """
repositories:
  - name: ufs-community/CATChem
    url: https://github.com/ufs-community/CATChem
    default_branch: develop
    enabled: true
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("UFS_PR_REVIEW_CONFIG_FILE", str(cfg_file))

    server = create_mcp_server()

    # evaluate_diff works in DB-less mode
    diff_text = "diff --git a/chem/rates.F90 b/chem/rates.F90\n--- a/chem/rates.F90\n+++ b/chem/rates.F90\n@@ -1,2 +1,3 @@\n+  rate = 1.0 * temp\n"
    eval_res = await server.call_tool(
        "evaluate_diff",
        {"diff_text": diff_text, "output_format": "json"},
    )
    eval_data = json.loads(_tool_text(eval_res))
    assert eval_data["database_enabled"] is False
    assert eval_data["historical_matches"] == []
    assert len(eval_data["domain_findings"]) >= 1

    # search_review_history returns DatabaseUnavailableResponse
    search_res = await server.call_tool("search_review_history", {"query": "rate"})
    search_data = json.loads(_tool_text(search_res))
    assert search_data["database_enabled"] is False
    assert search_data["tool"] == "search_review_history"
    assert search_data["configured_env_var"] == "UFS_PR_REVIEW_DB_PATH"

    # get_repo_review_stats returns DatabaseUnavailableResponse
    stats_res = await server.call_tool(
        "get_repo_review_stats", {"repo": "ufs-community/CATChem"}
    )
    stats_data = json.loads(_tool_text(stats_res))
    assert stats_data["database_enabled"] is False
    assert stats_data["tool"] == "get_repo_review_stats"

    # ufs-chem://repositories falls back to repositories.yaml
    repos_res = await server.read_resource("ufs-chem://repositories")
    repos_data = json.loads(_res_text(repos_res))
    assert len(repos_data) == 1
    assert repos_data[0]["name"] == "ufs-community/CATChem"
    assert repos_data[0]["last_synced_at"] == ""


@pytest.mark.asyncio
async def test_db_less_repositories_missing_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_DB_PATH", raising=False)
    monkeypatch.setenv("UFS_PR_REVIEW_CONFIG_FILE", str(tmp_path / "missing.yaml"))
    server = create_mcp_server()
    repos_res = await server.read_resource("ufs-chem://repositories")
    assert json.loads(_res_text(repos_res)) == []


@pytest.mark.asyncio
async def test_missing_or_corrupt_db_falls_back_to_db_less_without_creating(
    tmp_path: Path,
) -> None:
    # Non-existent path must NOT be created
    missing_path = tmp_path / "no_dir" / "missing.sqlite3"
    server_missing = create_mcp_server(db_path=missing_path)
    assert not missing_path.exists()
    assert not missing_path.parent.exists()
    res = await server_missing.call_tool("search_review_history", {"query": "x"})
    assert json.loads(_tool_text(res))["database_enabled"] is False

    # Corrupt non-SQLite file falls back cleanly
    corrupt_path = tmp_path / "corrupt.sqlite3"
    corrupt_path.write_text("not a sqlite database", encoding="utf-8")
    server_corrupt = create_mcp_server(db_path=corrupt_path)
    res_corrupt = await server_corrupt.call_tool(
        "get_repo_review_stats", {"repo": "ufs-community/CATChem"}
    )
    assert json.loads(_tool_text(res_corrupt))["database_enabled"] is False


@pytest.mark.asyncio
async def test_readonly_external_db_allows_reads_and_skips_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "ro_reviews.sqlite3"
    db = ReviewDatabase(db_file, create_if_missing=True)
    db.init_schema()
    db.upsert_repository("ufs-community/CATChem", "https://example.com", "develop")
    db.checkpoint()

    monkeypatch.setattr("ufs_chem_pr_review_mcp.server.os.access", lambda p, m: False)
    server = create_mcp_server(db_path=db_file)

    # Reads work
    repos_res = await server.read_resource("ufs-chem://repositories")
    repos_data = json.loads(_res_text(repos_res))
    assert len(repos_data) == 1
    assert repos_data[0]["name"] == "ufs-community/CATChem"

    # record_review_comments skips DB write but still writes review_payload.json
    payload_path = tmp_path / "review_payload.json"
    rec_res = await server.call_tool(
        "record_review_comments",
        {
            "repo": "ufs-community/CATChem",
            "pr_number": 99,
            "comments": [{"path": "chem/rates.F90", "line": 10, "body": "Fix kind"}],
            "payload_output_path": str(payload_path),
            "diff_text": "diff --git a/chem/rates.F90 b/chem/rates.F90\n--- a/chem/rates.F90\n+++ b/chem/rates.F90\n@@ -8,4 +8,4 @@\n+  x = 1.0\n",
            "model_name": "Gemini 2.5 Pro",
        },
    )
    rec_data = json.loads(_tool_text(rec_res))
    assert rec_data["database_enabled"] is False
    assert rec_data["inserted_count"] == 0
    assert rec_data["db_path"] == str(db_file)
    assert payload_path.is_file()


@pytest.mark.asyncio
async def test_readonly_empty_sqlite_falls_back_to_db_less(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_db = tmp_path / "empty.sqlite3"
    sqlite3.connect(empty_db).close()

    monkeypatch.setattr("ufs_chem_pr_review_mcp.server.os.access", lambda p, m: False)
    server = create_mcp_server(db_path=empty_db)

    res = await server.call_tool("search_review_history", {"query": "rate"})
    data = json.loads(_tool_text(res))
    assert data["database_enabled"] is False
    assert data["tool"] == "search_review_history"


def test_retrieval_weights_loader_live_reload_and_fallback(tmp_path: Path) -> None:
    import os

    from ufs_chem_pr_review_mcp.server import _RetrievalWeightsLoader

    cfg = tmp_path / "repositories.yaml"
    loader = _RetrievalWeightsLoader(cfg)

    # Missing file returns default weights
    assert loader.get_weights().same_repo_multiplier == 1.25

    # Create file with custom weight
    cfg.write_text(
        """
retrieval:
  same_repo_multiplier: 1.75
repositories:
  - name: ufs-community/CATChem
    url: https://github.com/ufs-community/CATChem
""",
        encoding="utf-8",
    )
    assert loader.get_weights().same_repo_multiplier == 1.75

    # Second read with unchanged mtime returns cached value
    assert loader.get_weights().same_repo_multiplier == 1.75

    # Edit file with bumped mtime -> live reload without restart
    cfg.write_text(
        """
retrieval:
  same_repo_multiplier: 2.25
repositories:
  - name: ufs-community/CATChem
    url: https://github.com/ufs-community/CATChem
""",
        encoding="utf-8",
    )
    st = cfg.stat()
    os.utime(cfg, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert loader.get_weights().same_repo_multiplier == 2.25

    # Transient invalid YAML edit keeps last valid weights safely
    cfg.write_text("retrieval:\n  same_repo_multiplier: -99\n", encoding="utf-8")
    st2 = cfg.stat()
    os.utime(cfg, ns=(st2.st_atime_ns, st2.st_mtime_ns + 2_000_000))
    assert loader.get_weights().same_repo_multiplier == 2.25
