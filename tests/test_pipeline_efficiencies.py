"""Unit tests for review pipeline efficiencies, rule precision, tag classification, and DB reclassification."""

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx

from ufs_chem_pr_review_mcp.cli.sync import main as sync_main
from ufs_chem_pr_review_mcp.config import is_cloud_synced_path
from ufs_chem_pr_review_mcp.db.repository import ReviewDatabase
from ufs_chem_pr_review_mcp.ingest.classifier import (
    classify_comment,
    classify_tag,
)
from ufs_chem_pr_review_mcp.ingest.client import GitHubApiError, GitHubClient
from ufs_chem_pr_review_mcp.ingest.stack_resolver import (
    collect_submodule_ci_status,
    format_submodule_ci_markdown,
)
from ufs_chem_pr_review_mcp.models.common import (
    DiffFollowUpStatus,
    ReviewCategory,
    SupportedLanguage,
)
from ufs_chem_pr_review_mcp.models.local_review import (
    parse_review_markdown_findings,
)
from ufs_chem_pr_review_mcp.rules.ponytail import evaluate_ponytail_rules
from ufs_chem_pr_review_mcp.rules.ufs_chem import (
    _strip_fortran_comment,
    evaluate_ufs_chem_rules,
)
from ufs_chem_pr_review_mcp.server import create_mcp_server


def test_strip_fortran_comment_respects_quotes() -> None:
    assert _strip_fortran_comment("  !! (ESMF 8.9.1)").strip() == ""
    assert (
        _strip_fortran_comment("  rate = 1.0_rk ! ESMF 8.9.1").strip()
        == "rate = 1.0_rk"
    )
    assert (
        _strip_fortran_comment('  msg = "ESMF 8.9.1 ! keep" ! trailing 2.5').strip()
        == 'msg = "ESMF 8.9.1 ! keep"'
    )
    assert _strip_fortran_comment("  msg = 'a ! b' ! drop").strip() == "msg = 'a ! b'"


def test_ufs_chem_ignores_fortran_comments_for_single_precision() -> None:
    diff_hunk = """@@ -370,3 +370,5 @@
+  !! (NUOPC_FreeFormatDef.F90, ESMF 8.9.1). Without a CECE component nothing is added.
+  rate = 1.0_rk ! version 8.9
"""
    findings = evaluate_ufs_chem_rules(
        "protos/met_catchem/proto_driver.F90", diff_hunk, SupportedLanguage.FORTRAN
    )
    assert not any(f.rule_name == "single_precision_literal" for f in findings)


def test_ponytail_ignores_prose_comments_but_catches_commented_code() -> None:
    prose_diff = """@@ -180,2 +180,6 @@
+# for anything run outside a build tree.
+# if the user passes a custom flag
+# do not edit this generated file
+# call this helper after build
"""
    prose_findings = evaluate_ponytail_rules(
        "Dockerfile", prose_diff, SupportedLanguage.DOCKERFILE
    )
    assert prose_findings == []

    code_diff = """@@ -10,1 +10,5 @@
+# for i in range(10):
+# def legacy_helper(x):
+! call old_subroutine(a, b)
+! do i = 1, n
"""
    code_findings = evaluate_ponytail_rules(
        "src/mod.F90", code_diff, SupportedLanguage.FORTRAN
    )
    assert len(code_findings) == 4


def test_classify_tag_and_comment_precedence() -> None:
    assert classify_tag(None) is None
    assert classify_tag("   ") is None
    assert classify_tag("[unknown-slug]") is None
    assert classify_tag("[architecture / validation]") == ReviewCategory.CORRECTNESS
    assert classify_tag("[delete / deduplicate]") == ReviewCategory.OVERENGINEERING
    assert classify_tag("[governance / submodules]") == ReviewCategory.BUILD_PACKAGING
    assert classify_tag("[docs / nit]") == ReviewCategory.STYLE_DOCS
    assert classify_tag("[defect / physics]") == ReviewCategory.CHEMISTRY_PHYSICS

    # Explicit tag overrides domain keywords in body
    cat, _ = classify_comment(
        "CATChem emission config validation fails for cece.only",
        path="tools/ladder.py",
        tag="[architecture / validation]",
    )
    assert cat == ReviewCategory.CORRECTNESS

    # Structured header in stored local-review body overrides domain keywords
    cat_hdr, _ = classify_comment(
        "**[P2 - Moderate] Ladder check**\n\n**Validation: emission mismatch**\nDetails.",
        path="tools/ladder.py",
    )
    assert cat_hdr == ReviewCategory.CORRECTNESS

    # Non-physics file mentioning "emission" without strong physics keywords is not CHEMISTRY_PHYSICS
    cat_py, _ = classify_comment(
        "Avoid deleting emission config files prematurely",
        path="tools/gen_configs.py",
    )
    assert cat_py != ReviewCategory.CHEMISTRY_PHYSICS

    # Fortran file mentioning "emission" still classifies as CHEMISTRY_PHYSICS
    cat_f90, _ = classify_comment(
        "Check emission flux scaling in kernel",
        path="src/chem_emis.F90",
    )
    assert cat_f90 == ReviewCategory.CHEMISTRY_PHYSICS

    # Strong physics keyword on any file still classifies as CHEMISTRY_PHYSICS
    cat_strong, _ = classify_comment(
        "Check mw unit conversion in python script",
        path="tools/convert.py",
    )
    assert cat_strong == ReviewCategory.CHEMISTRY_PHYSICS


def test_parse_review_markdown_findings_uses_tag_and_header() -> None:
    md = """## 5. Detailed Findings

### [P2] Rung allows cece.only with CHM
- **Location**: `tools/ladder.py:225-229`
- **Recommended Post Location**: Inline on `tools/ladder.py` (lines `225-229`)
- **Tag**: `[architecture / validation]` | Lines affected: 5 lines
- **Summary**: Prevent invalid cece.only combinations.

**Validation: cece.only breaks emission imports**

CATChem expects all emission imports.

### [P2] Unstructured header fallback
- **Location**: `tools/gen_configs.py:435`

**Error Handling: torn output directory**

Emission files remain mixed on error.
"""
    parsed = parse_review_markdown_findings(md)
    assert len(parsed) == 2
    assert parsed[0].category == ReviewCategory.CORRECTNESS
    assert parsed[1].category == ReviewCategory.CORRECTNESS


def test_is_cloud_synced_path() -> None:
    assert is_cloud_synced_path(None) is False
    assert is_cloud_synced_path(Path("/tmp/local_reviews.sqlite3")) is False
    assert (
        is_cloud_synced_path(
            Path("/Users/test/Library/CloudStorage/Dropbox/backup/reviews.sqlite3")
        )
        is True
    )
    assert is_cloud_synced_path(Path("/Users/test/OneDrive/reviews.sqlite3")) is True


def test_db_reclassify_and_latest_timestamp(tmp_path: Path) -> None:
    db_file = tmp_path / "reviews.sqlite3"
    db = ReviewDatabase(db_file, create_if_missing=True)
    db.init_schema()

    assert db.get_latest_comment_timestamp("org/repo") is None

    db.upsert_repository("org/repo", "https://github.com/org/repo")
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    db.upsert_pull_request(
        repo_name="org/repo",
        pr_number=33,
        title="feat: test",
        author_login="author",
        state="open",
        created_at=now,
        updated_at=now,
        merged_at=None,
        base_sha="a" * 40,
        head_sha="b" * 40,
    )
    # Intentionally insert a misclassified row (stored as chemistry_physics on a Python file)
    db.insert_review_comment(
        repo_name="org/repo",
        pr_number=33,
        comment_node_id="local-review:org/repo#33:tools/ladder.py:229:1234567890ab",
        author_login="antigravity-review",
        author_association="LOCAL_REVIEW",
        body="**[P2 - Moderate] Check**\n\n**Validation: cece.only mismatch**\nEmission imports.",
        path="tools/ladder.py",
        line=229,
        original_line=229,
        start_line=None,
        side="RIGHT",
        diff_hunk=None,
        language=SupportedLanguage.PYTHON,
        category=ReviewCategory.CHEMISTRY_PHYSICS,
        criticality=3,
        has_diff_followup=False,
        diff_followup_status=DiffFollowUpStatus.NO_RESPONSE,
        created_at=now,
        updated_at=now,
    )
    # Insert an already-accurate row
    db.insert_review_comment(
        repo_name="org/repo",
        pr_number=33,
        comment_node_id="gh-1",
        author_login="peer",
        author_association="MEMBER",
        body="Minor typo in comment",
        path="README.md",
        line=10,
        original_line=10,
        start_line=None,
        side="RIGHT",
        diff_hunk=None,
        language=SupportedLanguage.MARKDOWN,
        category=ReviewCategory.STYLE_DOCS,
        criticality=1,
        has_diff_followup=False,
        diff_followup_status=DiffFollowUpStatus.NO_RESPONSE,
        created_at=now,
        updated_at=now,
    )

    assert db.get_latest_comment_timestamp("org/repo") is not None

    dry = db.reclassify_comments(dry_run=True)
    assert dry.dry_run is True
    assert dry.total_scanned == 2
    assert dry.changed_count == 1
    assert dry.transitions == {"chemistry_physics -> correctness": 1}

    applied = db.reclassify_comments(dry_run=False)
    assert applied.dry_run is False
    assert applied.changed_count == 1

    # Idempotent second run
    second = db.reclassify_comments(dry_run=False)
    assert second.changed_count == 0


def test_cli_reclassify_paths_and_cloud_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_DB_PATH", raising=False)

    # Missing DB path exits 1
    with pytest.raises(SystemExit) as exc1:
        sync_main(["--reclassify"])
    assert exc1.value.code == 1

    # Nonexistent DB file exits 1
    with pytest.raises(SystemExit) as exc2:
        sync_main(["--reclassify", "--db", str(tmp_path / "missing.sqlite3")])
    assert exc2.value.code == 1

    # Create a DB inside a simulated Dropbox path
    dropbox_dir = tmp_path / "Dropbox" / "backup"
    dropbox_dir.mkdir(parents=True)
    cloud_db = dropbox_dir / "reviews.sqlite3"
    db = ReviewDatabase(cloud_db, create_if_missing=True)
    db.init_schema()
    db.upsert_repository("org/repo", "https://github.com/org/repo")
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    db.upsert_pull_request(
        repo_name="org/repo",
        pr_number=1,
        title="t",
        author_login="a",
        state="open",
        created_at=now,
        updated_at=now,
        merged_at=None,
        base_sha="a" * 40,
        head_sha="b" * 40,
    )
    db.insert_review_comment(
        repo_name="org/repo",
        pr_number=1,
        comment_node_id="local-review:org/repo#1:tools/x.py:1:abcdef123456",
        author_login="bot",
        author_association="LOCAL_REVIEW",
        body="**Validation: bad config**\nemission",
        path="tools/x.py",
        line=1,
        original_line=1,
        start_line=None,
        side="RIGHT",
        diff_hunk=None,
        language=SupportedLanguage.PYTHON,
        category=ReviewCategory.CHEMISTRY_PHYSICS,
        criticality=3,
        has_diff_followup=False,
        diff_followup_status=DiffFollowUpStatus.NO_RESPONSE,
        created_at=now,
        updated_at=now,
    )

    # Refuses live write to cloud-synced DB without --allow-cloud-write
    assert sync_main(["--reclassify", "--db", str(cloud_db)]) == 1

    # Dry-run on cloud-synced DB succeeds
    assert sync_main(["--reclassify", "--dry-run", "--db", str(cloud_db)]) == 0

    # Live write with --allow-cloud-write succeeds
    assert (
        sync_main(["--reclassify", "--allow-cloud-write", "--db", str(cloud_db)]) == 0
    )


@respx.mock
def test_client_commit_ci_endpoints() -> None:
    base = "https://api.github.com"
    sha = "a" * 40
    respx.get(f"{base}/repos/org/repo/commits/{sha}/check-runs").mock(
        return_value=httpx.Response(
            200,
            json={
                "check_runs": [
                    {"name": "ci", "status": "completed", "conclusion": "success"}
                ]
            },
        )
    )
    respx.get(f"{base}/repos/org/repo/actions/runs").mock(
        return_value=httpx.Response(
            200,
            json={
                "workflow_runs": [
                    {"name": "wf", "status": "completed", "conclusion": "success"}
                ]
            },
        )
    )
    respx.get(f"{base}/repos/org/repo/commits/{sha}/status").mock(
        return_value=httpx.Response(200, json={"state": "success", "statuses": []})
    )

    client = GitHubClient(token="tok")
    try:
        assert len(client.get_commit_check_runs("org/repo", sha)) == 1
        assert len(client.get_commit_workflow_runs("org/repo", sha)) == 1
        assert client.get_commit_status("org/repo", sha)["state"] == "success"
    finally:
        client.close()


def test_collect_submodule_ci_status_and_markdown() -> None:
    assert format_submodule_ci_markdown([]) == "No submodules present or updated."

    old1, new1 = "1" * 40, "2" * 40
    old2, new2 = "3" * 40, "4" * 40
    old3, new3 = "5" * 40, "6" * 40

    pr_files = [
        {
            "filename": "extern/CECE",
            "patch": f"@@ -1 +1 @@\n-Subproject commit {old1}\n+Subproject commit {new1}",
        },
        {
            "filename": "extern/CECE_DUP",
            "patch": f"@@ -1 +1 @@\n-Subproject commit {old1}\n+Subproject commit {new1}",
        },
        {
            "filename": "extern/NON_GH",
            "patch": f"@@ -1 +1 @@\n-Subproject commit {old3}\n+Subproject commit {new3}",
        },
        {
            "filename": "extern/FAILING",
            "patch": f"@@ -1 +1 @@\n-Subproject commit {old3}\n+Subproject commit {new3}",
        },
        {
            "filename": "extern/RUNNING",
            "patch": f"@@ -1 +1 @@\n-Subproject commit {old3}\n+Subproject commit {new3}",
        },
        {
            "filename": "extern/UNREACH",
            "patch": f"@@ -1 +1 @@\n-Subproject commit {old3}\n+Subproject commit {new3}",
        },
    ]

    client = MagicMock(spec=GitHubClient)

    def _get_file(repo: str, path: str, ref: str) -> str:
        if repo == "org/parent":
            return (
                '[submodule "extern/CECE"]\n\tpath = extern/CECE\n\turl = https://github.com/org/CECE.git\n'
                '[submodule "extern/CECE_DUP"]\n\tpath = extern/CECE_DUP\n\turl = https://github.com/org/CECE.git\n'
                '[submodule "extern/NON_GH"]\n\tpath = extern/NON_GH\n\turl = https://gitlab.example.com/x/y.git\n'
                '[submodule "extern/FAILING"]\n\tpath = extern/FAILING\n\turl = https://github.com/org/FAILING.git\n'
                '[submodule "extern/RUNNING"]\n\tpath = extern/RUNNING\n\turl = https://github.com/org/RUNNING.git\n'
                '[submodule "extern/UNREACH"]\n\tpath = extern/UNREACH\n\turl = https://github.com/org/UNREACH.git\n'
            )
        if repo == "org/CECE":
            return '[submodule "extern/helm"]\n\tpath = extern/helm\n\turl = https://github.com/org/HELM.git\n'
        raise GitHubApiError("not found")

    def _check_runs(repo: str, sha: str) -> list[dict[str, object]]:
        if repo == "org/CECE":
            return []
        if repo == "org/HELM":
            return [{"name": "build", "status": "completed", "conclusion": "success"}]
        if repo == "org/FAILING":
            return [{"name": "test", "status": "completed", "conclusion": "failure"}]
        if repo == "org/RUNNING":
            return [{"name": "ci", "status": "in_progress", "conclusion": None}]
        raise GitHubApiError("404")

    def _workflow_runs(repo: str, sha: str) -> list[dict[str, object]]:
        return []

    def _commit_status(repo: str, sha: str) -> dict[str, object]:
        return {"state": "pending", "statuses": []}

    def _compare(repo: str, old: str, new: str) -> dict[str, object]:
        if repo == "org/CECE":
            return {
                "files": [
                    {
                        "filename": "extern/helm",
                        "patch": f"@@ -1 +1 @@\n-Subproject commit {old2}\n+Subproject commit {new2}",
                    }
                ]
            }
        raise GitHubApiError("compare failed")

    client.get_file_content.side_effect = _get_file
    client.get_commit_check_runs.side_effect = _check_runs
    client.get_commit_workflow_runs.side_effect = _workflow_runs
    client.get_commit_status.side_effect = _commit_status
    client.compare_commits.side_effect = _compare

    entries = collect_submodule_ci_status(client, "org/parent", "h" * 40, pr_files)
    by_path = {e.submodule_path: e for e in entries}
    assert "NO CI" in by_path["extern/CECE"].ci_status_summary
    assert "PASSED" in by_path["extern/CECE/extern/helm"].ci_status_summary
    assert by_path["extern/CECE/extern/helm"].depth == 2
    assert "UNREACHABLE" in by_path["extern/NON_GH"].ci_status_summary
    assert "FAILED" in by_path["extern/FAILING"].ci_status_summary
    assert by_path["extern/RUNNING"].ci_running is True
    assert "RUNNING" in by_path["extern/RUNNING"].ci_status_summary
    assert "UNREACHABLE" in by_path["extern/UNREACH"].ci_status_summary

    md_table = format_submodule_ci_markdown(entries)
    assert "`extern/CECE` (L1)" in md_table
    assert "`extern/CECE/extern/helm` (L2)" in md_table
    assert "Yes (`1` running)" in md_table

    # Test max_depth=0 early skip and missing .gitmodules error handling
    assert (
        collect_submodule_ci_status(
            client, "org/parent", "h" * 40, pr_files, max_depth=0
        )
        == []
    )
    client.get_file_content.side_effect = GitHubApiError("missing .gitmodules")
    fallback_entries = collect_submodule_ci_status(
        client, "org/parent", "h" * 40, [pr_files[0]]
    )
    assert len(fallback_entries) == 1
    assert "UNREACHABLE" in fallback_entries[0].ci_status_summary


def test_evaluate_pr_metadata_diff_output_and_submodule_ci(tmp_path: Path) -> None:
    db_file = tmp_path / "reviews.sqlite3"
    db = ReviewDatabase(db_file, create_if_missing=True)
    db.init_schema()
    mcp = create_mcp_server(db_path=db_file)
    tools = {t.name: t.fn for t in mcp._tool_manager.list_tools()}

    diff_out = tmp_path / "scratch" / "pr.diff"
    sample_diff = "diff --git a/src/a.F90 b/src/a.F90\n--- a/src/a.F90\n+++ b/src/a.F90\n@@ -1 +1 @@\n+  real(rk) :: x\n"

    with patch("ufs_chem_pr_review_mcp.server.GitHubClient") as mock_cls:
        mock_client = mock_cls.return_value
        mock_client.get_pr_diff.return_value = sample_diff
        mock_client.get_pr_comments.return_value = []
        mock_client.get_issue_comments.return_value = []
        mock_client.get_pending_review_comments.return_value = []
        mock_client.get_pull_request.return_value = {
            "base": {"sha": "a" * 40},
            "head": {"sha": "b" * 40},
        }
        mock_client.get_pr_files.return_value = [
            {
                "filename": "src/a.F90",
                "status": "modified",
                "additions": 1,
                "deletions": 0,
            }
        ]

        res_str = tools["evaluate_pr"](
            pr_url="https://github.com/org/repo/pull/33",
            output_format="json",
            include_diff=False,
            diff_output_path=str(diff_out),
            include_submodule_ci=True,
        )
        data = json.loads(res_str)
        assert data["base_sha"] == "a" * 40
        assert data["head_sha"] == "b" * 40
        assert data["diff_text"] is None
        assert data["diff_output_path"] == str(diff_out.resolve())
        assert diff_out.read_text(encoding="utf-8") == sample_diff
        assert len(data["changed_files"]) == 1
        assert data["changed_files"][0]["path"] == "src/a.F90"
        assert data["submodule_ci_markdown"] == "No submodules present or updated."
        assert data["db_path"] == str(db_file)
        assert data["is_cloud_synced"] is False

        # Verify get_repo_review_stats includes unified DB metadata
        stats = json.loads(tools["get_repo_review_stats"](repo="org/repo"))
        assert stats["database_enabled"] is True
        assert stats["db_path"] == str(db_file)
        assert stats["is_cloud_synced"] is False
        assert stats["latest_indexed_at"] is None

        # Verify graceful fallback when get_pull_request and get_pr_files raise
        mock_client.get_pull_request.side_effect = GitHubApiError("boom")
        mock_client.get_pr_files.side_effect = GitHubApiError("boom")
        res_fallback = json.loads(
            tools["evaluate_pr"](
                pr_url="https://github.com/org/repo/pull/33",
                output_format="json",
            )
        )
        assert res_fallback["base_sha"] is None
        assert res_fallback["changed_files"] == []
