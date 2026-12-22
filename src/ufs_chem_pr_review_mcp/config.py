"""Configuration models and settings for ufs-chem-pr-review-mcp."""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ufs_chem_pr_review_mcp.models.common import RepoDomain, RepoTier


class RetrievalWeightsConfig(BaseModel):
    """Tunable retrieval scoring and diversity weights loaded from repositories.yaml."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    same_repo_multiplier: float = Field(
        default=1.25,
        ge=0.0,
        le=5.0,
        description="Score multiplier for historical comments from the exact target repository",
    )
    same_domain_multiplier: float = Field(
        default=1.0,
        ge=0.0,
        le=5.0,
        description="Score multiplier for comments from another repository in the same domain",
    )
    adjacent_domain_multiplier: float = Field(
        default=0.75,
        ge=0.0,
        le=5.0,
        description="Score multiplier for comments from an adjacent domain (e.g. chem <-> atmosphere/coupling)",
    )
    distant_domain_multiplier: float = Field(
        default=0.35,
        ge=0.0,
        le=5.0,
        description="Score multiplier for comments from a distant domain (e.g. chem <-> ocean/waves/land)",
    )
    cross_cutting_floor: float = Field(
        default=0.75,
        ge=0.0,
        le=5.0,
        description="Minimum multiplier floor for portable engineering categories (ESMF/NUOPC, HPC, CMake, CI)",
    )
    same_repo_exact_path_bonus: float = Field(
        default=50.0,
        ge=0.0,
        le=200.0,
        description="Additive score bonus when a comment matches the exact file path in the same repository",
    )
    cross_repo_exact_path_bonus: float = Field(
        default=15.0,
        ge=0.0,
        le=200.0,
        description="Additive score bonus when a comment matches the exact file path in a different repository",
    )
    max_non_target_repo_fraction: float = Field(
        default=0.34,
        gt=0.0,
        le=1.0,
        description="Maximum fraction of final returned results any single non-target repository may occupy",
    )


class RepoConfig(BaseModel):
    """Configuration for a monitored GitHub repository."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(
        description="Full GitHub repository name, e.g. ufs-community/CATChem"
    )
    url: str = Field(description="GitHub repository URL")
    default_branch: str = Field(
        default="main", description="Default branch to evaluate"
    )
    enabled: bool = Field(
        default=True,
        description=(
            "Whether to include in default sync runs; if false, skipped unless "
            "explicitly opted in via --group, --with-group, --tier, --repo, or --include-disabled"
        ),
    )
    domain: RepoDomain = Field(
        default=RepoDomain.CHEM,
        description="Primary scientific or engineering domain for retrieval weighting",
    )
    tier: RepoTier = Field(
        default=RepoTier.CORE,
        description="Sync priority tier (core, adjacent, ecosystem)",
    )
    group: str | None = Field(
        default=None,
        description="Optional opt-in repository group identifier (e.g. 'ufs-weather-model')",
    )
    weight: float = Field(
        default=1.0,
        ge=0.0,
        le=2.0,
        description="Base repository relevance multiplier during cross-repo precedent retrieval",
    )


class RepositoriesFile(BaseModel):
    """Container schema for the repositories.yaml configuration file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    retrieval: RetrievalWeightsConfig = Field(
        default_factory=RetrievalWeightsConfig,
        description="Optional retrieval weighting and diversity parameters",
    )
    repositories: list[RepoConfig] = Field(
        description="List of configured UFS-Chem and opt-in UFS ecosystem repositories"
    )


class Settings(BaseSettings):
    """Application-wide settings configured via environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="UFS_PR_REVIEW_",
        extra="forbid",
        case_sensitive=False,
    )

    github_token: str | None = Field(
        default=None, description="GitHub Personal Access Token for API requests"
    )
    db_path: Path | None = Field(
        default=None,
        description=(
            "Optional path to an existing external SQLite review database "
            "(env: UFS_PR_REVIEW_DB_PATH). When unset or missing, the MCP server "
            "runs in DB-less mode without creating a database."
        ),
    )
    config_file: Path = Field(
        default=Path("config/repositories.yaml"),
        description="Path to the repositories configuration YAML file",
    )
    log_level: str = Field(
        default="INFO", description="Logging level: DEBUG, INFO, WARNING, ERROR"
    )
    retention_days: int | None = Field(
        default=None, description="Optional retention days for database pruning"
    )

    @field_validator("db_path", mode="before")
    @classmethod
    def _normalize_db_path(cls, value: str | Path | None) -> Path | None:
        """Normalize empty strings to None and expand user home tildes."""
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            return Path(stripped).expanduser()
        return value.expanduser()


_CLOUD_SYNC_MARKERS = (
    "dropbox",
    "google drive",
    "googledrive",
    "onedrive",
    "icloud",
    "cloudstorage",
)


def is_cloud_synced_path(path: Path | None) -> bool:
    """Return True if the path appears to reside inside a live cloud-synced directory."""
    if path is None:
        return False
    raw = str(path.expanduser()).lower()
    return any(marker in raw for marker in _CLOUD_SYNC_MARKERS)


def load_repositories_config(config_path: Path) -> RepositoriesFile:
    """Load and validate the repository configuration file."""
    if not config_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {config_path}")
    raw_content = config_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_content)
    return RepositoriesFile.model_validate(data)
