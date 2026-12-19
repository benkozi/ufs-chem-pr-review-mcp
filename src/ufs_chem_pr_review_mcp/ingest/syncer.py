"""Orchestrator for syncing GitHub PR reviews and diff follow-ups into SQLite."""

import re
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from ufs_chem_pr_review_mcp.db.repository import ReviewDatabase
from ufs_chem_pr_review_mcp.ingest.classifier import (
    classify_comment,
    detect_language,
)
from ufs_chem_pr_review_mcp.ingest.client import GitHubClient, GitHubRateLimitError
from ufs_chem_pr_review_mcp.ingest.diff_tracker import determine_followup_status
from ufs_chem_pr_review_mcp.logs import get_logger
from ufs_chem_pr_review_mcp.models.common import (
    DiffFollowUpStatus,
    RepoDomain,
    RepoTier,
)

logger = get_logger("ingest.syncer")

LINE_EXTRACT_RE = re.compile(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
PR_URL_NUMBER_RE = re.compile(r"/pulls/(\d+)$")


def _parse_patch_lines(patch_text: str) -> tuple[list[int], list[int]]:
    """Parse added and deleted line numbers from a unified diff hunk."""
    added: list[int] = []
    deleted: list[int] = []
    curr_new = 0
    curr_old = 0

    for line in patch_text.splitlines():
        if line.startswith("@@"):
            m = LINE_EXTRACT_RE.search(line)
            if m:
                curr_old = int(m.group(1))
                curr_new = int(m.group(2))
        elif line.startswith("+"):
            added.append(curr_new)
            curr_new += 1
        elif line.startswith("-"):
            deleted.append(curr_old)
            curr_old += 1
        else:
            curr_old += 1
            curr_new += 1

    return added, deleted


def _extract_pr_number_from_url(pull_request_url: str | None) -> int | None:
    """Extract pull request number from a GitHub pull_request_url."""
    if not pull_request_url:
        return None
    match = PR_URL_NUMBER_RE.search(pull_request_url)
    return int(match.group(1)) if match else None


def _store_pr_comments(
    *,
    client: GitHubClient,
    db: ReviewDatabase,
    repo_name: str,
    pr_number: int,
    pr_created_at: datetime,
    comments: list[dict[str, Any]],
    skip_followup_diffs: bool,
    before_write: Callable[[], None] | None = None,
) -> int:
    """Reconcile, classify, optionally track follow-up diffs, and store comments for one PR."""
    if not comments:
        if before_write is not None:
            before_write()
        return 0

    parsed_commits: list[dict[str, Any]] = []
    if not skip_followup_diffs:
        commits_meta = client.get_pr_commits(repo_name, pr_number)
        for c in commits_meta:
            c_sha = c["sha"]
            c_date_str = c.get("commit", {}).get("committer", {}).get("date") or c.get(
                "commit", {}
            ).get("author", {}).get("date")
            c_date = (
                datetime.fromisoformat(c_date_str.replace("Z", "+00:00"))
                if c_date_str
                else pr_created_at
            )
            parsed_commits.append({"sha": c_sha, "date": c_date, "patches": None})

    if before_write is not None:
        before_write()

    db.reconcile_local_comments_for_pr(
        repo_name=repo_name,
        pr_number=pr_number,
        incoming_gh_comments=comments,
    )

    stored_count = 0
    for comment in comments:
        c_created = datetime.fromisoformat(comment["created_at"].replace("Z", "+00:00"))
        path = comment.get("path", "")
        body = comment.get("body", "")
        comment_line = comment.get("line") or comment.get("original_line")

        if skip_followup_diffs:
            followup_status = DiffFollowUpStatus.NO_RESPONSE
            has_followup = False
        else:
            subsequent_patches: list[dict[str, Any]] = []
            for pc in parsed_commits:
                if pc["date"] > c_created:
                    if pc["patches"] is None:
                        try:
                            detail = client.get_commit_detail(repo_name, pc["sha"])
                            patches_list: list[dict[str, Any]] = []
                            for f in detail.get("files", []):
                                p_text = f.get("patch", "")
                                if p_text:
                                    add, delete = _parse_patch_lines(p_text)
                                    patches_list.append(
                                        {
                                            "path": f.get("filename"),
                                            "added_lines": add,
                                            "deleted_lines": delete,
                                        }
                                    )
                            pc["patches"] = patches_list
                        except GitHubRateLimitError:
                            raise
                        except Exception as e:
                            logger.warning(
                                f"Failed to fetch commit {pc['sha']} detail: {e}"
                            )
                            pc["patches"] = []

                    subsequent_patches.extend(pc["patches"])

            followup_status, has_followup = determine_followup_status(
                comment_path=path,
                comment_line=comment_line,
                subsequent_patches=subsequent_patches,
            )

        language = detect_language(path)
        category, criticality = classify_comment(body, has_diff_followup=has_followup)

        db.insert_review_comment(
            repo_name=repo_name,
            pr_number=pr_number,
            comment_node_id=str(comment.get("node_id") or comment.get("id")),
            author_login=comment.get("user", {}).get("login", "unknown"),
            author_association=comment.get("author_association", "NONE"),
            body=body,
            path=path,
            line=comment.get("line"),
            original_line=comment.get("original_line"),
            start_line=comment.get("start_line"),
            side=comment.get("side", "RIGHT"),
            diff_hunk=comment.get("diff_hunk"),
            language=language,
            category=category,
            criticality=criticality,
            has_diff_followup=has_followup,
            diff_followup_status=followup_status,
            created_at=c_created,
            updated_at=datetime.fromisoformat(
                comment["updated_at"].replace("Z", "+00:00")
            ),
            preserve_followup=skip_followup_diffs,
        )
        stored_count += 1

    return stored_count


def sync_repository(
    client: GitHubClient,
    db: ReviewDatabase,
    repo_name: str,
    repo_url: str,
    default_branch: str = "main",
    *,
    domain: RepoDomain = RepoDomain.CHEM,
    tier: RepoTier = RepoTier.CORE,
    base_weight: float = 1.0,
    max_prs: int | None = None,
    skip_followup_diffs: bool | None = None,
    full_resync: bool = False,
    fail_on_rate_limit: bool = False,
) -> int:
    """Synchronize pull requests, comments, and optional follow-up diffs into SQLite.

    Returns the count of synced review comments.
    """
    effective_skip_diffs = (
        tier != RepoTier.CORE if skip_followup_diffs is None else skip_followup_diffs
    )
    logger.info(
        "Starting review synchronization for %s (domain=%s, tier=%s, skip_followup_diffs=%s)",
        repo_name,
        domain.value,
        tier.value,
        effective_skip_diffs,
    )
    db.upsert_repository(
        name=repo_name,
        url=repo_url,
        default_branch=default_branch,
        domain=domain,
        tier=tier,
        base_weight=base_weight,
    )

    repo_meta = db.get_repository(repo_name)
    last_synced_str = repo_meta["last_synced_at"] if repo_meta else ""
    last_synced_dt = (
        datetime.fromisoformat(last_synced_str) if last_synced_str else None
    )
    watermarks = db.get_repo_pr_watermarks(repo_name)
    sync_started_at = datetime.now(timezone.utc)

    total_comments_synced = 0
    skipped_prs = 0
    pending_prs: dict[int, dict[str, Any]] = {}
    synced_pr_created_at: dict[int, datetime] = {}
    newly_discovered_prs: list[int] = []
    expanding_cap = max_prs is not None and len(watermarks) < max_prs

    def _upsert_pending_pr(pr_num: int) -> None:
        payload = pending_prs.pop(pr_num, None)
        if payload is not None:
            db.upsert_pull_request(
                repo_name=repo_name,
                pr_number=pr_num,
                title=payload["title"],
                author_login=payload["author_login"],
                state=payload["state"],
                base_sha=payload["base_sha"],
                head_sha=payload["head_sha"],
                created_at=payload["created_at"],
                updated_at=payload["updated_at"],
                merged_at=payload["merged_at"],
            )

    try:
        prs_iter = client.iter_pull_requests(
            repo_name,
            state="all",
            sort="updated",
            direction="desc",
            max_items=max_prs,
        )

        consecutive_unchanged = 0
        for pr in prs_iter:
            pr_number = int(pr["number"])
            title = pr.get("title", "")
            author_login = pr.get("user", {}).get("login", "unknown")
            state = pr.get("state", "open")
            base_sha = pr.get("base", {}).get("sha", "")
            head_sha = pr.get("head", {}).get("sha", "")
            created_at = datetime.fromisoformat(pr["created_at"].replace("Z", "+00:00"))
            updated_at = datetime.fromisoformat(pr["updated_at"].replace("Z", "+00:00"))
            merged_at = (
                datetime.fromisoformat(pr["merged_at"].replace("Z", "+00:00"))
                if pr.get("merged_at")
                else None
            )

            if (
                not full_resync
                and last_synced_dt is not None
                and pr_number in watermarks
            ):
                stored_state, stored_updated_str = watermarks[pr_number]
                stored_updated_dt = datetime.fromisoformat(stored_updated_str)
                if stored_state == "closed" and updated_at <= stored_updated_dt:
                    skipped_prs += 1
                    consecutive_unchanged += 1
                    if (
                        updated_at <= last_synced_dt
                        and not expanding_cap
                        and consecutive_unchanged >= 5
                    ):
                        break
                    continue

            consecutive_unchanged = 0
            pending_prs[pr_number] = {
                "title": title,
                "author_login": author_login,
                "state": state,
                "base_sha": base_sha,
                "head_sha": head_sha,
                "created_at": created_at,
                "updated_at": updated_at,
                "merged_at": merged_at,
            }
            synced_pr_created_at[pr_number] = created_at
            if (
                not full_resync
                and last_synced_dt is not None
                and pr_number not in watermarks
            ):
                newly_discovered_prs.append(pr_number)

        use_bulk = (last_synced_dt is not None and not full_resync) or (max_prs is None)
        if use_bulk:
            since_iso = (
                (last_synced_dt - timedelta(minutes=5))
                .astimezone(timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
                if (last_synced_dt is not None and not full_resync)
                else None
            )
            per_pr_full_fetch: set[int] = set(newly_discovered_prs)
            if since_iso is not None and not effective_skip_diffs:
                per_pr_full_fetch.update(synced_pr_created_at.keys())

            bulk_comments = client.get_repo_pull_comments(repo_name, since=since_iso)

            # Commit non-per-PR-fetch PR metadata only after bulk comments succeed
            for pending_pr_num in list(pending_prs.keys()):
                if pending_pr_num not in per_pr_full_fetch:
                    _upsert_pending_pr(pending_pr_num)

            known_pr_numbers = set(watermarks.keys()) | set(synced_pr_created_at.keys())
            grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for comment in bulk_comments:
                pr_num = _extract_pr_number_from_url(comment.get("pull_request_url"))
                if pr_num is None or pr_num not in known_pr_numbers:
                    logger.debug(
                        "Skipping bulk comment for unknown/unsynced PR in %s: %s",
                        repo_name,
                        comment.get("pull_request_url"),
                    )
                    continue
                if pr_num in per_pr_full_fetch:
                    continue
                grouped[pr_num].append(comment)

            for pr_num, pr_comments in grouped.items():
                pr_created = synced_pr_created_at.get(
                    pr_num, datetime.now(timezone.utc)
                )
                total_comments_synced += _store_pr_comments(
                    client=client,
                    db=db,
                    repo_name=repo_name,
                    pr_number=pr_num,
                    pr_created_at=pr_created,
                    comments=pr_comments,
                    skip_followup_diffs=effective_skip_diffs,
                )

            for pr_num in sorted(per_pr_full_fetch):
                pr_comments = client.get_pr_comments(repo_name, pr_num)
                total_comments_synced += _store_pr_comments(
                    client=client,
                    db=db,
                    repo_name=repo_name,
                    pr_number=pr_num,
                    pr_created_at=synced_pr_created_at[pr_num],
                    comments=pr_comments,
                    skip_followup_diffs=effective_skip_diffs,
                    before_write=lambda n=pr_num: _upsert_pending_pr(n),  # type: ignore[misc]
                )
        else:
            for pr_num, pr_created in synced_pr_created_at.items():
                pr_comments = client.get_pr_comments(repo_name, pr_num)
                total_comments_synced += _store_pr_comments(
                    client=client,
                    db=db,
                    repo_name=repo_name,
                    pr_number=pr_num,
                    pr_created_at=pr_created,
                    comments=pr_comments,
                    skip_followup_diffs=effective_skip_diffs,
                    before_write=lambda n=pr_num: _upsert_pending_pr(n),  # type: ignore[misc]
                )
    except GitHubRateLimitError as e:
        logger.warning(
            "Rate limit interrupted sync for %s (synced_prs=%d, skipped_prs=%d, comments=%d): %s",
            repo_name,
            len(synced_pr_created_at),
            skipped_prs,
            total_comments_synced,
            e,
        )
        if fail_on_rate_limit:
            raise
        return total_comments_synced

    db.update_repo_synced_at(repo_name, sync_started_at)
    logger.info(
        "Completed synchronization for %s: %d comments stored (%d PRs synced, %d unchanged skipped).",
        repo_name,
        total_comments_synced,
        len(synced_pr_created_at),
        skipped_prs,
    )
    return total_comments_synced
