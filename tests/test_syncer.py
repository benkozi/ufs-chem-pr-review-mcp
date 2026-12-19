import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import respx

from ufs_chem_pr_review_mcp.db.repository import ReviewDatabase
from ufs_chem_pr_review_mcp.ingest.client import (
    GitHubApiError,
    GitHubClient,
    GitHubRateLimitError,
    resolve_github_token,
)
from ufs_chem_pr_review_mcp.ingest.syncer import (
    _extract_pr_number_from_url,
    sync_repository,
)
from ufs_chem_pr_review_mcp.models.common import RepoDomain, RepoTier


@respx.mock
def test_github_client_get_pull_requests() -> None:
    client = GitHubClient(token="mock_token")
    respx.get("https://api.github.com/repos/ufs-community/CATChem/pulls").respond(
        json=[
            {
                "number": 42,
                "title": "Fix SOA reaction rate",
                "user": {"login": "dev1"},
                "state": "open",
                "base": {"sha": "base123"},
                "head": {"sha": "head456"},
                "created_at": "2026-10-01T00:00:00Z",
                "updated_at": "2026-10-02T00:00:00Z",
                "merged_at": None,
            }
        ]
    )
    prs = client.get_pull_requests("ufs-community/CATChem")
    assert len(prs) == 1
    assert prs[0]["number"] == 42
    assert prs[0]["title"] == "Fix SOA reaction rate"


@respx.mock
def test_github_client_get_pr_diff_standard() -> None:
    client = GitHubClient(token=None)
    mock_diff = "diff --git a/test.py b/test.py\n+x = 1"
    respx.get("https://api.github.com/repos/test/repo/pulls/1").respond(
        text=mock_diff,
        headers={"content-type": "application/vnd.github.v3.diff"},
    )
    diff = client.get_pr_diff("test/repo", 1)
    assert diff == mock_diff


@respx.mock
def test_github_client_get_pr_diff_fallback_large() -> None:
    client = GitHubClient(token=None)
    # Return 406 or too large on standard diff endpoint
    respx.get("https://api.github.com/repos/test/repo/pulls/1").respond(
        status_code=406,
        text="diff is too large",
    )
    # Fallback endpoint /pulls/1/files
    respx.get("https://api.github.com/repos/test/repo/pulls/1/files").respond(
        json=[
            {
                "filename": "src/module.F90",
                "patch": "@@ -1,1 +1,2 @@\n+x = 1\n",
            }
        ]
    )
    diff = client.get_pr_diff("test/repo", 1)
    assert "diff --git a/src/module.F90 b/src/module.F90" in diff
    assert "+x = 1" in diff


@respx.mock
def test_github_client_rate_limit_error() -> None:
    client = GitHubClient(token=None)
    respx.get("https://api.github.com/repos/test/repo/pulls").respond(
        status_code=403,
        json={"message": "API rate limit exceeded"},
    )
    with pytest.raises(GitHubApiError) as exc_info:
        client.get_pull_requests("test/repo")
    assert "rate limit" in str(exc_info.value).lower()


@respx.mock
def test_github_client_get_issue_and_review_comments() -> None:
    client = GitHubClient(token="mock_token")

    # Issue comments
    respx.get("https://api.github.com/repos/test/repo/issues/1/comments").respond(
        json=[{"id": 101, "body": "Discussion note", "user": {"login": "dev1"}}]
    )
    comments = client.get_issue_comments("test/repo", 1)
    assert len(comments) == 1
    assert comments[0]["id"] == 101

    # PR reviews
    respx.get("https://api.github.com/repos/test/repo/pulls/1/reviews").respond(
        json=[{"id": 201, "state": "PENDING", "user": {"login": "reviewer1"}}]
    )
    reviews = client.get_pr_reviews("test/repo", 1)
    assert len(reviews) == 1
    assert reviews[0]["state"] == "PENDING"

    # Review comments
    respx.get(
        "https://api.github.com/repos/test/repo/pulls/1/reviews/201/comments"
    ).respond(
        json=[{"id": 301, "body": "Draft finding", "path": "test.F90", "line": 5}]
    )
    rev_comments = client.get_review_comments("test/repo", 1, 201)
    assert len(rev_comments) == 1
    assert rev_comments[0]["id"] == 301

    # Pending review comments aggregation
    pending = client.get_pending_review_comments("test/repo", 1)
    assert len(pending) == 1
    assert pending[0]["is_pending"] is True
    assert pending[0]["review_id"] == 201


@respx.mock
def test_github_client_get_pending_review_comments_errors() -> None:
    client = GitHubClient(token="mock_token")

    # Reviews failure should return empty list gracefully
    respx.get("https://api.github.com/repos/test/repo/pulls/2/reviews").respond(
        status_code=500, text="Internal Error"
    )
    assert client.get_pending_review_comments("test/repo", 2) == []

    # Review comments failure on a specific review should log and continue
    respx.get("https://api.github.com/repos/test/repo/pulls/3/reviews").respond(
        json=[{"id": 501, "state": "PENDING"}, {"id": 502, "state": "COMMENTED"}]
    )
    respx.get(
        "https://api.github.com/repos/test/repo/pulls/3/reviews/501/comments"
    ).respond(status_code=500, text="Failed to fetch comments")
    assert client.get_pending_review_comments("test/repo", 3) == []


@respx.mock
def test_sync_repository_end_to_end(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()

    client = GitHubClient(token="mock_token")

    # Mock PRs
    respx.get("https://api.github.com/repos/ufs-community/CATChem/pulls").respond(
        json=[
            {
                "number": 10,
                "title": "Add aerosol scheme",
                "user": {"login": "author_user"},
                "state": "open",
                "base": {"sha": "b1"},
                "head": {"sha": "h1"},
                "created_at": "2026-10-01T12:00:00Z",
                "updated_at": "2026-10-02T12:00:00Z",
                "merged_at": None,
            }
        ]
    )

    # Mock bulk repo comments
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/comments"
    ).respond(
        json=[
            {
                "id": 999,
                "node_id": "PRRC_999",
                "pull_request_url": "https://api.github.com/repos/ufs-community/CATChem/pulls/10",
                "user": {"login": "reviewer_user"},
                "author_association": "MEMBER",
                "body": "Missing molecular weight normalization in ppm to kg/kg conversion",
                "path": "chem/aerosol.F90",
                "line": 45,
                "original_line": 45,
                "start_line": None,
                "side": "RIGHT",
                "diff_hunk": "@@ -40,10 +40,10 @@",
                "created_at": "2026-10-01T14:00:00Z",
                "updated_at": "2026-10-01T14:00:00Z",
            }
        ]
    )

    # Mock commits for diff follow-up tracking
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/10/commits"
    ).respond(
        json=[
            {
                "sha": "c2",
                "commit": {"committer": {"date": "2026-10-02T10:00:00Z"}},
            }
        ]
    )
    respx.get("https://api.github.com/repos/ufs-community/CATChem/commits/c2").respond(
        json={
            "files": [
                {
                    "filename": "chem/aerosol.F90",
                    "patch": "@@ -40,10 +40,12 @@\n+   mw_ratio = mw_spec / 28.964\n",
                }
            ]
        }
    )

    synced_count = sync_repository(
        client=client,
        db=db,
        repo_name="ufs-community/CATChem",
        repo_url="https://github.com/ufs-community/CATChem",
        default_branch="develop",
    )
    assert synced_count == 1

    comments = db.get_review_comments_for_pr("ufs-community/CATChem", 10)
    assert len(comments) == 1
    assert comments[0].comment_node_id == "PRRC_999"
    assert comments[0].has_diff_followup is True


@respx.mock
def test_github_client_forbidden_error() -> None:
    client = GitHubClient(token=None)
    respx.get("https://api.github.com/repos/test/repo/pulls").respond(
        status_code=403,
        text="Resource access restricted",
    )
    with pytest.raises(GitHubApiError) as exc_info:
        client.get_pull_requests("test/repo")
    assert "Forbidden (403)" in str(exc_info.value)
    client.close()


@respx.mock
def test_github_client_server_error() -> None:
    client = GitHubClient(token=None)
    respx.get("https://api.github.com/repos/test/repo/pulls").respond(
        status_code=500,
        text="Internal Server Error",
    )
    with pytest.raises(GitHubApiError) as exc_info:
        client.get_pull_requests("test/repo")
    assert "GitHub API error 500" in str(exc_info.value)
    client.close()


def test_parse_patch_lines_deletions_and_context() -> None:
    from ufs_chem_pr_review_mcp.ingest.syncer import _parse_patch_lines

    patch = "@@ -10,5 +10,6 @@\n context_line\n-deleted_line\n+added_line\n"
    added, deleted = _parse_patch_lines(patch)
    assert added == [11]
    assert deleted == [11]


@respx.mock
def test_sync_repository_no_comments(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    client = GitHubClient(token="mock_token")

    respx.get("https://api.github.com/repos/test/repo/pulls").respond(
        json=[
            {
                "number": 1,
                "title": "Clean PR",
                "user": {"login": "dev"},
                "state": "open",
                "base": {"sha": "b1"},
                "head": {"sha": "h1"},
                "created_at": "2026-10-01T00:00:00Z",
                "updated_at": "2026-10-01T00:00:00Z",
                "merged_at": None,
            }
        ]
    )
    respx.get("https://api.github.com/repos/test/repo/pulls/comments").respond(json=[])

    synced = sync_repository(client, db, "test/repo", "https://github.com/test/repo")
    assert synced == 0


@respx.mock
def test_sync_repository_commit_detail_failure(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    client = GitHubClient(token="mock_token")

    respx.get("https://api.github.com/repos/test/repo/pulls").respond(
        json=[
            {
                "number": 5,
                "title": "PR with broken commit lookup",
                "user": {"login": "dev"},
                "state": "open",
                "base": {"sha": "b1"},
                "head": {"sha": "h1"},
                "created_at": "2026-10-01T10:00:00Z",
                "updated_at": "2026-10-02T10:00:00Z",
                "merged_at": None,
            }
        ]
    )
    respx.get("https://api.github.com/repos/test/repo/pulls/comments").respond(
        json=[
            {
                "id": 101,
                "node_id": "C101",
                "pull_request_url": "https://api.github.com/repos/test/repo/pulls/5",
                "user": {"login": "rev"},
                "author_association": "MEMBER",
                "body": "Fix this",
                "path": "file.py",
                "line": 5,
                "created_at": "2026-10-01T11:00:00Z",
                "updated_at": "2026-10-01T11:00:00Z",
            }
        ]
    )
    respx.get("https://api.github.com/repos/test/repo/pulls/5/commits").respond(
        json=[
            {
                "sha": "failsha",
                "commit": {"author": {"date": "2026-10-01T12:00:00Z"}},
            }
        ]
    )
    # Commit detail endpoint returns 500 error
    respx.get("https://api.github.com/repos/test/repo/commits/failsha").respond(
        status_code=500,
        text="Commit error",
    )

    synced = sync_repository(client, db, "test/repo", "https://github.com/test/repo")
    assert synced == 1


def test_resolve_github_token_explicit() -> None:
    assert resolve_github_token("explicit_tok") == "explicit_tok"
    assert resolve_github_token("   spaced_tok   ") == "spaced_tok"


def test_resolve_github_token_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UFS_PR_REVIEW_GITHUB_TOKEN", "ufs_token")
    monkeypatch.setenv("GITHUB_TOKEN", "gh_token")
    assert resolve_github_token() == "ufs_token"

    monkeypatch.delenv("UFS_PR_REVIEW_GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "gh_token")
    assert resolve_github_token() == "gh_token"


def test_resolve_github_token_gh_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    monkeypatch.setattr(
        "shutil.which", lambda cmd: "/usr/local/bin/gh" if cmd == "gh" else None
    )

    class MockCompletedProcess:
        returncode = 0
        stdout = "gh_token_123\n"
        stderr = ""

    monkeypatch.setattr(
        "subprocess.run",
        lambda *args, **kwargs: MockCompletedProcess(),
    )
    assert resolve_github_token() == "gh_token_123"


def test_resolve_github_token_gh_cli_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    monkeypatch.setattr("shutil.which", lambda cmd: "/usr/local/bin/gh")

    class MockFailedProcess:
        returncode = 1
        stdout = ""
        stderr = "not logged in"

    monkeypatch.setattr(
        "subprocess.run",
        lambda *args, **kwargs: MockFailedProcess(),
    )
    assert resolve_github_token() is None


def test_resolve_github_token_gh_cli_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    monkeypatch.setattr("shutil.which", lambda cmd: "/usr/local/bin/gh")

    def mock_raise(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="gh", timeout=5.0)

    monkeypatch.setattr("subprocess.run", mock_raise)
    assert resolve_github_token() is None


def test_resolve_github_token_no_gh_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr("shutil.which", lambda cmd: None)
    assert resolve_github_token() is None


def test_extract_pr_number_from_url() -> None:
    assert (
        _extract_pr_number_from_url(
            "https://api.github.com/repos/ufs-community/ufs-weather-model/pulls/3472"
        )
        == 3472
    )
    assert _extract_pr_number_from_url(None) is None
    assert _extract_pr_number_from_url("https://api.github.com/invalid") is None


@respx.mock
def test_github_client_pagination_max_items_and_pacing() -> None:
    sleeps: list[float] = []
    client = GitHubClient(
        token="tok",
        request_delay=0.2,
        max_requests_per_hour=400,
        sleep_fn=sleeps.append,
    )
    respx.get(
        "https://api.github.com/repos/test/repo/pulls",
        params={
            "state": "all",
            "sort": "updated",
            "direction": "desc",
            "per_page": 100,
        },
    ).respond(
        json=[{"number": 1}, {"number": 2}],
        headers={
            "Link": '<https://api.github.com/repos/test/repo/pulls?page=2>; rel="next"',
            "X-RateLimit-Remaining": "4500",
        },
    )
    respx.get("https://api.github.com/repos/test/repo/pulls?page=2").respond(
        json=[{"number": 3}, {"number": 4}],
        headers={"X-RateLimit-Remaining": "4499"},
    )
    prs = client.get_pull_requests("test/repo", max_items=3)
    assert [p["number"] for p in prs] == [1, 2, 3]
    # Second request should have slept 3600/400 = 9.0s
    assert sleeps == [9.0]


@respx.mock
def test_github_client_reserve_floor_wait_and_fail() -> None:
    sleeps: list[float] = []
    # Wait mode: sleeps in 30s chunks until reset + 5s
    wait_client = GitHubClient(
        token="tok",
        rate_limit_reserve=500,
        wait_on_rate_limit=True,
        sleep_fn=sleeps.append,
        now_fn=lambda: 1000.0,
    )
    respx.get("https://api.github.com/repos/test/repo/pulls").respond(
        json=[],
        headers={"X-RateLimit-Remaining": "500", "X-RateLimit-Reset": "1065"},
    )
    assert wait_client.get_pull_requests("test/repo") == []
    # 1065 - 1000 + 5 = 70s -> chunks [30.0, 30.0, 10.0]
    assert sleeps == [30.0, 30.0, 10.0]

    # Fail-fast mode: raises GitHubRateLimitError
    fail_client = GitHubClient(
        token="tok",
        rate_limit_reserve=500,
        wait_on_rate_limit=False,
        sleep_fn=sleeps.append,
        now_fn=lambda: 1000.0,
    )
    with pytest.raises(GitHubRateLimitError) as exc_info:
        fail_client.get_pull_requests("test/repo")
    assert exc_info.value.reset_at == 1065.0


@respx.mock
def test_github_client_invalid_rate_limit_headers_ignored() -> None:
    client = GitHubClient(token="tok")
    respx.get("https://api.github.com/repos/test/repo/pulls").respond(
        json=[],
        headers={"X-RateLimit-Remaining": "not_an_int"},
    )
    assert client.get_pull_requests("test/repo") == []

    respx.get("https://api.github.com/repos/test/repo/pulls/1/comments").respond(
        json=[],
        headers={"X-RateLimit-Remaining": "900", "X-RateLimit-Reset": "bad_float"},
    )
    assert client.get_pr_comments("test/repo", 1) == []


@respx.mock
def test_github_client_secondary_rate_limit_retry_and_primary_reset() -> None:
    sleeps: list[float] = []
    client = GitHubClient(
        token="tok",
        max_retries=2,
        max_retry_wait_seconds=120.0,
        sleep_fn=sleeps.append,
        now_fn=lambda: 1000.0,
    )
    route = respx.get("https://api.github.com/repos/test/repo/pulls")
    route.side_effect = [
        respx.MockResponse(
            status_code=429,
            headers={"Retry-After": "20"},
            text="You have exceeded a secondary rate limit",
        ),
        respx.MockResponse(
            status_code=403,
            headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1010"},
            text="API rate limit exceeded",
        ),
        respx.MockResponse(status_code=200, json=[{"number": 7}]),
    ]
    prs = client.get_pull_requests("test/repo")
    assert prs == [{"number": 7}]
    # First retry: Retry-After=20s; second retry: (1010-1000)+5 = 15s
    assert sleeps == [20.0, 15.0]

    # Invalid Retry-After header falls back to exponential backoff
    sleeps.clear()
    route2 = respx.get("https://api.github.com/repos/test/repo/pulls/comments")
    route2.side_effect = [
        respx.MockResponse(
            status_code=403,
            headers={"Retry-After": "invalid"},
            text="secondary rate limit",
        ),
        respx.MockResponse(status_code=200, json=[]),
    ]
    assert (
        client.get_repo_pull_comments("test/repo", since="2026-01-01T00:00:00Z") == []
    )
    assert sleeps == [15.0]


@respx.mock
def test_github_client_check_response_rate_limit_direct() -> None:
    # Exercise _check_response rate-limit branch directly (used by non-_get methods like DELETE)
    client = GitHubClient(token="tok")
    respx.delete("https://api.github.com/repos/test/repo/pulls/1/reviews/99").respond(
        status_code=403, text="API rate limit exceeded"
    )
    with pytest.raises(GitHubRateLimitError):
        client.delete_pending_review("test/repo", 1, 99)


@respx.mock
def test_sync_repository_incremental_early_stop_and_bulk_skip(
    tmp_db_path: Path,
) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    client = GitHubClient(token="tok")

    # Seed repo with 6 closed PRs and a last_synced_at
    db.upsert_repository(
        "ufs-community/ufs-weather-model",
        "https://github.com/ufs-community/ufs-weather-model",
        "develop",
        domain=RepoDomain.COUPLING,
        tier=RepoTier.ECOSYSTEM,
    )
    t_old = datetime(2026, 10, 1, tzinfo=timezone.utc)
    for pr_num in range(1, 7):
        db.upsert_pull_request(
            "ufs-community/ufs-weather-model",
            pr_num,
            f"PR {pr_num}",
            "dev",
            "closed",
            "b",
            "h",
            t_old,
            t_old,
        )
    db.update_repo_synced_at(
        "ufs-community/ufs-weather-model",
        datetime(2026, 10, 2, tzinfo=timezone.utc),
    )

    # Return 6 unchanged closed PRs -> should early-stop at 5th unchanged PR
    respx.get(
        "https://api.github.com/repos/ufs-community/ufs-weather-model/pulls"
    ).respond(
        json=[
            {
                "number": pr_num,
                "title": f"PR {pr_num}",
                "user": {"login": "dev"},
                "state": "closed",
                "base": {"sha": "b"},
                "head": {"sha": "h"},
                "created_at": "2026-10-01T00:00:00Z",
                "updated_at": "2026-10-01T00:00:00Z",
                "merged_at": None,
            }
            for pr_num in range(6, 0, -1)
        ]
    )
    # Bulk comments include one for unsynced PR #999 (skipped) and one for PR #1
    respx.get(
        "https://api.github.com/repos/ufs-community/ufs-weather-model/pulls/comments"
    ).respond(
        json=[
            {
                "id": 1,
                "node_id": "C_UNSYNCED",
                "pull_request_url": "https://api.github.com/repos/ufs-community/ufs-weather-model/pulls/999",
                "user": {"login": "rev"},
                "author_association": "MEMBER",
                "body": "Ignored",
                "path": "a.F90",
                "line": 1,
                "created_at": "2026-10-02T01:00:00Z",
                "updated_at": "2026-10-02T01:00:00Z",
            },
            {
                "id": 2,
                "node_id": "C_VALID",
                "pull_request_url": "https://api.github.com/repos/ufs-community/ufs-weather-model/pulls/1",
                "user": {"login": "rev"},
                "author_association": "MEMBER",
                "body": "Check CMakeLists",
                "path": "CMakeLists.txt",
                "line": 5,
                "created_at": "2026-10-02T01:00:00Z",
                "updated_at": "2026-10-02T01:00:00Z",
            },
        ]
    )

    synced = sync_repository(
        client,
        db,
        "ufs-community/ufs-weather-model",
        "https://github.com/ufs-community/ufs-weather-model",
        "develop",
        domain=RepoDomain.COUPLING,
        tier=RepoTier.ECOSYSTEM,
    )
    assert synced == 1
    comments = db.get_review_comments_for_pr("ufs-community/ufs-weather-model", 1)
    assert len(comments) == 1
    # Ecosystem tier skips follow-up diffs by default
    assert comments[0].has_diff_followup is False


@respx.mock
def test_sync_repository_bounded_per_pr_and_expanding_cap(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    client = GitHubClient(token="tok")

    # 1) Fresh bounded sync (max_prs=2) uses per-PR comments endpoint
    respx.get("https://api.github.com/repos/test/repo/pulls").respond(
        json=[
            {
                "number": 2,
                "title": "PR 2",
                "user": {"login": "dev"},
                "state": "closed",
                "base": {"sha": "b"},
                "head": {"sha": "h"},
                "created_at": "2026-10-02T00:00:00Z",
                "updated_at": "2026-10-02T00:00:00Z",
                "merged_at": None,
            }
        ]
    )
    respx.get("https://api.github.com/repos/test/repo/pulls/2/comments").respond(
        json=[]
    )
    assert (
        sync_repository(
            client,
            db,
            "test/repo",
            "https://github.com/test/repo",
            max_prs=2,
            skip_followup_diffs=True,
        )
        == 0
    )

    # 2) Expand cap (max_prs=5) discovers older PR #1 (< last_synced_at) -> fetches its comments per-PR
    respx.get("https://api.github.com/repos/test/repo/pulls").respond(
        json=[
            {
                "number": 2,
                "title": "PR 2",
                "user": {"login": "dev"},
                "state": "closed",
                "base": {"sha": "b"},
                "head": {"sha": "h"},
                "created_at": "2026-10-02T00:00:00Z",
                "updated_at": "2026-10-02T00:00:00Z",
                "merged_at": None,
            },
            {
                "number": 1,
                "title": "PR 1",
                "user": {"login": "dev"},
                "state": "closed",
                "base": {"sha": "b"},
                "head": {"sha": "h"},
                "created_at": "2026-09-01T00:00:00Z",
                "updated_at": "2026-09-01T00:00:00Z",
                "merged_at": None,
            },
        ]
    )
    respx.get("https://api.github.com/repos/test/repo/pulls/comments").respond(json=[])
    respx.get("https://api.github.com/repos/test/repo/pulls/1/comments").respond(
        json=[
            {
                "id": 55,
                "node_id": "C_OLD_PR1",
                "user": {"login": "rev"},
                "author_association": "MEMBER",
                "body": "Old PR comment",
                "path": "src/a.F90",
                "line": 10,
                "created_at": "2026-09-01T01:00:00Z",
                "updated_at": "2026-09-01T01:00:00Z",
            }
        ]
    )
    synced = sync_repository(
        client,
        db,
        "test/repo",
        "https://github.com/test/repo",
        max_prs=5,
        skip_followup_diffs=True,
    )
    assert synced == 1

    # 3) If expanding PR was also in bulk grouped comments, still fetch full per-PR history
    db.upsert_repository("test/repo2", "https://github.com/test/repo2")
    db.update_repo_synced_at("test/repo2", datetime(2026, 10, 5, tzinfo=timezone.utc))
    respx.get("https://api.github.com/repos/test/repo2/pulls").respond(
        json=[
            {
                "number": 10,
                "title": "PR 10",
                "user": {"login": "dev"},
                "state": "closed",
                "base": {"sha": "b"},
                "head": {"sha": "h"},
                "created_at": "2026-09-01T00:00:00Z",
                "updated_at": "2026-09-01T00:00:00Z",
                "merged_at": None,
            }
        ]
    )
    respx.get("https://api.github.com/repos/test/repo2/pulls/comments").respond(
        json=[
            {
                "id": 77,
                "node_id": "C_BULK_10",
                "pull_request_url": "https://api.github.com/repos/test/repo2/pulls/10",
                "user": {"login": "rev"},
                "author_association": "MEMBER",
                "body": "Recent comment",
                "path": "src/b.F90",
                "line": 3,
                "created_at": "2026-10-06T00:00:00Z",
                "updated_at": "2026-10-06T00:00:00Z",
            }
        ]
    )
    respx.get("https://api.github.com/repos/test/repo2/pulls/10/comments").respond(
        json=[
            {
                "id": 76,
                "node_id": "C_OLD_10",
                "user": {"login": "rev"},
                "author_association": "MEMBER",
                "body": "Older comment missed by since=",
                "path": "src/b.F90",
                "line": 1,
                "created_at": "2026-09-02T00:00:00Z",
                "updated_at": "2026-09-02T00:00:00Z",
            },
            {
                "id": 77,
                "node_id": "C_BULK_10",
                "user": {"login": "rev"},
                "author_association": "MEMBER",
                "body": "Recent comment",
                "path": "src/b.F90",
                "line": 3,
                "created_at": "2026-10-06T00:00:00Z",
                "updated_at": "2026-10-06T00:00:00Z",
            },
        ]
    )
    assert (
        sync_repository(
            client,
            db,
            "test/repo2",
            "https://github.com/test/repo2",
            max_prs=5,
            skip_followup_diffs=True,
        )
        == 2
    )


@respx.mock
def test_sync_repository_rate_limit_preserves_watermark(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    client = GitHubClient(token="tok", wait_on_rate_limit=False)

    respx.get("https://api.github.com/repos/test/limited/pulls").respond(
        status_code=403, text="API rate limit exceeded"
    )
    synced = sync_repository(
        client, db, "test/limited", "https://github.com/test/limited"
    )
    assert synced == 0
    repo = db.get_repository("test/limited")
    assert repo is not None
    assert repo["last_synced_at"] == ""

    with pytest.raises(GitHubRateLimitError):
        sync_repository(
            client,
            db,
            "test/limited",
            "https://github.com/test/limited",
            fail_on_rate_limit=True,
        )


@respx.mock
def test_github_client_unauthenticated_default_reserve_and_get_repo_retry() -> None:
    sleeps: list[float] = []
    client = GitHubClient(token=None, sleep_fn=sleeps.append)
    # Unauthenticated quota (59/60) must NOT trip default rate_limit_reserve=0
    respx.get("https://api.github.com/repos/test/repo/pulls/1/comments").respond(
        json=[],
        headers={"X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "59"},
    )
    assert client.get_pr_comments("test/repo", 1) == []

    # Read helper get_repo_info routes through _get and retries on 429
    route = respx.get("https://api.github.com/repos/test/repo")
    route.side_effect = [
        respx.MockResponse(status_code=429, headers={"Retry-After": "10"}, text="slow"),
        respx.MockResponse(status_code=200, json={"full_name": "test/repo"}),
    ]
    assert client.get_repo_info("test/repo")["full_name"] == "test/repo"
    assert sleeps == [15.0]


@respx.mock
def test_sync_repository_lazy_pr_pagination_stops_before_page2(
    tmp_db_path: Path,
) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    client = GitHubClient(token="tok")

    db.upsert_repository("test/paged", "https://github.com/test/paged")
    t_old = datetime(2026, 10, 1, tzinfo=timezone.utc)
    for pr_num in range(1, 6):
        db.upsert_pull_request(
            "test/paged",
            pr_num,
            f"PR {pr_num}",
            "dev",
            "closed",
            "b",
            "h",
            t_old,
            t_old,
        )
    db.update_repo_synced_at("test/paged", datetime(2026, 10, 2, tzinfo=timezone.utc))

    respx.get("https://api.github.com/repos/test/paged/pulls").respond(
        json=[
            {
                "number": pr_num,
                "title": f"PR {pr_num}",
                "user": {"login": "dev"},
                "state": "closed",
                "base": {"sha": "b"},
                "head": {"sha": "h"},
                "created_at": "2026-10-01T00:00:00Z",
                "updated_at": "2026-10-01T00:00:00Z",
                "merged_at": None,
            }
            for pr_num in range(5, 0, -1)
        ],
        headers={
            "Link": '<https://api.github.com/repos/test/paged/pulls?page=2>; rel="next"'
        },
    )
    page2_route = respx.get(
        "https://api.github.com/repos/test/paged/pulls?page=2"
    ).respond(json=[])
    respx.get("https://api.github.com/repos/test/paged/pulls/comments").respond(json=[])

    sync_repository(
        client,
        db,
        "test/paged",
        "https://github.com/test/paged",
        skip_followup_diffs=True,
    )
    assert not page2_route.called


@respx.mock
def test_sync_repository_preserves_followup_and_refreshes_core_commits(
    tmp_db_path: Path,
) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    client = GitHubClient(token="tok")

    # Seed repo with PR #1 and an existing comment that has follow-up evidence
    db.upsert_repository(
        "ufs-community/CATChem", "https://github.com/ufs-community/CATChem"
    )
    t1 = datetime(2026, 10, 1, tzinfo=timezone.utc)
    db.upsert_pull_request(
        "ufs-community/CATChem", 1, "PR 1", "dev", "open", "b", "h", t1, t1
    )
    db.update_repo_synced_at(
        "ufs-community/CATChem", datetime(2026, 10, 2, tzinfo=timezone.utc)
    )

    # Incremental core sync sees PR #1 updated by a corrective commit (no comment edits in bulk)
    respx.get("https://api.github.com/repos/ufs-community/CATChem/pulls").respond(
        json=[
            {
                "number": 1,
                "title": "PR 1",
                "user": {"login": "dev"},
                "state": "open",
                "base": {"sha": "b"},
                "head": {"sha": "h2"},
                "created_at": "2026-10-01T00:00:00Z",
                "updated_at": "2026-10-03T00:00:00Z",
                "merged_at": None,
            }
        ]
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/comments"
    ).respond(json=[])
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/1/comments"
    ).respond(
        json=[
            {
                "id": 90,
                "node_id": "C_KEEP_FOLLOWUP",
                "user": {"login": "rev"},
                "author_association": "MEMBER",
                "body": "Fix unit scaling",
                "path": "src/a.F90",
                "line": 10,
                "created_at": "2026-10-01T01:00:00Z",
                "updated_at": "2026-10-01T01:00:00Z",
            }
        ]
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/1/commits"
    ).respond(
        json=[
            {"sha": "fixsha", "commit": {"committer": {"date": "2026-10-03T00:00:00Z"}}}
        ]
    )
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/commits/fixsha"
    ).respond(
        json={
            "files": [
                {"filename": "src/a.F90", "patch": "@@ -9,2 +9,2 @@\n-old\n+new\n"}
            ]
        }
    )

    assert (
        sync_repository(
            client,
            db,
            "ufs-community/CATChem",
            "https://github.com/ufs-community/CATChem",
            tier=RepoTier.CORE,
        )
        == 1
    )
    stored = db.get_review_comments_for_pr("ufs-community/CATChem", 1)
    assert stored[0].has_diff_followup is True

    # A later sync with skip_followup_diffs=True must preserve has_diff_followup=True
    respx.get(
        "https://api.github.com/repos/ufs-community/CATChem/pulls/comments"
    ).respond(
        json=[
            {
                "id": 90,
                "node_id": "C_KEEP_FOLLOWUP",
                "pull_request_url": "https://api.github.com/repos/ufs-community/CATChem/pulls/1",
                "user": {"login": "rev"},
                "author_association": "MEMBER",
                "body": "Fix unit scaling (edited)",
                "path": "src/a.F90",
                "line": 10,
                "created_at": "2026-10-01T01:00:00Z",
                "updated_at": "2026-10-04T00:00:00Z",
            }
        ]
    )
    assert (
        sync_repository(
            client,
            db,
            "ufs-community/CATChem",
            "https://github.com/ufs-community/CATChem",
            tier=RepoTier.CORE,
            skip_followup_diffs=True,
            full_resync=True,
        )
        == 1
    )
    stored_after = db.get_review_comments_for_pr("ufs-community/CATChem", 1)
    assert stored_after[0].has_diff_followup is True


@respx.mock
def test_sync_repository_interrupted_expanding_cap_retries_cleanly(
    tmp_db_path: Path,
) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    client = GitHubClient(token="tok", wait_on_rate_limit=False)

    # Seed repo with PR #2 already synced (bounded cap=1)
    db.upsert_repository("test/retry", "https://github.com/test/retry")
    t2 = datetime(2026, 10, 2, tzinfo=timezone.utc)
    db.upsert_pull_request("test/retry", 2, "PR 2", "dev", "closed", "b", "h", t2, t2)
    db.update_repo_synced_at("test/retry", datetime(2026, 10, 3, tzinfo=timezone.utc))

    prs_payload = [
        {
            "number": 2,
            "title": "PR 2",
            "user": {"login": "dev"},
            "state": "closed",
            "base": {"sha": "b"},
            "head": {"sha": "h"},
            "created_at": "2026-10-02T00:00:00Z",
            "updated_at": "2026-10-02T00:00:00Z",
            "merged_at": None,
        },
        {
            "number": 1,
            "title": "PR 1",
            "user": {"login": "dev"},
            "state": "closed",
            "base": {"sha": "b"},
            "head": {"sha": "h"},
            "created_at": "2026-09-01T00:00:00Z",
            "updated_at": "2026-09-01T00:00:00Z",
            "merged_at": None,
        },
    ]
    respx.get("https://api.github.com/repos/test/retry/pulls").respond(json=prs_payload)
    respx.get("https://api.github.com/repos/test/retry/pulls/comments").respond(json=[])

    # Run 1 (expanding to max_prs=2): interrupted by rate limit while fetching PR #1 comments
    pr1_route = respx.get("https://api.github.com/repos/test/retry/pulls/1/comments")
    pr1_route.side_effect = [
        respx.MockResponse(status_code=403, text="API rate limit exceeded"),
        respx.MockResponse(
            status_code=200,
            json=[
                {
                    "id": 88,
                    "node_id": "C_RETRY_PR1",
                    "user": {"login": "rev"},
                    "author_association": "MEMBER",
                    "body": "Recovered after retry",
                    "path": "src/a.F90",
                    "line": 5,
                    "created_at": "2026-09-01T01:00:00Z",
                    "updated_at": "2026-09-01T01:00:00Z",
                }
            ],
        ),
    ]

    assert (
        sync_repository(
            client,
            db,
            "test/retry",
            "https://github.com/test/retry",
            max_prs=2,
            skip_followup_diffs=True,
        )
        == 0
    )
    # PR #1 must NOT have been committed prematurely into pull_requests
    assert db.get_pull_request("test/retry", 1) is None

    # Run 2 (retry): PR #1 is discovered again and its comments are ingested cleanly
    assert (
        sync_repository(
            client,
            db,
            "test/retry",
            "https://github.com/test/retry",
            max_prs=2,
            skip_followup_diffs=True,
        )
        == 1
    )
    assert len(db.get_review_comments_for_pr("test/retry", 1)) == 1


@respx.mock
def test_sync_repository_rate_limit_on_commits_and_commit_detail(
    tmp_db_path: Path,
) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    client = GitHubClient(token="tok", wait_on_rate_limit=False)

    pr_payload = [
        {
            "number": 1,
            "title": "PR 1",
            "user": {"login": "dev"},
            "state": "closed",
            "base": {"sha": "b"},
            "head": {"sha": "h"},
            "created_at": "2026-10-01T00:00:00Z",
            "updated_at": "2026-10-02T00:00:00Z",
            "merged_at": None,
        }
    ]
    comment_payload = [
        {
            "id": 11,
            "node_id": "C_RL_1",
            "user": {"login": "rev"},
            "author_association": "MEMBER",
            "body": "Check units",
            "path": "src/a.F90",
            "line": 5,
            "created_at": "2026-10-01T01:00:00Z",
            "updated_at": "2026-10-01T01:00:00Z",
        }
    ]
    respx.get("https://api.github.com/repos/test/rlcore/pulls").respond(json=pr_payload)
    respx.get("https://api.github.com/repos/test/rlcore/pulls/1/comments").respond(
        json=comment_payload
    )

    # 1) Rate limit on get_pr_commits must NOT commit PR #1 into pull_requests
    commits_route = respx.get(
        "https://api.github.com/repos/test/rlcore/pulls/1/commits"
    )
    commits_route.side_effect = [
        respx.MockResponse(status_code=403, text="API rate limit exceeded"),
        respx.MockResponse(
            status_code=200,
            json=[
                {
                    "sha": "c_rl",
                    "commit": {"committer": {"date": "2026-10-02T00:00:00Z"}},
                }
            ],
        ),
    ]
    assert (
        sync_repository(
            client,
            db,
            "test/rlcore",
            "https://github.com/test/rlcore",
            max_prs=1,
            tier=RepoTier.CORE,
        )
        == 0
    )
    assert db.get_pull_request("test/rlcore", 1) is None

    # 2) Rate limit on get_commit_detail must propagate when fail_on_rate_limit=True
    respx.get("https://api.github.com/repos/test/rlcore/commits/c_rl").respond(
        status_code=403, text="API rate limit exceeded"
    )
    with pytest.raises(GitHubRateLimitError):
        sync_repository(
            client,
            db,
            "test/rlcore",
            "https://github.com/test/rlcore",
            max_prs=1,
            tier=RepoTier.CORE,
            fail_on_rate_limit=True,
        )
