"""CLI entrypoint: ufs-chem-pr-review-post.

Batch pre-flight, pending-only staging, API-assisted submission (with review_payload_body.md),
and interactive clipboard walk for single-PR or recursive stack reviews.
"""

import argparse
import shutil
import subprocess
import sys
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, cast

from pydantic import BaseModel, ConfigDict, Field

from ufs_chem_pr_review_mcp.config import Settings
from ufs_chem_pr_review_mcp.ingest.client import (
    GitHubApiError,
    GitHubClient,
    resolve_github_token,
)
from ufs_chem_pr_review_mcp.logs import configure_logging, get_logger
from ufs_chem_pr_review_mcp.models.github import (
    GitHubReviewEventSubmission,
    GitHubReviewPayload,
    parse_github_pr_url,
)
from ufs_chem_pr_review_mcp.models.stack import (
    ReviewSubmissionEvent,
    StackManifest,
    StagedReviewRecord,
    StagedReviewsManifest,
)

logger = get_logger("cli.post")

_VALID_EVENTS: tuple[ReviewSubmissionEvent, ...] = (
    "REQUEST_CHANGES",
    "COMMENT",
    "APPROVE",
)


class PostTarget(BaseModel):
    """Normalized postable PR target resolved from a manifest or single-PR CLI flags."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: str = Field(description="StackNode identifier")
    repo: str = Field(description="Canonical owner/repo")
    pr_number: int = Field(ge=1, description="GitHub pull request number")
    payload_json_path: Path = Field(description="Absolute path to review_payload.json")
    payload_body_path: Path = Field(
        description="Absolute path to review_payload_body.md"
    )
    recommended_verdict: ReviewSubmissionEvent | None = Field(
        default=None,
        description="Recommended review submission event from review.md",
    )


def parse_pr_event_overrides(
    raw_overrides: list[str],
) -> dict[str, ReviewSubmissionEvent]:
    """Parse repeatable '--pr-event owner/repo#pr=EVENT' CLI flags."""
    overrides: dict[str, ReviewSubmissionEvent] = {}
    for item in raw_overrides:
        if "=" not in item:
            raise ValueError(
                f"Invalid --pr-event value {item!r}; expected 'owner/repo#pr=EVENT'."
            )
        target_part, event_part = item.rsplit("=", 1)
        event_map: dict[str, ReviewSubmissionEvent] = {
            "REQUEST_CHANGES": "REQUEST_CHANGES",
            "COMMENT": "COMMENT",
            "APPROVE": "APPROVE",
        }
        event_upper = event_part.strip().upper()
        if event_upper not in event_map:
            raise ValueError(
                f"Invalid event {event_part!r} in --pr-event; must be one of {_VALID_EVENTS}."
            )
        parsed = parse_github_pr_url(target_part.strip())
        key = f"{parsed.full_repo.lower()}#{parsed.pr_number}"
        overrides[key] = event_map[event_upper]
    return overrides


def load_targets_from_manifest(manifest_path: Path) -> tuple[list[PostTarget], Path]:
    """Load postable PR targets from stack_manifest.json."""
    manifest = StackManifest.model_validate_json(
        manifest_path.read_text(encoding="utf-8")
    )
    base_dir = manifest_path.parent
    targets: list[PostTarget] = []
    for node in manifest.nodes:
        if not node.postable or node.pr_number is None or not node.payload_json_path:
            continue
        payload_path = (base_dir / node.payload_json_path).resolve()
        body_rel = (
            node.payload_body_path
            if node.payload_body_path
            else str(Path(node.payload_json_path).with_name("review_payload_body.md"))
        )
        body_path = (base_dir / body_rel).resolve()
        targets.append(
            PostTarget(
                node_id=node.node_id,
                repo=node.repo,
                pr_number=node.pr_number,
                payload_json_path=payload_path,
                payload_body_path=body_path,
                recommended_verdict=node.recommended_verdict,
            )
        )
    return targets, base_dir / "staged_reviews.json"


def load_single_target(
    pr_url: str, payload_path: Path, body_path: Path | None
) -> tuple[list[PostTarget], Path]:
    """Build a single-PR PostTarget from CLI flags."""
    parsed = parse_github_pr_url(pr_url)
    resolved_payload = payload_path.expanduser().resolve()
    resolved_body = (
        body_path.expanduser().resolve()
        if body_path is not None
        else resolved_payload.with_name(f"{resolved_payload.stem}_body.md")
    )
    target = PostTarget(
        node_id=f"00_{parsed.repo}_pr{parsed.pr_number}",
        repo=parsed.full_repo,
        pr_number=parsed.pr_number,
        payload_json_path=resolved_payload,
        payload_body_path=resolved_body,
    )
    return [target], resolved_payload.parent / "staged_reviews.json"


def _find_user_pending_review(
    client: GitHubClient, repo: str, pr_number: int, login: str
) -> dict[str, object] | None:
    """Find the authenticated user's existing PENDING review on a PR, if any."""
    reviews = client.get_pr_reviews(repo, pr_number)
    for review in reviews:
        if str(review.get("state", "")).upper() != "PENDING":
            continue
        user = review.get("user")
        review_login = user.get("login") if isinstance(user, dict) else None
        if isinstance(review_login, str) and review_login.lower() == login.lower():
            return cast(dict[str, object], review)
    return None


def copy_to_clipboard(text: str) -> bool:
    """Copy text to the system clipboard using pbcopy, wl-copy, or xclip."""
    for cmd in (
        ["pbcopy"],
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
    ):
        exe = shutil.which(cmd[0])
        if exe:
            proc = subprocess.run(
                [exe, *cmd[1:]],
                input=text,
                text=True,
                check=False,
            )
            return proc.returncode == 0
    return False


def _prompt_submission_event(
    idx: int,
    total: int,
    target: PostTarget,
    inline_count: int,
    default_event: ReviewSubmissionEvent,
    is_self_pr: bool,
    input_fn: Callable[[str], str],
) -> ReviewSubmissionEvent | None | str:
    """Prompt interactively for a PR review event; returns event, None (skip), or 'QUIT'."""
    default_key = {"REQUEST_CHANGES": "R", "COMMENT": "C", "APPROVE": "A"}[
        default_event
    ]
    verdict_hint = target.recommended_verdict or "unset"
    self_note = " [SELF-PR: COMMENT only]" if is_self_pr else ""
    logger.info(
        "[%d/%d] %s#%d (%d inline comment(s) | report verdict: %s)%s",
        idx,
        total,
        target.repo,
        target.pr_number,
        inline_count,
        verdict_hint,
        self_note,
    )
    raw = (
        input_fn(
            f"Submit {target.repo}#{target.pr_number} as "
            f"[R]equest changes / [C]omment / [A]pprove / [S]kip / [Q]uit [{default_key}]: "
        )
        .strip()
        .lower()
    )
    if not raw:
        return default_event
    mapping: dict[str, ReviewSubmissionEvent | None | str] = {
        "r": "REQUEST_CHANGES",
        "request_changes": "REQUEST_CHANGES",
        "c": "COMMENT",
        "comment": "COMMENT",
        "a": "APPROVE",
        "approve": "APPROVE",
        "s": None,
        "skip": None,
        "q": "QUIT",
        "quit": "QUIT",
    }
    return mapping.get(raw, default_event)


def _resolve_default_event(
    target: PostTarget,
    global_event: str,
    overrides: dict[str, ReviewSubmissionEvent],
    is_self_pr: bool,
) -> ReviewSubmissionEvent:
    """Resolve the default submission event for a target PR."""
    key = f"{target.repo.lower()}#{target.pr_number}"
    if key in overrides:
        chosen = overrides[key]
    elif global_event == "auto":
        chosen = target.recommended_verdict or "REQUEST_CHANGES"
    else:
        chosen = cast(ReviewSubmissionEvent, global_event)

    if is_self_pr and chosen != "COMMENT":
        logger.warning(
            "%s#%d is authored by the authenticated user; GitHub only allows COMMENT "
            "on self-authored PRs (requested %s).",
            target.repo,
            target.pr_number,
            chosen,
        )
    return chosen


def run_dry_run(
    client: GitHubClient,
    targets: list[PostTarget],
    auth_login: str,
) -> int:
    """Run pre-flight checks across all postable targets without mutating GitHub."""
    issues = 0
    for target in targets:
        if not target.payload_json_path.is_file():
            logger.error(
                "[MISSING] %s#%d: payload file not found at %s",
                target.repo,
                target.pr_number,
                target.payload_json_path,
            )
            issues += 1
            continue

        payload = GitHubReviewPayload.model_validate_json(
            target.payload_json_path.read_text(encoding="utf-8")
        )
        try:
            pr_data = client.get_pull_request(target.repo, target.pr_number)
        except GitHubApiError as exc:
            logger.error("[API ERROR] %s#%d: %s", target.repo, target.pr_number, exc)
            issues += 1
            continue

        pr_state = str(pr_data.get("state", "")).lower()
        head_sha = str((pr_data.get("head") or {}).get("sha") or "")
        pr_author = str((pr_data.get("user") or {}).get("login") or "")
        pending = _find_user_pending_review(
            client, target.repo, target.pr_number, auth_login
        )

        notes: list[str] = []
        if pr_state != "open":
            notes.append(f"state={pr_state}")
            issues += 1
        if payload.commit_id and head_sha and payload.commit_id != head_sha:
            notes.append(
                f"SHA drift (payload={payload.commit_id[:8]}, head={head_sha[:8]})"
            )
            issues += 1
        if pr_author.lower() == auth_login.lower():
            notes.append("self-authored PR (COMMENT only)")
        if pending is not None:
            notes.append(f"existing PENDING review id={pending.get('id')}")

        status = "WARN" if notes else "READY"
        detail = f" ({'; '.join(notes)})" if notes else ""
        logger.info(
            "[%s] %s#%d — %d inline comment(s)%s",
            status,
            target.repo,
            target.pr_number,
            len(payload.comments),
            detail,
        )

    return 1 if issues > 0 else 0


def run_stage(
    client: GitHubClient,
    targets: list[PostTarget],
    auth_login: str,
    staged_manifest_path: Path,
    on_existing_pending: str,
) -> int:
    """Batch-stage PENDING reviews (inline comments only) and persist staged_reviews.json."""
    records: list[StagedReviewRecord] = []
    errors = 0
    now_iso = datetime.now(timezone.utc).isoformat()

    for target in targets:
        if not target.payload_json_path.is_file():
            logger.error(
                "Payload file missing for %s#%d: %s",
                target.repo,
                target.pr_number,
                target.payload_json_path,
            )
            errors += 1
            continue

        payload = GitHubReviewPayload.model_validate_json(
            target.payload_json_path.read_text(encoding="utf-8")
        )
        try:
            existing = _find_user_pending_review(
                client, target.repo, target.pr_number, auth_login
            )
            if existing is not None:
                existing_id = int(cast(int, existing["id"]))
                if on_existing_pending == "fail":
                    logger.error(
                        "Existing PENDING review (id=%d) on %s#%d; aborting (--on-existing-pending=fail).",
                        existing_id,
                        target.repo,
                        target.pr_number,
                    )
                    return 1
                if on_existing_pending == "skip":
                    files_url = f"https://github.com/{target.repo}/pull/{target.pr_number}/files"
                    logger.warning(
                        "Skipping %s#%d: existing PENDING review (id=%d): %s",
                        target.repo,
                        target.pr_number,
                        existing_id,
                        files_url,
                    )
                    records.append(
                        StagedReviewRecord(
                            node_id=target.node_id,
                            repo=target.repo,
                            pr_number=target.pr_number,
                            review_id=existing_id,
                            html_url=files_url,
                            payload_body_path=str(target.payload_body_path),
                            staged_at=now_iso,
                        )
                    )
                    continue
                # replace
                client.delete_pending_review(target.repo, target.pr_number, existing_id)
                logger.info(
                    "Deleted prior PENDING review (id=%d) on %s#%d.",
                    existing_id,
                    target.repo,
                    target.pr_number,
                )

            # Guarantee pending-only inline payload (body omitted on initial pending POST)
            pending_only = payload.model_copy(update={"body": None})
            created = client.create_pending_review(
                target.repo, target.pr_number, pending_only
            )
        except GitHubApiError as exc:
            logger.error("[API ERROR] %s#%d: %s", target.repo, target.pr_number, exc)
            errors += 1
            continue
        review_id = int(created["id"])
        files_url = f"https://github.com/{target.repo}/pull/{target.pr_number}/files"
        records.append(
            StagedReviewRecord(
                node_id=target.node_id,
                repo=target.repo,
                pr_number=target.pr_number,
                review_id=review_id,
                html_url=files_url,
                payload_body_path=str(target.payload_body_path),
                staged_at=now_iso,
            )
        )
        logger.info(
            "Staged PENDING review id=%d on %s#%d (%d inline comment(s)): %s",
            review_id,
            target.repo,
            target.pr_number,
            len(pending_only.comments),
            files_url,
        )

    staged_manifest = StagedReviewsManifest(records=records)
    staged_manifest_path.write_text(
        staged_manifest.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    logger.info("Wrote staged review tracking file to %s", staged_manifest_path)
    return 1 if errors > 0 else 0


def run_submit(
    client: GitHubClient,
    targets: list[PostTarget],
    auth_login: str,
    global_event: str,
    overrides: dict[str, ReviewSubmissionEvent],
    assume_yes: bool,
    input_fn: Callable[[str], str] | None = None,
) -> int:
    """Submit existing PENDING reviews via /reviews/{id}/events with review_payload_body.md."""
    prompt_fn = input_fn if input_fn is not None else input
    errors = 0
    total = len(targets)

    for idx, target in enumerate(targets, start=1):
        try:
            pending = _find_user_pending_review(
                client, target.repo, target.pr_number, auth_login
            )
            if pending is None:
                logger.warning(
                    "No PENDING review found for %s#%d; skipping.",
                    target.repo,
                    target.pr_number,
                )
                continue

            review_id = int(cast(int, pending["id"]))
            pr_data = client.get_pull_request(target.repo, target.pr_number)
            pr_author = str((pr_data.get("user") or {}).get("login") or "")
            is_self_pr = pr_author.lower() == auth_login.lower()
            inline_comments = client.get_review_comments(
                target.repo, target.pr_number, review_id
            )
        except GitHubApiError as exc:
            logger.error("[API ERROR] %s#%d: %s", target.repo, target.pr_number, exc)
            errors += 1
            continue

        body_text = (
            target.payload_body_path.read_text(encoding="utf-8").strip()
            if target.payload_body_path.is_file()
            else ""
        )

        default_event = _resolve_default_event(
            target, global_event, overrides, is_self_pr
        )
        if assume_yes:
            if is_self_pr and default_event != "COMMENT":
                logger.error(
                    "Refusing to submit %s on self-authored PR %s#%d in --yes mode; "
                    "pass --event COMMENT or --pr-event %s#%d=COMMENT.",
                    default_event,
                    target.repo,
                    target.pr_number,
                    target.repo,
                    target.pr_number,
                )
                errors += 1
                continue
            chosen_event: ReviewSubmissionEvent = default_event
        else:
            prompt_default: ReviewSubmissionEvent = (
                "COMMENT" if is_self_pr else default_event
            )
            selection = _prompt_submission_event(
                idx=idx,
                total=total,
                target=target,
                inline_count=len(inline_comments),
                default_event=prompt_default,
                is_self_pr=is_self_pr,
                input_fn=prompt_fn,
            )
            if selection == "QUIT":
                logger.info("Submission aborted by user.")
                break
            if selection is None:
                logger.info("Skipped %s#%d.", target.repo, target.pr_number)
                continue
            chosen_event = cast(ReviewSubmissionEvent, selection)

        submission = GitHubReviewEventSubmission(event=chosen_event, body=body_text)
        try:
            submitted = client.submit_pending_review(
                target.repo, target.pr_number, review_id, submission
            )
        except GitHubApiError as exc:
            logger.error("[API ERROR] %s#%d: %s", target.repo, target.pr_number, exc)
            errors += 1
            continue
        pr_url = str(
            submitted.get("html_url")
            or f"https://github.com/{target.repo}/pull/{target.pr_number}"
        )
        logger.info(
            "Submitted review id=%d on %s#%d as %s (%d inline comment(s)): %s",
            review_id,
            target.repo,
            target.pr_number,
            chosen_event,
            len(inline_comments),
            pr_url,
        )

    return 1 if errors > 0 else 0


def run_walk_ui(
    targets: list[PostTarget],
    open_browser: bool,
    copy_fn: Callable[[str], bool] | None = None,
    input_fn: Callable[[str], str] | None = None,
) -> int:
    """Step through targets, copying each review_payload_body.md to clipboard for Web UI paste."""
    clip_fn = copy_fn if copy_fn is not None else copy_to_clipboard
    prompt_fn = input_fn if input_fn is not None else input
    total = len(targets)
    for idx, target in enumerate(targets, start=1):
        files_url = f"https://github.com/{target.repo}/pull/{target.pr_number}/files"
        if target.payload_body_path.is_file():
            body_text = target.payload_body_path.read_text(encoding="utf-8")
            copied = clip_fn(body_text)
            clip_status = (
                "copied review_payload_body.md to clipboard"
                if copied
                else f"clipboard tool unavailable; read {target.payload_body_path}"
            )
        else:
            clip_status = f"body file not found ({target.payload_body_path})"

        logger.info("[%d/%d] %s — %s", idx, total, files_url, clip_status)
        if open_browser:
            webbrowser.open(files_url)
        if idx < total:
            prompt_fn("Press Enter for next PR...")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for batch staging, submitting, or walking PR reviews."""
    parser = argparse.ArgumentParser(
        prog="ufs-chem-pr-review-post",
        description=(
            "Pre-flight, stage PENDING reviews, and submit curated reviews with "
            "review_payload_body.md for single PRs or recursive submodule stacks."
        ),
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Path to stack_manifest.json generated by resolve_pr_stack.",
    )
    parser.add_argument(
        "--pr-url",
        type=str,
        default=None,
        help="Single GitHub PR URL or owner/repo#pr (alternative to --manifest).",
    )
    parser.add_argument(
        "--payload",
        type=Path,
        default=None,
        help="Path to review_payload.json (required with --pr-url).",
    )
    parser.add_argument(
        "--body",
        type=Path,
        default=None,
        help="Optional path to review_payload_body.md (defaults to <payload_stem>_body.md).",
    )

    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Run read-only pre-flight checks (default when no action flag is given).",
    )
    mode_group.add_argument(
        "--stage",
        action="store_true",
        default=False,
        help="Stage PENDING reviews (inline comments only) on GitHub.",
    )
    mode_group.add_argument(
        "--submit",
        action="store_true",
        default=False,
        help="Submit existing curated PENDING reviews with review_payload_body.md attached.",
    )
    mode_group.add_argument(
        "--walk-ui",
        action="store_true",
        default=False,
        help="Interactively copy each review_payload_body.md to clipboard for Web UI submission.",
    )

    parser.add_argument(
        "--on-existing-pending",
        choices=("skip", "fail", "replace"),
        default="skip",
        help="How --stage handles an existing PENDING review by the current user (default: skip).",
    )
    parser.add_argument(
        "--event",
        choices=("REQUEST_CHANGES", "COMMENT", "APPROVE", "auto"),
        default="REQUEST_CHANGES",
        help="Default review event for --submit (default: REQUEST_CHANGES; 'auto' uses report verdict).",
    )
    parser.add_argument(
        "--pr-event",
        action="append",
        default=[],
        help="Repeatable per-PR event override, e.g. 'ufs-community/c3#9=APPROVE'.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        default=False,
        help="Non-interactive mode for --submit (accepts default/override events without prompting).",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        default=False,
        help="Open each PR's /files URL in the default browser during --walk-ui.",
    )
    parser.add_argument(
        "--token",
        type=str,
        default=None,
        help="Write-capable GitHub PAT (overrides UFS_PR_REVIEW_GITHUB_TOKEN / GITHUB_TOKEN / gh CLI).",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        help="Logging level: DEBUG, INFO, WARNING, ERROR.",
    )

    args = parser.parse_args(argv)
    configure_logging(level=args.log_level)

    if args.manifest is not None:
        if not args.manifest.is_file():
            logger.error("Manifest file not found: %s", args.manifest)
            sys.exit(1)
        targets, staged_path = load_targets_from_manifest(args.manifest)
    elif args.pr_url and args.payload:
        targets, staged_path = load_single_target(args.pr_url, args.payload, args.body)
    else:
        logger.error(
            "Provide either --manifest <stack_manifest.json> or both --pr-url and --payload."
        )
        sys.exit(1)

    if not targets:
        logger.info("No postable PR targets found; nothing to do.")
        return 0

    if args.walk_ui:
        return run_walk_ui(targets, open_browser=args.open)

    try:
        overrides = parse_pr_event_overrides(args.pr_event)
    except ValueError as exc:
        logger.error("%s", exc)
        sys.exit(1)

    settings = Settings()
    token = resolve_github_token(args.token or settings.github_token)
    if not token:
        logger.error(
            "GitHub authentication required. Pass --token or set UFS_PR_REVIEW_GITHUB_TOKEN / GITHUB_TOKEN."
        )
        sys.exit(1)

    client = GitHubClient(token=token)
    try:
        user_info = client.get_authenticated_user()
        auth_login = str(user_info.get("login") or "")
        if args.stage:
            return run_stage(
                client=client,
                targets=targets,
                auth_login=auth_login,
                staged_manifest_path=staged_path,
                on_existing_pending=args.on_existing_pending,
            )
        if args.submit:
            return run_submit(
                client=client,
                targets=targets,
                auth_login=auth_login,
                global_event=args.event,
                overrides=overrides,
                assume_yes=args.yes,
            )
        return run_dry_run(client=client, targets=targets, auth_login=auth_login)
    finally:
        client.close()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
