"""Pydantic models for recursive PR stack manifests and staged review tracking."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StackNodeKind(str, Enum):
    """Classification of a node in a recursive PR stack."""

    OPEN_PR = "open_pr"
    MERGED_PR = "merged_pr"
    CLOSED_PR = "closed_pr"
    COMMIT_RANGE_ONLY = "commit_range_only"
    UNREACHABLE = "unreachable"


class ResolutionMethod(str, Enum):
    """How a submodule update was mapped to a PR or commit range."""

    ROOT = "root"
    PR_BODY_LINK = "pr_body_link"
    COMMIT_PULLS_API = "commit_pulls_api"
    FORK_HEAD_API = "fork_head_api"
    COMPARE_FALLBACK = "compare_fallback"
    FAILED = "failed"


ReviewSubmissionEvent = Literal["REQUEST_CHANGES", "COMMENT", "APPROVE"]


class StackNode(BaseModel):
    """A single repository/PR node in a recursive submodule review stack."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: str = Field(
        description="Stable directory-safe identifier, e.g. '00_ufs-weather-model_pr3472'"
    )
    depth: int = Field(ge=0, description="Recursion depth (0 for root PR)")
    parent_node_id: str | None = Field(
        default=None,
        description="node_id of the parent repository that bumped this submodule",
    )
    submodule_path: str | None = Field(
        default=None,
        description="Path of this submodule inside its parent repository",
    )
    repo: str = Field(description="Canonical GitHub repository in owner/repo format")
    fork_repo: str | None = Field(
        default=None,
        description="Fork owner/repo from .gitmodules if different from canonical repo",
    )
    pr_number: int | None = Field(
        default=None,
        ge=1,
        description="Associated GitHub PR number if discovered",
    )
    pr_url: str | None = Field(
        default=None,
        description="Full GitHub URL of the associated PR",
    )
    pr_title: str | None = Field(
        default=None,
        description="Title of the associated PR",
    )
    pr_author: str | None = Field(
        default=None,
        description="GitHub login of the PR author, used for self-review guardrails",
    )
    kind: StackNodeKind = Field(
        description="Reviewability classification of this stack node"
    )
    resolution_method: ResolutionMethod = Field(
        description="Discovery signal that resolved this node"
    )
    base_sha: str | None = Field(
        default=None,
        description="Old submodule commit SHA or PR base SHA",
    )
    head_sha: str | None = Field(
        default=None,
        description="New submodule commit SHA or PR head SHA",
    )
    sha_matches_pr_head: bool | None = Field(
        default=None,
        description="True if parent gitlink new_sha matches linked PR head_sha (False flags drift)",
    )
    changed_files_count: int = Field(
        default=0,
        ge=0,
        description="Total number of files modified in this PR or commit range",
    )
    postable: bool = Field(
        description="True when a pending GitHub PR review can be staged on this node"
    )
    recommended_verdict: ReviewSubmissionEvent | None = Field(
        default=None,
        description="Recommended GitHub review event parsed from review.md (APPROVE, REQUEST_CHANGES, or COMMENT)",
    )
    warning: str | None = Field(
        default=None,
        description="Non-fatal warning (e.g., SHA mismatch, unreachable submodule, truncated diff)",
    )
    review_dir: str | None = Field(
        default=None,
        description="Relative subfolder path holding review.md and payload files",
    )
    review_md_path: str | None = Field(
        default=None,
        description="Relative path to review.md",
    )
    payload_json_path: str | None = Field(
        default=None,
        description="Relative path to review_payload.json",
    )
    payload_body_path: str | None = Field(
        default=None,
        description="Relative path to review_payload_body.md",
    )


class StackManifest(BaseModel):
    """Complete machine-readable manifest for a recursive PR stack review."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = Field(
        default="1.0",
        description="Manifest schema version",
    )
    root_pr_url: str = Field(description="GitHub URL of the root PR")
    root_repo: str = Field(description="Canonical owner/repo of the root PR")
    root_pr_number: int = Field(ge=1, description="PR number of the root PR")
    max_depth: int = Field(
        default=5,
        ge=1,
        le=10,
        description="Maximum submodule recursion depth traversed",
    )
    nodes: list[StackNode] = Field(
        description="Ordered list of all resolved stack nodes (BFS/depth order)"
    )
    required_orgs: list[str] = Field(
        default_factory=list,
        description="Distinct GitHub organizations across all postable nodes for PAT scope pre-flight",
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="Stack-wide warnings (e.g., cycle detected, depth limit reached, SHA drift)",
    )


class StagedReviewRecord(BaseModel):
    """Tracking record for a single staged PENDING GitHub PR review."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: str = Field(description="StackNode identifier from stack_manifest.json")
    repo: str = Field(description="Canonical GitHub repository in owner/repo format")
    pr_number: int = Field(ge=1, description="Pull request number")
    review_id: int = Field(
        ge=1, description="GitHub review ID of the staged PENDING review"
    )
    html_url: str = Field(
        description="Direct URL to the PR Files Changed tab for Web UI curation"
    )
    payload_body_path: str | None = Field(
        default=None,
        description="Path to review_payload_body.md used when submitting via --submit",
    )
    staged_at: str = Field(
        description="UTC ISO8601 timestamp when the review was staged"
    )


class StagedReviewsManifest(BaseModel):
    """Local sidecar tracking all PENDING reviews staged for a stack."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: str = Field(default="1.0", description="Sidecar schema version")
    records: list[StagedReviewRecord] = Field(
        default_factory=list,
        description="List of staged PENDING review records",
    )
