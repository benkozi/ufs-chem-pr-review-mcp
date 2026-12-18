"""Tests for configuration settings and repositories loader."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from ufs_chem_pr_review_mcp.config import (
    RepoConfig,
    RetrievalWeightsConfig,
    Settings,
    load_repositories_config,
)
from ufs_chem_pr_review_mcp.models.common import RepoDomain, RepoTier


def test_repo_config_valid() -> None:
    repo = RepoConfig(
        name="ufs-community/CATChem",
        url="https://github.com/ufs-community/CATChem",
        default_branch="develop",
        enabled=True,
    )
    assert repo.name == "ufs-community/CATChem"
    assert repo.default_branch == "develop"
    assert repo.enabled is True
    assert repo.domain == RepoDomain.CHEM
    assert repo.tier == RepoTier.CORE
    assert repo.group is None
    assert repo.weight == 1.0


def test_repo_config_opt_in_fields() -> None:
    repo = RepoConfig(
        name="ufs-community/ufs-weather-model",
        url="https://github.com/ufs-community/ufs-weather-model",
        default_branch="develop",
        enabled=False,
        domain=RepoDomain.COUPLING,
        tier=RepoTier.ECOSYSTEM,
        group="ufs-weather-model",
        weight=0.9,
    )
    assert repo.enabled is False
    assert repo.domain == RepoDomain.COUPLING
    assert repo.tier == RepoTier.ECOSYSTEM
    assert repo.group == "ufs-weather-model"
    assert repo.weight == 0.9

    with pytest.raises(ValidationError):
        RepoConfig(
            name="test/repo",
            url="https://github.com/test/repo",
            weight=-0.1,
        )


def test_retrieval_weights_config_defaults_and_validation() -> None:
    weights = RetrievalWeightsConfig()
    assert weights.same_repo_multiplier == 1.25
    assert weights.same_domain_multiplier == 1.0
    assert weights.adjacent_domain_multiplier == 0.75
    assert weights.distant_domain_multiplier == 0.35
    assert weights.cross_cutting_floor == 0.75
    assert weights.same_repo_exact_path_bonus == 50.0
    assert weights.cross_repo_exact_path_bonus == 15.0
    assert weights.max_non_target_repo_fraction == 0.34

    with pytest.raises(ValidationError):
        RetrievalWeightsConfig(max_non_target_repo_fraction=0.0)

    with pytest.raises(ValidationError):
        RetrievalWeightsConfig(unknown_knob=1.0)  # type: ignore[call-arg]


def test_repo_config_frozen_and_forbid_extra() -> None:
    repo = RepoConfig(
        name="test/repo",
        url="https://github.com/test/repo",
    )
    with pytest.raises(ValidationError):
        repo.name = "new/name"  # type: ignore[misc]

    with pytest.raises(ValidationError):
        RepoConfig(
            name="test/repo",
            url="https://github.com/test/repo",
            extra_field="disallowed",  # type: ignore[call-arg]
        )


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("UFS_PR_REVIEW_LOG_LEVEL", raising=False)
    monkeypatch.delenv("UFS_PR_REVIEW_DB_PATH", raising=False)
    settings = Settings()
    assert settings.log_level == "INFO"
    assert settings.github_token is None
    assert settings.db_path is None


def test_settings_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UFS_PR_REVIEW_GITHUB_TOKEN", "ghp_mock123")
    monkeypatch.setenv("UFS_PR_REVIEW_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("UFS_PR_REVIEW_RETENTION_DAYS", "90")
    monkeypatch.setenv("UFS_PR_REVIEW_DB_PATH", "~/external/ufs_reviews.sqlite3")
    settings = Settings()
    assert settings.github_token == "ghp_mock123"
    assert settings.log_level == "DEBUG"
    assert settings.retention_days == 90
    assert settings.db_path == Path("~/external/ufs_reviews.sqlite3").expanduser()


def test_settings_db_path_normalization(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UFS_PR_REVIEW_DB_PATH", "   ")
    assert Settings().db_path is None

    monkeypatch.setenv("UFS_PR_REVIEW_DB_PATH", "")
    assert Settings().db_path is None

    direct = Settings(db_path=Path("~/custom.sqlite3"))
    assert direct.db_path == Path("~/custom.sqlite3").expanduser()


def test_settings_ignores_ambient_db_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UFS_PR_REVIEW_DB_PATH", raising=False)
    monkeypatch.setenv("DB_PATH", "/tmp/unrelated_app.sqlite3")
    assert Settings().db_path is None


def test_load_repositories_config_existing(tmp_path: Path) -> None:
    yaml_content = """
repositories:
  - name: test/repo1
    url: https://github.com/test/repo1
    default_branch: main
    enabled: true
"""
    cfg_file = tmp_path / "repos.yaml"
    cfg_file.write_text(yaml_content, encoding="utf-8")
    loaded = load_repositories_config(cfg_file)
    assert len(loaded.repositories) == 1
    assert loaded.repositories[0].name == "test/repo1"


def test_load_repositories_config_missing_file(tmp_path: Path) -> None:
    missing = tmp_path / "nonexistent.yaml"
    with pytest.raises(FileNotFoundError):
        load_repositories_config(missing)


def test_load_repositories_config_invalid_yaml(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad.yaml"
    bad_file.write_text("repositories: not_a_list", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_repositories_config(bad_file)


def test_load_repositories_config_with_retrieval_block(tmp_path: Path) -> None:
    yaml_content = """
retrieval:
  same_repo_multiplier: 1.5
  distant_domain_multiplier: 0.2
repositories:
  - name: test/repo1
    url: https://github.com/test/repo1
"""
    cfg_file = tmp_path / "repos.yaml"
    cfg_file.write_text(yaml_content, encoding="utf-8")
    loaded = load_repositories_config(cfg_file)
    assert loaded.retrieval.same_repo_multiplier == 1.5
    assert loaded.retrieval.distant_domain_multiplier == 0.2
    assert loaded.retrieval.cross_cutting_floor == 0.75


def test_default_repositories_yaml_opt_in_guardrail() -> None:
    loaded = load_repositories_config(Path("config/repositories.yaml"))
    enabled_names = {r.name for r in loaded.repositories if r.enabled}
    disabled_wm = [r for r in loaded.repositories if r.group == "ufs-weather-model"]

    assert "ufs-community/CATChem" in enabled_names
    assert "NOAA-EMC/HELM" in enabled_names
    assert len(disabled_wm) == 7
    assert all(not r.enabled for r in disabled_wm)
    assert "ufs-community/ufs-weather-model" not in enabled_names
