"""Unit tests for recursive PR stack Pydantic models."""

import pytest
from pydantic import ValidationError

from ufs_chem_pr_review_mcp.models.github import GitHubReviewEventSubmission
from ufs_chem_pr_review_mcp.models.stack import (
    ResolutionMethod,
    StackManifest,
    StackNode,
    StackNodeKind,
    StagedReviewRecord,
    StagedReviewsManifest,
)


def test_stack_node_and_manifest_roundtrip() -> None:
    node = StackNode(
        node_id="00_ufs-weather-model_pr3472",
        depth=0,
        repo="ufs-community/ufs-weather-model",
        pr_number=3472,
        pr_url="https://github.com/ufs-community/ufs-weather-model/pull/3472",
        pr_title="Restrict Fortran lines",
        pr_author="devuser",
        kind=StackNodeKind.OPEN_PR,
        resolution_method=ResolutionMethod.ROOT,
        base_sha="aaa111",
        head_sha="bbb222",
        sha_matches_pr_head=True,
        changed_files_count=180,
        postable=True,
        recommended_verdict="REQUEST_CHANGES",
        review_dir="00_ufs-weather-model_pr3472",
        review_md_path="00_ufs-weather-model_pr3472/review.md",
        payload_json_path="00_ufs-weather-model_pr3472/review_payload.json",
        payload_body_path="00_ufs-weather-model_pr3472/review_payload_body.md",
    )
    manifest = StackManifest(
        root_pr_url="https://github.com/ufs-community/ufs-weather-model/pull/3472",
        root_repo="ufs-community/ufs-weather-model",
        root_pr_number=3472,
        nodes=[node],
        required_orgs=["ufs-community"],
    )
    raw = manifest.model_dump_json()
    parsed = StackManifest.model_validate_json(raw)
    assert parsed == manifest
    assert parsed.nodes[0].recommended_verdict == "REQUEST_CHANGES"


def test_stack_models_forbid_extra_fields() -> None:
    with pytest.raises(ValidationError):
        StackNode(
            node_id="00_repo_pr1",
            depth=0,
            repo="org/repo",
            kind=StackNodeKind.OPEN_PR,
            resolution_method=ResolutionMethod.ROOT,
            postable=True,
            unexpected_field="nope",  # type: ignore[call-arg]
        )


def test_staged_reviews_manifest_and_submission_event() -> None:
    rec = StagedReviewRecord(
        node_id="00_repo_pr1",
        repo="org/repo",
        pr_number=1,
        review_id=999,
        html_url="https://github.com/org/repo/pull/1/files",
        payload_body_path="00_repo_pr1/review_payload_body.md",
        staged_at="2026-12-18T20:00:00Z",
    )
    staged = StagedReviewsManifest(records=[rec])
    assert StagedReviewsManifest.model_validate_json(staged.model_dump_json()) == staged

    sub = GitHubReviewEventSubmission(event="REQUEST_CHANGES", body="Summary body")
    assert sub.model_dump() == {"event": "REQUEST_CHANGES", "body": "Summary body"}
    with pytest.raises(ValidationError):
        GitHubReviewEventSubmission(event="INVALID", body="x")  # type: ignore[arg-type]
