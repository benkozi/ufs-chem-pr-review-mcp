"""CLI entrypoint: ufs-chem-pr-review-sync."""

import argparse
import sys
from pathlib import Path

from ufs_chem_pr_review_mcp.config import (
    RepoConfig,
    Settings,
    is_cloud_synced_path,
    load_repositories_config,
)
from ufs_chem_pr_review_mcp.db.pruning import prune_database
from ufs_chem_pr_review_mcp.db.repository import ReviewDatabase
from ufs_chem_pr_review_mcp.ingest.client import (
    GitHubClient,
    GitHubRateLimitError,
    resolve_github_token,
)
from ufs_chem_pr_review_mcp.ingest.syncer import sync_repository
from ufs_chem_pr_review_mcp.logs import configure_logging, get_logger
from ufs_chem_pr_review_mcp.models.common import RepoTier

logger = get_logger("cli.sync")


def select_repositories(
    repositories: list[RepoConfig],
    *,
    repos: list[str] | None = None,
    groups: list[str] | None = None,
    with_groups: list[str] | None = None,
    tiers: list[str] | None = None,
    include_disabled: bool = False,
) -> list[RepoConfig]:
    """Select repositories to sync while enforcing the enabled-by-default guardrail."""
    repo_allow = {r.lower() for r in (repos or [])}
    group_allow = {g.lower() for g in (groups or [])}
    with_group_allow = {g.lower() for g in (with_groups or [])}
    tier_allow = {t.lower() for t in (tiers or [])}

    available_groups = sorted({r.group for r in repositories if r.group is not None})
    requested_groups = group_allow | with_group_allow
    if requested_groups:
        known_lower = {g.lower() for g in available_groups}
        unknown = sorted(requested_groups - known_lower)
        if unknown:
            logger.warning(
                "Unknown repository group(s): %s. Available groups: %s",
                ", ".join(unknown),
                ", ".join(available_groups) or "(none)",
            )

    has_explicit_allowlist = bool(repo_allow or group_allow or tier_allow)
    selected: list[RepoConfig] = []
    for r in repositories:
        r_group = r.group.lower() if r.group else ""
        if include_disabled:
            selected.append(r)
        elif has_explicit_allowlist:
            if (
                r.name.lower() in repo_allow
                or (r_group and r_group in group_allow)
                or r.tier.value.lower() in tier_allow
                or (
                    with_group_allow
                    and (r.enabled or (r_group and r_group in with_group_allow))
                )
            ):
                selected.append(r)
        elif with_group_allow:
            if r.enabled or (r_group and r_group in with_group_allow):
                selected.append(r)
        elif r.enabled:
            selected.append(r)

    return selected


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for repository review sync and pruning."""
    parser = argparse.ArgumentParser(
        prog="ufs-chem-pr-review-sync",
        description="Sync historical PR reviews from UFS-Chem GitHub repositories into local SQLite database.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/repositories.yaml"),
        help="Path to repositories configuration YAML file.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Path to SQLite database file (overrides UFS_PR_REVIEW_DB_PATH).",
    )
    parser.add_argument(
        "--create-db",
        action="store_true",
        default=False,
        help=(
            "Explicitly allow creating a new SQLite database file from scratch if it "
            "does not exist. Never enabled by default."
        ),
    )
    parser.add_argument(
        "--repo",
        action="append",
        default=None,
        help="Specific repository name to sync (repeatable, case-insensitive; overrides enabled: false).",
    )
    parser.add_argument(
        "--group",
        action="append",
        default=None,
        help="Sync only repositories belonging to this opt-in group (repeatable, e.g. --group ufs-weather-model).",
    )
    parser.add_argument(
        "--with-group",
        action="append",
        default=None,
        help="Sync default enabled repositories plus this opt-in group (repeatable, e.g. --with-group ufs-weather-model).",
    )
    parser.add_argument(
        "--tier",
        action="append",
        choices=[t.value for t in RepoTier],
        default=None,
        help="Sync repositories in the specified tier (repeatable; overrides enabled: false).",
    )
    parser.add_argument(
        "--include-disabled",
        action="store_true",
        default=False,
        help="Include all configured repositories regardless of enabled: false.",
    )
    parser.add_argument(
        "--max-prs",
        type=int,
        default=None,
        help="Maximum number of pull requests to sync per repository.",
    )
    diff_group = parser.add_mutually_exclusive_group()
    diff_group.add_argument(
        "--skip-followup-diffs",
        action="store_true",
        default=False,
        help="Skip commit diff follow-up tracking for all selected repositories.",
    )
    diff_group.add_argument(
        "--with-followup-diffs",
        action="store_true",
        default=False,
        help="Force commit diff follow-up tracking even for adjacent/ecosystem repositories.",
    )
    parser.add_argument(
        "--full-resync",
        action="store_true",
        default=False,
        help="Bypass incremental updated_at short-circuiting and re-sync all PRs within --max-prs.",
    )
    parser.add_argument(
        "--request-delay",
        type=float,
        default=0.2,
        help="Polite delay in seconds between consecutive GitHub API requests (default: 0.2).",
    )
    parser.add_argument(
        "--rate-limit-reserve",
        type=int,
        default=500,
        help="Proactive X-RateLimit-Remaining floor before slowing/waiting for reset (default: 500).",
    )
    parser.add_argument(
        "--max-requests-per-hour",
        type=int,
        default=None,
        help="Optional self-imposed hourly request ceiling (e.g. 400) for ultra-polite backfills.",
    )
    parser.add_argument(
        "--fail-on-rate-limit",
        action="store_true",
        default=False,
        help="Exit immediately on rate-limit exhaustion instead of waiting for reset.",
    )
    parser.add_argument(
        "--token",
        type=str,
        default=None,
        help="GitHub Personal Access Token (overrides settings/gh CLI).",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=None,
        help="Prune records older than specified days.",
    )
    parser.add_argument(
        "--max-records",
        type=int,
        default=None,
        help="Prune repository records to max pull requests.",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        help="Logging level: DEBUG, INFO, WARNING, ERROR.",
    )
    parser.add_argument(
        "--reclassify",
        action="store_true",
        default=False,
        help="Re-run offline category classification across all stored rows in the database (no GitHub API calls).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Preview changes without modifying the database (used with --reclassify).",
    )
    parser.add_argument(
        "--allow-cloud-write",
        action="store_true",
        default=False,
        help="Allow mutating a SQLite database located inside a cloud-synced folder (Dropbox, Google Drive, OneDrive).",
    )

    args = parser.parse_args(argv)
    if args.max_prs is not None and args.max_prs < 1:
        parser.error("--max-prs must be >= 1")
    if args.max_requests_per_hour is not None and args.max_requests_per_hour < 1:
        parser.error("--max-requests-per-hour must be >= 1")
    if args.request_delay < 0:
        parser.error("--request-delay must be >= 0")
    if args.rate_limit_reserve < 0:
        parser.error("--rate-limit-reserve must be >= 0")

    configure_logging(level=args.log_level)
    settings = Settings()

    if args.reclassify:
        raw_reclass_path = args.db or settings.db_path
        if raw_reclass_path is None:
            logger.error(
                "No database path provided. Pass --db <path> or set UFS_PR_REVIEW_DB_PATH."
            )
            sys.exit(1)
        reclass_path = raw_reclass_path.expanduser()
        if not reclass_path.is_file():
            logger.error("Database file does not exist: %s.", reclass_path)
            sys.exit(1)
        if (
            not args.dry_run
            and is_cloud_synced_path(reclass_path)
            and not args.allow_cloud_write
        ):
            logger.error(
                "Refusing to mutate a live cloud-synced SQLite database in place: %s. "
                "Copy it to a local path first, run --reclassify there, and atomically replace it "
                "(or pass --allow-cloud-write to override).",
                reclass_path,
            )
            return 1
        db = ReviewDatabase(
            reclass_path, read_only=args.dry_run, create_if_missing=False
        )
        summary = db.reclassify_comments(dry_run=args.dry_run)
        mode_label = "DRY RUN" if summary.dry_run else "APPLIED"
        logger.info(
            "Reclassification (%s): scanned %d rows, %d changed.",
            mode_label,
            summary.total_scanned,
            summary.changed_count,
        )
        for transition, count in summary.transitions.items():
            logger.info("  %s: %d", transition, count)
        return 0

    cfg_path = args.config
    if not cfg_path.exists():
        logger.error(f"Configuration file not found: {cfg_path}")
        sys.exit(1)

    try:
        repo_file = load_repositories_config(cfg_path)
    except Exception as e:
        logger.error(f"Error loading repository configuration: {e}")
        sys.exit(1)

    token = resolve_github_token(args.token or settings.github_token)
    if not token:
        logger.error(
            "GitHub authentication required: 'gh' is not authenticated. "
            "Please authenticate via 'gh auth login' or provide a token via --token, UFS_PR_REVIEW_GITHUB_TOKEN, or GITHUB_TOKEN."
        )
        sys.exit(1)

    raw_db_path = args.db or settings.db_path
    if raw_db_path is None:
        logger.error(
            "No database path provided. Pass --db <path> or set UFS_PR_REVIEW_DB_PATH."
        )
        sys.exit(1)

    db_path = raw_db_path.expanduser()
    if db_path.is_dir():
        logger.error(
            "Database path points to a directory, not a SQLite file: %s. "
            "Pass a file path via --db <path> or UFS_PR_REVIEW_DB_PATH.",
            db_path,
        )
        sys.exit(1)
    if not db_path.exists():
        if not args.create_db:
            logger.error(
                "Database file does not exist: %s. Refusing to create a database by default. "
                "Pass --create-db to explicitly create a new database from scratch "
                "(or use the 'create-review-db' skill).",
                db_path,
            )
            sys.exit(1)
        db = ReviewDatabase(db_path, create_if_missing=True)
        db.init_schema()
        logger.info("Created new review database from scratch at %s.", db_path)
    else:
        if args.create_db:
            logger.warning(
                "Database already exists at %s; skipping creation and running incremental sync.",
                db_path,
            )
        db = ReviewDatabase(db_path, create_if_missing=False)
        db.init_schema()

    client = GitHubClient(
        token=token,
        request_delay=args.request_delay,
        rate_limit_reserve=args.rate_limit_reserve,
        max_requests_per_hour=args.max_requests_per_hour,
        wait_on_rate_limit=not args.fail_on_rate_limit,
    )

    skip_diffs_override: bool | None = None
    if args.skip_followup_diffs:
        skip_diffs_override = True
    elif args.with_followup_diffs:
        skip_diffs_override = False

    try:
        repos_to_sync = select_repositories(
            repo_file.repositories,
            repos=args.repo,
            groups=args.group,
            with_groups=args.with_group,
            tiers=args.tier,
            include_disabled=args.include_disabled,
        )
        skipped_disabled = len(repo_file.repositories) - len(repos_to_sync)
        logger.info(
            "Selected %d repository(ies) to sync (%d skipped): %s",
            len(repos_to_sync),
            skipped_disabled,
            ", ".join(r.name for r in repos_to_sync) or "(none)",
        )

        if not repos_to_sync:
            logger.warning("No matching repositories found to sync.")

        for r in repos_to_sync:
            try:
                sync_repository(
                    client=client,
                    db=db,
                    repo_name=r.name,
                    repo_url=r.url,
                    default_branch=r.default_branch,
                    domain=r.domain,
                    tier=r.tier,
                    base_weight=r.weight,
                    max_prs=args.max_prs,
                    skip_followup_diffs=skip_diffs_override,
                    full_resync=args.full_resync,
                    fail_on_rate_limit=args.fail_on_rate_limit,
                )
            except GitHubRateLimitError as e:
                logger.error(
                    "Rate limit exhausted while syncing %s (--fail-on-rate-limit): %s",
                    r.name,
                    e,
                )
                db.checkpoint()
                return 1
            except Exception as e:
                logger.error(f"Failed to sync repository {r.name}: {e}")

        # Run pruning if specified
        retention = args.retention_days or settings.retention_days
        if retention or args.max_records:
            conn = db.get_connection()
            try:
                pruned = prune_database(
                    conn=conn,
                    retention_days=retention,
                    max_records_per_repo=args.max_records,
                )
                logger.info(
                    f"Database pruning finished. Total records pruned: {pruned}"
                )
            finally:
                conn.close()

        # Flush WAL sidecar into main SQLite file for single-file portability
        db.checkpoint()

    finally:
        client.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
