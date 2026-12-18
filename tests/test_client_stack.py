"""Unit tests for paginated GitHubClient methods and review staging/submission APIs."""

import base64

import httpx
import pytest
import respx

from ufs_chem_pr_review_mcp.ingest.client import (
    GitHubClient,
    _extract_next_link,
    resolve_github_token,
)
from ufs_chem_pr_review_mcp.models.github import (
    GitHubInlineComment,
    GitHubReviewEventSubmission,
    GitHubReviewPayload,
)


def test_extract_next_link() -> None:
    assert _extract_next_link(None) is None
    assert _extract_next_link('<https://api.github.com/p?page=2>; rel="prev"') is None
    header = (
        '<https://api.github.com/repos/o/r/pulls/1/files?page=2>; rel="next", '
        '<https://api.github.com/repos/o/r/pulls/1/files?page=3>; rel="last"'
    )
    assert (
        _extract_next_link(header)
        == "https://api.github.com/repos/o/r/pulls/1/files?page=2"
    )


@respx.mock
def test_get_pr_diff_paginates_all_files_on_fallback() -> None:
    base = "https://api.github.com"
    respx.get(f"{base}/repos/org/repo/pulls/3472").mock(
        return_value=httpx.Response(406, text="diff too large")
    )
    page1_url = f"{base}/repos/org/repo/pulls/3472/files?per_page=100"
    page2_url = f"{base}/repos/org/repo/pulls/3472/files?per_page=100&page=2"
    respx.get(page1_url).mock(
        return_value=httpx.Response(
            200,
            json=[{"filename": "a.F90", "patch": "@@ -1 +1 @@\n-old\n+new"}],
            headers={"Link": f'<{page2_url}>; rel="next"'},
        )
    )
    respx.get(page2_url).mock(
        return_value=httpx.Response(
            200,
            json=[
                {"filename": "b.F90", "patch": "@@ -1 +1 @@\n-x\n+y"},
                {"filename": "binary.nc"},
            ],
        )
    )

    client = GitHubClient(token="tok")
    try:
        diff = client.get_pr_diff("org/repo", 3472)
    finally:
        client.close()

    assert "diff --git a/a.F90 b/a.F90" in diff
    assert "diff --git a/b.F90 b/b.F90" in diff
    assert "binary.nc" not in diff


@respx.mock
def test_client_stack_and_review_endpoints() -> None:
    base = "https://api.github.com"
    encoded_gm = base64.b64encode(b'[submodule "UFSATM"]\n\tpath = UFSATM\n').decode()

    respx.get(f"{base}/repos/org/repo/pulls/10").mock(
        return_value=httpx.Response(200, json={"number": 10, "state": "open"})
    )
    respx.get(f"{base}/repos/org/repo/contents/.gitmodules").mock(
        return_value=httpx.Response(
            200, json={"content": encoded_gm, "encoding": "base64"}
        )
    )
    respx.get(f"{base}/repos/org/repo/contents/plain.txt").mock(
        return_value=httpx.Response(200, json={"content": "hello", "encoding": "utf-8"})
    )
    respx.get(f"{base}/repos/fork/repo").mock(
        return_value=httpx.Response(
            200, json={"fork": True, "parent": {"full_name": "org/repo"}}
        )
    )
    respx.get(f"{base}/repos/org/repo/commits/abc123/pulls").mock(
        return_value=httpx.Response(200, json=[{"number": 10}])
    )
    respx.get(f"{base}/repos/org/repo/pulls").mock(
        return_value=httpx.Response(200, json=[{"number": 10}])
    )
    respx.get(f"{base}/repos/org/repo/compare/old...new").mock(
        return_value=httpx.Response(200, json={"files": []})
    )
    respx.get(f"{base}/user").mock(
        return_value=httpx.Response(200, json={"login": "reviewer1"})
    )
    respx.post(f"{base}/repos/org/repo/pulls/10/reviews").mock(
        return_value=httpx.Response(200, json={"id": 555, "state": "PENDING"})
    )
    respx.delete(f"{base}/repos/org/repo/pulls/10/reviews/555").mock(
        return_value=httpx.Response(200, json={"id": 555})
    )
    respx.post(f"{base}/repos/org/repo/pulls/10/reviews/555/events").mock(
        return_value=httpx.Response(200, json={"id": 555, "state": "CHANGES_REQUESTED"})
    )

    client = GitHubClient(token="tok")
    try:
        assert client.get_pull_request("org/repo", 10)["number"] == 10
        assert "UFSATM" in client.get_file_content("org/repo", ".gitmodules", "headsha")
        assert client.get_file_content("org/repo", "plain.txt", "headsha") == "hello"
        assert client.get_repo_info("fork/repo")["fork"] is True
        assert client.get_pulls_for_commit("org/repo", "abc123")[0]["number"] == 10
        assert client.get_pulls_by_head("org/repo", "fork:feat")[0]["number"] == 10
        assert client.compare_commits("org/repo", "old", "new") == {"files": []}
        assert client.get_authenticated_user()["login"] == "reviewer1"

        payload = GitHubReviewPayload(
            commit_id="abc123",
            comments=[GitHubInlineComment(path="a.F90", line=1, body="nit")],
        )
        created = client.create_pending_review("org/repo", 10, payload)
        assert created["id"] == 555
        deleted = client.delete_pending_review("org/repo", 10, 555)
        assert deleted["id"] == 555
        submitted = client.submit_pending_review(
            "org/repo",
            10,
            555,
            GitHubReviewEventSubmission(event="REQUEST_CHANGES", body="Full summary"),
        )
        assert submitted["state"] == "CHANGES_REQUESTED"
    finally:
        client.close()


def test_resolve_github_token_prefers_gh_token_over_github_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GH_TOKEN", "write_pat")
    monkeypatch.setenv("GITHUB_TOKEN", "readonly_pat")
    assert resolve_github_token() == "write_pat"


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__])
