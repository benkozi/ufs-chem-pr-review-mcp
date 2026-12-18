import base64
import json
import os
import re
import shutil
import subprocess
from typing import Any

import httpx

from ufs_chem_pr_review_mcp.logs import get_logger
from ufs_chem_pr_review_mcp.models.github import (
    GitHubReviewEventSubmission,
    GitHubReviewPayload,
)

logger = get_logger("ingest.client")

_NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


def _extract_next_link(link_header: str | None) -> str | None:
    """Extract the next page URL from an HTTP Link header, if present."""
    if not link_header:
        return None
    match = _NEXT_LINK_RE.search(link_header)
    return match.group(1) if match else None


class GitHubApiError(Exception):
    """Exception raised when a GitHub API request fails or is rate-limited."""


def resolve_github_token(explicit_token: str | None = None) -> str | None:
    """Resolve GitHub token from explicit arg, environment variables, or gh CLI.

    Resolution order:
    1. Explicitly provided token (if non-empty)
    2. UFS_PR_REVIEW_GITHUB_TOKEN environment variable
    3. GH_TOKEN environment variable
    4. GITHUB_TOKEN environment variable
    5. gh auth token via GitHub CLI
    """
    if explicit_token and explicit_token.strip():
        return explicit_token.strip()

    for var in ("UFS_PR_REVIEW_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        val = os.environ.get(var)
        if val and val.strip():
            return val.strip()

    gh_bin = shutil.which("gh")
    if gh_bin:
        try:
            proc = subprocess.run(
                [gh_bin, "auth", "token"],
                capture_output=True,
                text=True,
                check=False,
                timeout=5.0,
            )
            token = proc.stdout.strip()
            if proc.returncode == 0 and token:
                return token
        except (subprocess.SubprocessError, OSError):
            pass

    return None


class GitHubClient:
    """Async/Sync HTTP client for GitHub REST API interactions."""

    def __init__(
        self, token: str | None = None, base_url: str = "https://api.github.com"
    ) -> None:
        self.base_url = base_url.rstrip("/")
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "ufs-chem-pr-review-mcp",
        }
        if token:
            headers["Authorization"] = f"token {token}"
        self._client = httpx.Client(headers=headers, timeout=30.0)

    def _check_response(self, response: httpx.Response) -> None:
        """Raise typed GitHubApiError on HTTP error status codes."""
        if response.status_code == 403:
            msg = response.text
            if "rate limit" in msg.lower():
                raise GitHubApiError(
                    "GitHub API rate limit exceeded. Set UFS_PR_REVIEW_GITHUB_TOKEN to increase limits."
                )
            raise GitHubApiError(f"GitHub API Forbidden (403): {msg}")
        if response.is_error:
            raise GitHubApiError(
                f"GitHub API error {response.status_code}: {response.text}"
            )

    def get_pull_requests(self, repo: str, state: str = "all") -> list[dict[str, Any]]:
        """Fetch pull requests for a repository."""
        url = f"{self.base_url}/repos/{repo}/pulls"
        resp = self._client.get(url, params={"state": state, "per_page": 50})
        self._check_response(resp)
        return list(resp.json())

    def get_pr_diff(self, repo: str, pr_number: int) -> str:
        """Fetch unified diff for a pull request, falling back to paginated file diffs if too large."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}"
        diff_resp = self._client.get(
            url, headers={"Accept": "application/vnd.github.v3.diff"}
        )

        if diff_resp.status_code == 200 and "diff --git" in diff_resp.text:
            return diff_resp.text

        logger.warning(
            f"Unified diff for {repo}#{pr_number} unavailable (status {diff_resp.status_code}); falling back to file diffs."
        )
        hunks: list[str] = []
        for file_info in self.get_pr_files(repo, pr_number):
            filename = str(file_info.get("filename", ""))
            patch = str(file_info.get("patch", ""))
            if patch:
                hunks.append(
                    f"diff --git a/{filename} b/{filename}\n--- a/{filename}\n+++ b/{filename}\n{patch}"
                )

        return "\n".join(hunks)

    def _get_paginated(
        self, url: str, params: dict[str, str | int] | None = None
    ) -> list[dict[str, Any]]:
        """Fetch all pages of a GitHub REST list endpoint following Link rel='next'."""
        results: list[dict[str, Any]] = []
        next_url: str | None = url
        next_params: dict[str, str | int] | None = params
        while next_url is not None:
            resp = self._client.get(next_url, params=next_params)
            self._check_response(resp)
            results.extend(list(resp.json()))
            next_url = _extract_next_link(resp.headers.get("Link"))
            next_params = None
        return results

    def get_pull_request(self, repo: str, pr_number: int) -> dict[str, Any]:
        """Fetch metadata for a single pull request."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}"
        resp = self._client.get(url)
        self._check_response(resp)
        return dict(resp.json())

    def get_pr_files(self, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """Fetch all changed files for a pull request across all pages."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/files"
        return self._get_paginated(url, params={"per_page": 100})

    def get_file_content(self, repo: str, path: str, ref: str) -> str:
        """Fetch and decode UTF-8 text content of a repository file at a git ref."""
        url = f"{self.base_url}/repos/{repo}/contents/{path.lstrip('/')}"
        resp = self._client.get(url, params={"ref": ref})
        self._check_response(resp)
        data = dict(resp.json())
        raw_content = str(data.get("content", ""))
        encoding = str(data.get("encoding", ""))
        if encoding == "base64":
            return base64.b64decode(raw_content).decode("utf-8", errors="replace")
        return raw_content

    def get_repo_info(self, repo: str) -> dict[str, Any]:
        """Fetch repository metadata (including fork parent info if applicable)."""
        url = f"{self.base_url}/repos/{repo}"
        resp = self._client.get(url)
        self._check_response(resp)
        return dict(resp.json())

    def get_pulls_for_commit(self, repo: str, commit_sha: str) -> list[dict[str, Any]]:
        """Fetch pull requests associated with a specific commit SHA."""
        url = f"{self.base_url}/repos/{repo}/commits/{commit_sha}/pulls"
        resp = self._client.get(url, params={"per_page": 100})
        self._check_response(resp)
        return list(resp.json())

    def get_pulls_by_head(
        self, repo: str, head: str, state: str = "all"
    ) -> list[dict[str, Any]]:
        """Fetch pull requests matching a 'user:branch' head specification."""
        url = f"{self.base_url}/repos/{repo}/pulls"
        resp = self._client.get(
            url, params={"head": head, "state": state, "per_page": 50}
        )
        self._check_response(resp)
        return list(resp.json())

    def compare_commits(
        self, repo: str, base_sha: str, head_sha: str
    ) -> dict[str, Any]:
        """Compare two commits in a repository."""
        url = f"{self.base_url}/repos/{repo}/compare/{base_sha}...{head_sha}"
        resp = self._client.get(url)
        self._check_response(resp)
        return dict(resp.json())

    def get_authenticated_user(self) -> dict[str, Any]:
        """Fetch profile metadata for the currently authenticated GitHub user."""
        url = f"{self.base_url}/user"
        resp = self._client.get(url)
        self._check_response(resp)
        return dict(resp.json())

    def create_pending_review(
        self, repo: str, pr_number: int, payload: GitHubReviewPayload
    ) -> dict[str, Any]:
        """Create a PENDING draft pull request review (event omitted)."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/reviews"
        body_dict = json.loads(payload.to_gh_api_json())
        resp = self._client.post(url, json=body_dict)
        self._check_response(resp)
        return dict(resp.json())

    def delete_pending_review(
        self, repo: str, pr_number: int, review_id: int
    ) -> dict[str, Any]:
        """Delete an existing PENDING pull request review."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/reviews/{review_id}"
        resp = self._client.delete(url)
        self._check_response(resp)
        return dict(resp.json())

    def submit_pending_review(
        self,
        repo: str,
        pr_number: int,
        review_id: int,
        submission: GitHubReviewEventSubmission,
    ) -> dict[str, Any]:
        """Submit an existing PENDING pull request review with event and body."""
        url = (
            f"{self.base_url}/repos/{repo}/pulls/{pr_number}/reviews/{review_id}/events"
        )
        resp = self._client.post(url, json=submission.model_dump())
        self._check_response(resp)
        return dict(resp.json())

    def get_pr_comments(self, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """Fetch review comments for a pull request."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/comments"
        resp = self._client.get(url, params={"per_page": 100})
        self._check_response(resp)
        return list(resp.json())

    def get_pr_commits(self, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """Fetch commit list for a pull request."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/commits"
        resp = self._client.get(url, params={"per_page": 100})
        self._check_response(resp)
        return list(resp.json())

    def get_commit_detail(self, repo: str, commit_sha: str) -> dict[str, Any]:
        """Fetch individual commit details including file patches."""
        url = f"{self.base_url}/repos/{repo}/commits/{commit_sha}"
        resp = self._client.get(url)
        self._check_response(resp)
        return dict(resp.json())

    def get_issue_comments(self, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """Fetch general discussion/conversation comments for an issue/PR."""
        url = f"{self.base_url}/repos/{repo}/issues/{pr_number}/comments"
        resp = self._client.get(url, params={"per_page": 100})
        self._check_response(resp)
        return list(resp.json())

    def get_pr_reviews(self, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """Fetch list of reviews for a pull request."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/reviews"
        resp = self._client.get(url, params={"per_page": 100})
        self._check_response(resp)
        return list(resp.json())

    def get_review_comments(
        self, repo: str, pr_number: int, review_id: int
    ) -> list[dict[str, Any]]:
        """Fetch inline comments associated with a specific review."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/reviews/{review_id}/comments"
        resp = self._client.get(url, params={"per_page": 100})
        self._check_response(resp)
        return list(resp.json())

    def get_pending_review_comments(
        self, repo: str, pr_number: int
    ) -> list[dict[str, Any]]:
        """Fetch comments from pending (unsubmitted draft) reviews authored by current token."""
        pending_comments: list[dict[str, Any]] = []
        try:
            reviews = self.get_pr_reviews(repo, pr_number)
        except GitHubApiError as e:
            logger.warning(f"Failed to fetch PR reviews for {repo}#{pr_number}: {e}")
            return []

        for r in reviews:
            if r.get("state") == "PENDING":
                review_id = r.get("id")
                if review_id:
                    try:
                        comments = self.get_review_comments(repo, pr_number, review_id)
                        for c in comments:
                            c["is_pending"] = True
                            c["review_id"] = review_id
                            pending_comments.append(c)
                    except GitHubApiError as e:
                        logger.warning(
                            f"Failed to fetch pending review comments for review {review_id}: {e}"
                        )
        return pending_comments

    def close(self) -> None:
        """Close the underlying HTTP client session."""
        self._client.close()
