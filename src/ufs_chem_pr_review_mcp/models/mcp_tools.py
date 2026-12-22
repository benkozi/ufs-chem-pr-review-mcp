"""Input and output schemas for MCP tools and resources."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ufs_chem_pr_review_mcp.models.common import (
    OutputFormat,
    ReviewCategory,
    ReviewMode,
    SupportedLanguage,
)
from ufs_chem_pr_review_mcp.models.github import ExistingPrComment
from ufs_chem_pr_review_mcp.models.patch import CodePatch
from ufs_chem_pr_review_mcp.models.review import ReviewCommentRecord


class GuidelineResourceInfo(BaseModel):
    """Metadata describing an available MCP coding or review guideline resource."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: str = Field(
        description="Short identifier slug for the guideline category (e.g., 'fortran', 'ee2-review-gate', 'github-actions')."
    )
    uri: str = Field(
        description="Full MCP resource URI (e.g., 'ufs-chem://guidelines/fortran')."
    )
    description: str = Field(
        description="Concise summary of the standards, rules, and target files covered by this guideline."
    )
    upstream_source: str = Field(
        default="NOAA-EMC/omd-skills",
        description="Authoritative upstream repository or specification from which this guideline is synchronized.",
    )


class BaseEvaluateInput(BaseModel):
    """Base schema for evaluation options shared across diff and PR evaluators."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    output_format: OutputFormat = Field(
        default=OutputFormat.MARKDOWN,
        description="Desired output format: markdown, github_json, patch, both, or all",
    )
    review_mode: ReviewMode = Field(
        default=ReviewMode.SUMMARY_AND_INLINE,
        description="Review detail mode: summary_and_inline, summary_only, or inline_only",
    )
    include_ponytail_audit: bool = Field(
        default=True, description="Whether to include ponytail over-engineering checks"
    )
    max_context_comments: int = Field(
        default=15,
        ge=1,
        le=50,
        description="Maximum number of historical matching comments to retrieve",
    )


class EvaluatePrInput(BaseEvaluateInput):
    """Input payload for evaluate_pr MCP tool."""

    repo: str | None = Field(
        default=None,
        description="Target repository in owner/repo format, e.g. 'ufs-community/CATChem'",
    )
    pr_number: int | None = Field(
        default=None, ge=1, description="Pull request number on GitHub to evaluate"
    )
    pr_url: str | None = Field(
        default=None,
        description="Full GitHub PR URL (e.g. 'https://github.com/ufs-community/CATChem/pull/123')",
    )

    @model_validator(mode="after")
    def validate_target(self) -> "EvaluatePrInput":
        if not self.pr_url and not (self.repo and self.pr_number):
            raise ValueError("Must provide either pr_url or both repo and pr_number.")
        return self


class EvaluateDiffInput(BaseEvaluateInput):
    """Input payload for evaluate_diff MCP tool."""

    diff_text: str = Field(description="Unified git diff text to evaluate")
    target_repo: str = Field(
        default="ufs-community/CATChem",
        description="Repository context to match historical rules against",
    )


class SearchReviewHistoryInput(BaseModel):
    """Input payload for search_review_history MCP tool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str = Field(
        description="Full-text search query across historical comments and code snippets"
    )
    repo: str | None = Field(
        default=None, description="Optional filter by repository name"
    )
    language: SupportedLanguage | None = Field(
        default=None, description="Optional filter by language"
    )
    category: ReviewCategory | None = Field(
        default=None, description="Optional filter by review category"
    )
    min_criticality: int | None = Field(
        default=None,
        ge=1,
        le=5,
        description="Filter for comments with criticality >= min_criticality",
    )
    has_diff_followup_only: bool = Field(
        default=False,
        description="Filter for comments that successfully prompted code modifications",
    )
    limit: int = Field(default=10, ge=1, le=50, description="Maximum results to return")


class PonytailFinding(BaseModel):
    """Over-engineering finding identified by Ponytail heuristics."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_path: str = Field(description="Path to the file evaluated")
    line_number: int = Field(description="Line number in the new code")
    tag: str = Field(description="Ponytail tag: delete, stdlib, native, yagni, shrink")
    what_to_cut: str = Field(description="Specific over-engineering element to cut")
    replacement: str = Field(
        description="Suggested lean replacement or standard library alternative"
    )
    lines_saved_estimate: int = Field(
        ge=0, description="Estimated lines of code removable"
    )
    original_code: str | None = Field(
        default=None,
        description="Exact lines of code identified for removal or simplification",
    )
    replacement_code: str | None = Field(
        default=None,
        description="Exact drop-in replacement code (empty string if deleted)",
    )
    patch: CodePatch | None = Field(
        default=None, description="Machine-applicable code patch hunk"
    )


class DomainFinding(BaseModel):
    """Domain-specific correctness finding for atmospheric chemistry code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_path: str = Field(description="Path to the file evaluated")
    line_number: int = Field(description="Line number in the new code")
    rule_name: str = Field(
        description="Domain rule name, e.g. chemistry_unit_mismatch, nuopc_state_leaking"
    )
    category: ReviewCategory = Field(description="Category of the domain finding")
    criticality: int = Field(ge=1, le=5, description="Criticality ranking (1 to 5)")
    explanation: str = Field(
        description="Explanation of the domain finding and recommendation"
    )
    original_code: str | None = Field(
        default=None,
        description="Exact problematic code snippet identified by domain rule",
    )
    replacement_code: str | None = Field(
        default=None, description="Exact corrected replacement snippet"
    )
    patch: CodePatch | None = Field(
        default=None, description="Machine-applicable code patch hunk"
    )


class DatabaseUnavailableResponse(BaseModel):
    """Structured response returned by DB-backed MCP tools when running in DB-less mode."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    database_enabled: bool = Field(
        default=False,
        description="Indicates whether an external SQLite review database is active",
    )
    tool: str = Field(description="Name of the MCP tool that requested database access")
    configured_env_var: str = Field(
        default="UFS_PR_REVIEW_DB_PATH",
        description="Environment variable used to configure the external SQLite review database",
    )
    message: str = Field(
        description="Human-readable explanation and setup instructions for attaching or creating a database"
    )


class ChangedFileSummary(BaseModel):
    """Summary metadata for a single file modified in a pull request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(description="Repository-relative file path")
    status: str = Field(
        default="modified",
        description="GitHub file change status (added, modified, removed, renamed)",
    )
    additions: int = Field(default=0, ge=0, description="Number of lines added")
    deletions: int = Field(default=0, ge=0, description="Number of lines deleted")


class SubmoduleCiEntry(BaseModel):
    """CI status summary for a single recursively updated git submodule pointer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    submodule_path: str = Field(
        description="Relative path of the updated submodule (e.g. 'extern/CECE' or 'extern/CECE/extern/helm')"
    )
    depth: int = Field(
        ge=1, description="Recursion depth (1 for direct PR submodule, 2+ for nested)"
    )
    repo: str = Field(
        description="Resolved GitHub repository in 'owner/repo' format (or raw URL if non-GitHub)"
    )
    old_sha: str | None = Field(
        default=None, description="Previous 40-char submodule commit SHA, if any"
    )
    new_sha: str = Field(description="Updated 40-char submodule commit SHA")
    ci_running: bool = Field(
        default=False,
        description="Whether any check-run, workflow run, or commit status is currently queued or in progress",
    )
    ci_running_count: int = Field(
        default=0, ge=0, description="Number of currently running or queued CI jobs"
    )
    ci_status_summary: str = Field(
        description="Human-readable CI status summary (e.g. 'PASSED (4/4)', 'NO CI', 'UNREACHABLE (...)')"
    )


class ReviewContextResponse(BaseModel):
    """Structured context payload served by evaluate_pr and evaluate_diff."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(description="Repository evaluated")
    pr_number: int | None = Field(
        default=None, description="PR number, if evaluated from GitHub"
    )
    base_sha: str | None = Field(
        default=None, description="Pinned base commit SHA of the pull request"
    )
    head_sha: str | None = Field(
        default=None, description="Pinned head commit SHA of the pull request"
    )
    review_mode: ReviewMode = Field(description="Review mode requested")
    database_enabled: bool = Field(
        default=True,
        description="Whether historical review precedent lookup was backed by an active SQLite database",
    )
    db_path: str | None = Field(
        default=None,
        description="Resolved path to the active SQLite review database, if configured",
    )
    latest_indexed_at: str | None = Field(
        default=None,
        description="Latest indexed review comment timestamp for the target repository",
    )
    is_cloud_synced: bool = Field(
        default=False,
        description="Whether the configured SQLite database resides in a live cloud-synced directory",
    )
    touched_files: list[str] = Field(description="List of files modified in the PR")
    changed_files: list[ChangedFileSummary] = Field(
        default_factory=list,
        description="Structured per-file change metadata (status, additions, deletions)",
    )
    detected_languages: list[SupportedLanguage] = Field(
        description="Languages touched in this diff"
    )
    historical_matches: list[ReviewCommentRecord] = Field(
        description="Historical review comments ranked by match_score"
    )
    ponytail_findings: list[PonytailFinding] = Field(
        default_factory=list,
        description="Automated ponytail over-engineering audit findings",
    )
    domain_findings: list[DomainFinding] = Field(
        default_factory=list, description="Automated UFS-Chem domain rule findings"
    )
    suggested_patches: list[CodePatch] = Field(
        default_factory=list,
        description="All machine-applicable code patches from automated rules",
    )
    diff_text: str | None = Field(
        default=None,
        description="Normalized unified diff text of the evaluated changes (None when include_diff=False)",
    )
    diff_output_path: str | None = Field(
        default=None,
        description="Path where the raw PR diff was written on disk when diff_output_path was requested",
    )
    existing_pr_comments: list[ExistingPrComment] = Field(
        default_factory=list,
        description="Existing live PR review comments, issue discussions, and pending drafts",
    )
    submodule_ci_entries: list[SubmoduleCiEntry] = Field(
        default_factory=list,
        description="Recursively checked CI status entries for updated git submodules",
    )
    submodule_ci_markdown: str | None = Field(
        default=None,
        description="Ready-to-paste markdown table for the Updated Submodule CI Status section",
    )
    critical_summary_prompt: str = Field(
        description="Instructions for the client LLM on synthesizing these findings into the critical summary"
    )


class GeneratePatchInput(BaseModel):
    """Input payload for generate_patch MCP tool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    patches: list[CodePatch] = Field(
        description="List of code patches to assemble into a unified diff"
    )
