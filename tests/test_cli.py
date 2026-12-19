"""Unit tests for the CLI sync entrypoint."""

from pathlib import Path
from typing import Any

import pytest

from ufs_chem_pr_review_mcp.cli.sync import main, select_repositories
from ufs_chem_pr_review_mcp.config import RepoConfig
from ufs_chem_pr_review_mcp.models.common import RepoDomain, RepoTier


def test_cli_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert "ufs-chem-pr-review-sync" in captured.out or "usage:" in captured.out.lower()


def test_cli_missing_config(tmp_path: Path) -> None:
    nonexistent = tmp_path / "nope.yaml"
    with pytest.raises(SystemExit) as exc_info:
        main(["--config", str(nonexistent)])
    assert exc_info.value.code != 0


def test_cli_invalid_yaml_config(tmp_path: Path) -> None:
    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text("invalid_yaml: [", encoding="utf-8")
    with pytest.raises(SystemExit) as exc_info:
        main(["--config", str(bad_cfg)])
    assert exc_info.value.code != 0


def test_cli_full_run_with_pruning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "cli_test.sqlite3"
    cfg_file = tmp_path / "repos.yaml"
    cfg_file.write_text(
        """
repositories:
  - name: test/repoA
    url: https://github.com/test/repoA
    default_branch: main
    enabled: true
  - name: test/repoB
    url: https://github.com/test/repoB
    default_branch: develop
    enabled: false
""",
        encoding="utf-8",
    )

    # Mock sync_repository to avoid network
    def mock_sync(*args: Any, **kwargs: Any) -> int:
        return 5

    monkeypatch.setattr("ufs_chem_pr_review_mcp.cli.sync.sync_repository", mock_sync)

    ret = main(
        [
            "--config",
            str(cfg_file),
            "--db",
            str(db_file),
            "--create-db",
            "--token",
            "mock_token",
            "--repo",
            "test/repoA",
            "--retention-days",
            "30",
            "--max-records",
            "10",
        ]
    )
    assert ret == 0


def test_cli_no_matching_repos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "cli_test.sqlite3"
    cfg_file = tmp_path / "repos.yaml"
    cfg_file.write_text(
        """
repositories:
  - name: test/repoA
    url: https://github.com/test/repoA
    default_branch: main
    enabled: false
""",
        encoding="utf-8",
    )
    ret = main(
        [
            "--config",
            str(cfg_file),
            "--db",
            str(db_file),
            "--create-db",
            "--token",
            "mock_token",
        ]
    )
    assert ret == 0


def test_cli_sync_error_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "cli_test.sqlite3"
    cfg_file = tmp_path / "repos.yaml"
    cfg_file.write_text(
        """
repositories:
  - name: test/repoFail
    url: https://github.com/test/repoFail
    default_branch: main
    enabled: true
""",
        encoding="utf-8",
    )

    def mock_fail(*args: Any, **kwargs: Any) -> int:
        raise RuntimeError("Network boom")

    monkeypatch.setattr("ufs_chem_pr_review_mcp.cli.sync.sync_repository", mock_fail)
    ret = main(
        [
            "--config",
            str(cfg_file),
            "--db",
            str(db_file),
            "--create-db",
            "--token",
            "mock_token",
        ]
    )
    assert ret == 0


def test_cli_blocked_without_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "cli_test.sqlite3"
    cfg_file = tmp_path / "repos.yaml"
    cfg_file.write_text(
        """
repositories:
  - name: test/repoA
    url: https://github.com/test/repoA
    default_branch: main
    enabled: true
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "ufs_chem_pr_review_mcp.cli.sync.resolve_github_token",
        lambda *args, **kwargs: None,
    )

    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--config",
                str(cfg_file),
                "--db",
                str(db_file),
            ]
        )
    assert exc_info.value.code == 1


def test_cli_token_via_gh_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "cli_test.sqlite3"
    cfg_file = tmp_path / "repos.yaml"
    cfg_file.write_text(
        """
repositories:
  - name: test/repoA
    url: https://github.com/test/repoA
    default_branch: main
    enabled: true
""",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "ufs_chem_pr_review_mcp.cli.sync.resolve_github_token",
        lambda *args, **kwargs: "token_from_gh",
    )
    monkeypatch.setattr(
        "ufs_chem_pr_review_mcp.cli.sync.sync_repository", lambda *args, **kwargs: 1
    )

    ret = main(
        [
            "--config",
            str(cfg_file),
            "--db",
            str(db_file),
            "--create-db",
        ]
    )
    assert ret == 0


@pytest.fixture
def single_repo_cfg(tmp_path: Path) -> Path:
    cfg_file = tmp_path / "repos.yaml"
    cfg_file.write_text(
        """
repositories:
  - name: test/repoA
    url: https://github.com/test/repoA
    default_branch: main
    enabled: true
""",
        encoding="utf-8",
    )
    return cfg_file


def test_cli_requires_db_path(
    single_repo_cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_DB_PATH", raising=False)
    with pytest.raises(SystemExit) as exc_info:
        main(["--config", str(single_repo_cfg), "--token", "mock_token"])
    assert exc_info.value.code == 1


def test_cli_refuses_implicit_db_creation(
    tmp_path: Path, single_repo_cfg: Path
) -> None:
    db_file = tmp_path / "does_not_exist.sqlite3"
    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--config",
                str(single_repo_cfg),
                "--db",
                str(db_file),
                "--token",
                "mock_token",
            ]
        )
    assert exc_info.value.code == 1
    assert not db_file.exists()


def test_cli_existing_db_with_and_without_create_flag(
    tmp_path: Path, single_repo_cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ufs_chem_pr_review_mcp.db.repository import ReviewDatabase

    db_file = tmp_path / "existing.sqlite3"
    ReviewDatabase(db_file, create_if_missing=True).init_schema()
    monkeypatch.setenv("UFS_PR_REVIEW_DB_PATH", str(db_file))
    monkeypatch.setattr(
        "ufs_chem_pr_review_mcp.cli.sync.sync_repository", lambda *args, **kwargs: 1
    )

    # Incremental sync via UFS_PR_REVIEW_DB_PATH without --create-db
    assert main(["--config", str(single_repo_cfg), "--token", "mock_token"]) == 0

    # Passing --create-db on an existing DB warns and runs incremental sync safely
    assert (
        main(
            [
                "--config",
                str(single_repo_cfg),
                "--create-db",
                "--token",
                "mock_token",
            ]
        )
        == 0
    )


def test_cli_rejects_directory_db_path(tmp_path: Path, single_repo_cfg: Path) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(
            [
                "--config",
                str(single_repo_cfg),
                "--db",
                str(tmp_path),
                "--token",
                "mock_token",
            ]
        )
    assert exc_info.value.code == 1


def test_select_repositories_opt_in_guardrail() -> None:
    repos = [
        RepoConfig(
            name="ufs-community/CATChem",
            url="https://github.com/ufs-community/CATChem",
            enabled=True,
            domain=RepoDomain.CHEM,
            tier=RepoTier.CORE,
        ),
        RepoConfig(
            name="ufs-community/ufs-weather-model",
            url="https://github.com/ufs-community/ufs-weather-model",
            enabled=False,
            domain=RepoDomain.COUPLING,
            tier=RepoTier.ECOSYSTEM,
            group="ufs-weather-model",
        ),
        RepoConfig(
            name="NOAA-EMC/AQM",
            url="https://github.com/NOAA-EMC/AQM",
            enabled=False,
            domain=RepoDomain.CHEM,
            tier=RepoTier.ADJACENT,
            group="ufs-weather-model",
        ),
    ]

    assert [r.name for r in select_repositories(repos)] == ["ufs-community/CATChem"]
    assert [
        r.name for r in select_repositories(repos, with_groups=["ufs-weather-model"])
    ] == [
        "ufs-community/CATChem",
        "ufs-community/ufs-weather-model",
        "NOAA-EMC/AQM",
    ]
    assert [
        r.name for r in select_repositories(repos, groups=["ufs-weather-model"])
    ] == [
        "ufs-community/ufs-weather-model",
        "NOAA-EMC/AQM",
    ]
    assert [r.name for r in select_repositories(repos, repos=["noaa-emc/aqm"])] == [
        "NOAA-EMC/AQM"
    ]
    assert [r.name for r in select_repositories(repos, tiers=["ecosystem"])] == [
        "ufs-community/ufs-weather-model"
    ]
    assert len(select_repositories(repos, include_disabled=True)) == 3
    assert select_repositories(repos, groups=["nonexistent-group"]) == []

    # Empty --with-group "" alongside --repo must NOT match ungrouped disabled repos
    repos_with_ungrouped = [
        *repos,
        RepoConfig(
            name="test/ungrouped-disabled",
            url="https://github.com/test/ungrouped-disabled",
            enabled=False,
            group=None,
        ),
    ]
    selected_empty_group = select_repositories(
        repos_with_ungrouped,
        repos=["ufs-community/CATChem"],
        with_groups=[""],
    )
    assert [r.name for r in selected_empty_group] == ["ufs-community/CATChem"]


def test_cli_group_and_followup_diff_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "cli_group.sqlite3"
    cfg_file = tmp_path / "repos.yaml"
    cfg_file.write_text(
        """
repositories:
  - name: ufs-community/CATChem
    url: https://github.com/ufs-community/CATChem
    enabled: true
    domain: chem
    tier: core
  - name: ufs-community/ufs-weather-model
    url: https://github.com/ufs-community/ufs-weather-model
    enabled: false
    domain: coupling
    tier: ecosystem
    group: ufs-weather-model
""",
        encoding="utf-8",
    )

    calls: list[dict[str, Any]] = []

    def mock_sync(*args: Any, **kwargs: Any) -> int:
        calls.append(kwargs)
        return 0

    monkeypatch.setattr("ufs_chem_pr_review_mcp.cli.sync.sync_repository", mock_sync)

    assert (
        main(
            [
                "--config",
                str(cfg_file),
                "--db",
                str(db_file),
                "--create-db",
                "--token",
                "mock_token",
                "--skip-followup-diffs",
            ]
        )
        == 0
    )
    assert [c["repo_name"] for c in calls] == ["ufs-community/CATChem"]
    assert calls[0]["skip_followup_diffs"] is True

    calls.clear()
    assert (
        main(
            [
                "--config",
                str(cfg_file),
                "--db",
                str(db_file),
                "--token",
                "mock_token",
                "--group",
                "ufs-weather-model",
                "--with-followup-diffs",
                "--max-prs",
                "25",
                "--request-delay",
                "0.0",
                "--rate-limit-reserve",
                "400",
                "--max-requests-per-hour",
                "400",
                "--fail-on-rate-limit",
            ]
        )
        == 0
    )
    assert [c["repo_name"] for c in calls] == ["ufs-community/ufs-weather-model"]
    assert calls[0]["skip_followup_diffs"] is False
    assert calls[0]["max_prs"] == 25


@pytest.mark.parametrize(
    "bad_args",
    [
        ["--max-prs", "0"],
        ["--max-prs", "-1"],
        ["--max-requests-per-hour", "0"],
        ["--request-delay", "-0.5"],
        ["--rate-limit-reserve", "-10"],
    ],
)
def test_cli_rejects_invalid_numeric_flags(bad_args: list[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(bad_args)
    assert exc_info.value.code == 2


def test_cli_fail_on_rate_limit_exits_nonzero(
    tmp_path: Path, single_repo_cfg: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ufs_chem_pr_review_mcp.ingest.client import GitHubRateLimitError

    db_file = tmp_path / "rl.sqlite3"

    def mock_rl(*args: Any, **kwargs: Any) -> int:
        raise GitHubRateLimitError("Rate limit exhausted")

    monkeypatch.setattr("ufs_chem_pr_review_mcp.cli.sync.sync_repository", mock_rl)
    ret = main(
        [
            "--config",
            str(single_repo_cfg),
            "--db",
            str(db_file),
            "--create-db",
            "--token",
            "mock_token",
            "--fail-on-rate-limit",
        ]
    )
    assert ret == 1
