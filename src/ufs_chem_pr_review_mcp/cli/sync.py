"""CLI entrypoint: ufs-chem-pr-review-sync."""

import argparse
import sys
from pathlib import Path

from ufs_chem_pr_review_mcp.config import Settings, load_repositories_config
from ufs_chem_pr_review_mcp.db.pruning import prune_database
from ufs_chem_pr_review_mcp.db.repository import ReviewDatabase
from ufs_chem_pr_review_mcp.ingest.client import GitHubClient, resolve_github_token
from ufs_chem_pr_review_mcp.ingest.syncer import sync_repository
from ufs_chem_pr_review_mcp.logs import configure_logging, get_logger

logger = get_logger("cli.sync")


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
        type=str,
        default=None,
        help="Specific repository name to sync (e.g. ufs-community/CATChem).",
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

    args = parser.parse_args(argv)
    configure_logging(level=args.log_level)
    settings = Settings()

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

    client = GitHubClient(token=token)

    try:
        repos_to_sync = [
            r
            for r in repo_file.repositories
            if r.enabled and (args.repo is None or r.name == args.repo)
        ]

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
                )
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
