import base64
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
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


class GitHubRateLimitError(GitHubApiError):
    """Exception raised when GitHub API rate limits prevent further requests."""

    def __init__(self, message: str, reset_at: float | None = None) -> None:
        super().__init__(message)
        self.reset_at = reset_at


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
        self,
        token: str | None = None,
        base_url: str = "https://api.github.com",
        *,
        request_delay: float = 0.0,
        rate_limit_reserve: int = 0,
        max_requests_per_hour: int | None = None,
        wait_on_rate_limit: bool = False,
        max_retries: int = 3,
        max_retry_wait_seconds: float = 120.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._request_delay = max(0.0, request_delay)
        self._rate_limit_reserve = max(0, rate_limit_reserve)
        self._max_requests_per_hour = max_requests_per_hour
        self._wait_on_rate_limit = wait_on_rate_limit
        self._max_retries = max(0, max_retries)
        self._max_retry_wait_seconds = max(0.0, max_retry_wait_seconds)
        self._sleep_fn = sleep_fn
        self._now_fn = now_fn
        self._request_count = 0
        self._adaptive_delay = 0.0
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "ufs-chem-pr-review-mcp",
        }
        if token:
            headers["Authorization"] = f"token {token}"
        self._client = httpx.Client(headers=headers, timeout=30.0)

    def _sleep_interruptible(self, seconds: float) -> None:
        """Sleep in 30-second chunks so long rate-limit waits remain Ctrl+C interruptible."""
        remaining = max(0.0, seconds)
        while remaining > 0.0:
            chunk = min(30.0, remaining)
            self._sleep_fn(chunk)
            remaining -= chunk

    def _pace_request(self) -> None:
        """Apply polite inter-request pacing, hourly budget pacing, and adaptive slowdown."""
        if self._request_count == 0:
            return
        delay = max(self._request_delay, self._adaptive_delay)
        if self._max_requests_per_hour and self._max_requests_per_hour > 0:
            delay = max(delay, 3600.0 / float(self._max_requests_per_hour))
        if delay > 0.0:
            self._sleep_fn(delay)

    def _handle_rate_limit_headers(self, response: httpx.Response) -> None:
        """Inspect X-RateLimit-* headers to adapt pacing or pause at reserve floor."""
        rem_raw = response.headers.get("X-RateLimit-Remaining")
        if rem_raw is None:
            return
        try:
            remaining = int(rem_raw)
        except ValueError:
            return

        reset_raw = response.headers.get("X-RateLimit-Reset")
        reset_at: float | None = None
        if reset_raw is not None:
            try:
                reset_at = float(reset_raw)
            except ValueError:
                reset_at = None

        if self._rate_limit_reserve > 0 and remaining < 2 * self._rate_limit_reserve:
            self._adaptive_delay = min(2.0, max(0.25, self._request_delay * 2.0))
        else:
            self._adaptive_delay = 0.0

        if self._rate_limit_reserve > 0 and remaining <= self._rate_limit_reserve:
            wait_seconds = (
                max(0.0, (reset_at - self._now_fn()) + 5.0)
                if reset_at is not None
                else 60.0
            )
            if self._wait_on_rate_limit:
                logger.warning(
                    "GitHub API rate-limit reserve reached (remaining=%d, reserve=%d); "
                    "sleeping %.0fs until reset.",
                    remaining,
                    self._rate_limit_reserve,
                    wait_seconds,
                )
                self._sleep_interruptible(wait_seconds)
            else:
                raise GitHubRateLimitError(
                    f"GitHub API rate-limit reserve reached (remaining={remaining}, reserve={self._rate_limit_reserve}).",
                    reset_at=reset_at,
                )

    def _get(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Issue a GET request with polite pacing and primary/secondary rate-limit backoff."""
        attempt = 0
        while True:
            self._pace_request()
            self._request_count += 1
            resp = self._client.get(url, params=params, headers=headers)

            is_secondary = resp.status_code == 429 or (
                resp.status_code == 403
                and (
                    "secondary rate limit" in resp.text.lower()
                    or resp.headers.get("Retry-After") is not None
                )
            )
            is_primary_limit = resp.status_code == 403 and (
                resp.headers.get("X-RateLimit-Remaining") == "0"
                or "rate limit" in resp.text.lower()
            )

            if is_secondary or is_primary_limit:
                retry_after_raw = resp.headers.get("Retry-After")
                reset_raw = resp.headers.get("X-RateLimit-Reset")
                reset_at = (
                    float(reset_raw) if reset_raw and reset_raw.isdigit() else None
                )
                retry_after: float | None = None
                if retry_after_raw is not None:
                    try:
                        retry_after = float(retry_after_raw)
                    except ValueError:
                        retry_after = None

                if is_secondary:
                    backoff = 15.0 * (2**attempt)
                    wait_seconds = max(retry_after or 0.0, backoff)
                elif reset_at is not None:
                    wait_seconds = max(0.0, (reset_at - self._now_fn()) + 5.0)
                else:
                    wait_seconds = 60.0

                can_wait = attempt < self._max_retries and (
                    self._wait_on_rate_limit
                    or (is_secondary and wait_seconds <= self._max_retry_wait_seconds)
                    or (
                        reset_at is not None
                        and wait_seconds <= self._max_retry_wait_seconds
                    )
                )
                if can_wait:
                    logger.warning(
                        "GitHub API rate limit hit (status=%d, attempt=%d/%d); backing off %.0fs.",
                        resp.status_code,
                        attempt + 1,
                        self._max_retries,
                        wait_seconds,
                    )
                    self._sleep_interruptible(wait_seconds)
                    attempt += 1
                    continue

                raise GitHubRateLimitError(
                    "GitHub API rate limit exceeded. Set UFS_PR_REVIEW_GITHUB_TOKEN to increase limits.",
                    reset_at=reset_at,
                )

            self._check_response(resp)
            self._handle_rate_limit_headers(resp)
            return resp

    def _check_response(self, response: httpx.Response) -> None:
        """Raise typed GitHubApiError on HTTP error status codes."""
        if response.status_code == 403:
            msg = response.text
            if "rate limit" in msg.lower():
                raise GitHubRateLimitError(
                    "GitHub API rate limit exceeded. Set UFS_PR_REVIEW_GITHUB_TOKEN to increase limits."
                )
            raise GitHubApiError(f"GitHub API Forbidden (403): {msg}")
        if response.is_error:
            raise GitHubApiError(
                f"GitHub API error {response.status_code}: {response.text}"
            )

    def iter_pull_requests(
        self,
        repo: str,
        state: str = "all",
        sort: str = "updated",
        direction: str = "desc",
        max_items: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Lazily yield pull requests page-by-page so callers can early-stop pagination."""
        url = f"{self.base_url}/repos/{repo}/pulls"
        return self._iter_paginated(
            url,
            params={
                "state": state,
                "sort": sort,
                "direction": direction,
                "per_page": 100,
            },
            max_items=max_items,
        )

    def get_pull_requests(
        self,
        repo: str,
        state: str = "all",
        sort: str = "updated",
        direction: str = "desc",
        max_items: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch pull requests for a repository with pagination."""
        return list(
            self.iter_pull_requests(
                repo,
                state=state,
                sort=sort,
                direction=direction,
                max_items=max_items,
            )
        )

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

    def _iter_paginated(
        self,
        url: str,
        params: dict[str, str | int] | None = None,
        max_items: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Lazily yield items across pages of a GitHub REST list endpoint."""
        yielded = 0
        next_url: str | None = url
        next_params: dict[str, str | int] | None = params
        while next_url is not None:
            resp = self._get(next_url, params=next_params)
            for item in resp.json():
                yield item
                yielded += 1
                if max_items is not None and yielded >= max_items:
                    return
            next_url = _extract_next_link(resp.headers.get("Link"))
            next_params = None

    def _get_paginated(
        self,
        url: str,
        params: dict[str, str | int] | None = None,
        max_items: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch pages of a GitHub REST list endpoint following Link rel='next'."""
        return list(self._iter_paginated(url, params=params, max_items=max_items))

    def get_pull_request(self, repo: str, pr_number: int) -> dict[str, Any]:
        """Fetch metadata for a single pull request."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}"
        resp = self._get(url)
        return dict(resp.json())

    def get_pr_files(self, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """Fetch all changed files for a pull request across all pages."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/files"
        return self._get_paginated(url, params={"per_page": 100})

    def get_file_content(self, repo: str, path: str, ref: str) -> str:
        """Fetch and decode UTF-8 text content of a repository file at a git ref."""
        url = f"{self.base_url}/repos/{repo}/contents/{path.lstrip('/')}"
        resp = self._get(url, params={"ref": ref})
        data = dict(resp.json())
        raw_content = str(data.get("content", ""))
        encoding = str(data.get("encoding", ""))
        if encoding == "base64":
            return base64.b64decode(raw_content).decode("utf-8", errors="replace")
        return raw_content

    def get_repo_info(self, repo: str) -> dict[str, Any]:
        """Fetch repository metadata (including fork parent info if applicable)."""
        url = f"{self.base_url}/repos/{repo}"
        resp = self._get(url)
        return dict(resp.json())

    def get_pulls_for_commit(self, repo: str, commit_sha: str) -> list[dict[str, Any]]:
        """Fetch pull requests associated with a specific commit SHA."""
        url = f"{self.base_url}/repos/{repo}/commits/{commit_sha}/pulls"
        resp = self._get(url, params={"per_page": 100})
        return list(resp.json())

    def get_pulls_by_head(
        self, repo: str, head: str, state: str = "all"
    ) -> list[dict[str, Any]]:
        """Fetch pull requests matching a 'user:branch' head specification."""
        url = f"{self.base_url}/repos/{repo}/pulls"
        resp = self._get(url, params={"head": head, "state": state, "per_page": 50})
        return list(resp.json())

    def compare_commits(
        self, repo: str, base_sha: str, head_sha: str
    ) -> dict[str, Any]:
        """Compare two commits in a repository."""
        url = f"{self.base_url}/repos/{repo}/compare/{base_sha}...{head_sha}"
        resp = self._get(url)
        return dict(resp.json())

    def get_commit_check_runs(self, repo: str, commit_sha: str) -> list[dict[str, Any]]:
        """Fetch GitHub Actions check runs for a commit SHA."""
        url = f"{self.base_url}/repos/{repo}/commits/{commit_sha}/check-runs"
        resp = self._get(url, params={"per_page": 100})
        data = dict(resp.json())
        runs = data.get("check_runs")
        return list(runs) if isinstance(runs, list) else []

    def get_commit_workflow_runs(
        self, repo: str, commit_sha: str
    ) -> list[dict[str, Any]]:
        """Fetch GitHub Actions workflow runs for a commit SHA."""
        url = f"{self.base_url}/repos/{repo}/actions/runs"
        resp = self._get(url, params={"head_sha": commit_sha, "per_page": 100})
        data = dict(resp.json())
        runs = data.get("workflow_runs")
        return list(runs) if isinstance(runs, list) else []

    def get_commit_status(self, repo: str, commit_sha: str) -> dict[str, Any]:
        """Fetch legacy combined commit status for a commit SHA."""
        url = f"{self.base_url}/repos/{repo}/commits/{commit_sha}/status"
        resp = self._get(url)
        return dict(resp.json())

    def get_authenticated_user(self) -> dict[str, Any]:
        """Fetch profile metadata for the currently authenticated GitHub user."""
        url = f"{self.base_url}/user"
        resp = self._get(url)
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
        """Fetch all review comments for a pull request with pagination."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/comments"
        return self._get_paginated(url, params={"per_page": 100})

    def get_repo_pull_comments(
        self,
        repo: str,
        since: str | None = None,
        sort: str = "updated",
        direction: str = "desc",
    ) -> list[dict[str, Any]]:
        """Fetch repository-level pull request review comments in bulk with pagination."""
        url = f"{self.base_url}/repos/{repo}/pulls/comments"
        params: dict[str, str | int] = {
            "sort": sort,
            "direction": direction,
            "per_page": 100,
        }
        if since is not None:
            params["since"] = since
        return self._get_paginated(url, params=params)

    def get_pr_commits(self, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """Fetch commit list for a pull request with pagination."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/commits"
        return self._get_paginated(url, params={"per_page": 100})

    def get_commit_detail(self, repo: str, commit_sha: str) -> dict[str, Any]:
        """Fetch individual commit details including file patches."""
        url = f"{self.base_url}/repos/{repo}/commits/{commit_sha}"
        resp = self._get(url)
        return dict(resp.json())

    def get_issue_comments(self, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """Fetch general discussion/conversation comments for an issue/PR."""
        url = f"{self.base_url}/repos/{repo}/issues/{pr_number}/comments"
        resp = self._get(url, params={"per_page": 100})
        return list(resp.json())

    def get_pr_reviews(self, repo: str, pr_number: int) -> list[dict[str, Any]]:
        """Fetch list of reviews for a pull request."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/reviews"
        resp = self._get(url, params={"per_page": 100})
        return list(resp.json())

    def get_review_comments(
        self, repo: str, pr_number: int, review_id: int
    ) -> list[dict[str, Any]]:
        """Fetch inline comments associated with a specific review."""
        url = f"{self.base_url}/repos/{repo}/pulls/{pr_number}/reviews/{review_id}/comments"
        resp = self._get(url, params={"per_page": 100})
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
