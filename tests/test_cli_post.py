"""Unit tests for the ufs-chem-pr-review-post batch staging & submission CLI."""

import json
import subprocess
from pathlib import Path

import httpx
import pytest
import respx

from ufs_chem_pr_review_mcp.cli.post import (
    copy_to_clipboard,
    load_targets_from_manifest,
    main,
    parse_pr_event_overrides,
    run_submit,
    run_walk_ui,
)
from ufs_chem_pr_review_mcp.ingest.client import GitHubClient
from ufs_chem_pr_review_mcp.models.github import (
    GitHubInlineComment,
    GitHubReviewPayload,
)
from ufs_chem_pr_review_mcp.models.stack import (
    ResolutionMethod,
    StackManifest,
    StackNode,
    StackNodeKind,
)


def _write_sample_stack(tmp_path: Path) -> Path:
    sub0 = tmp_path / "00_wm_pr3472"
    sub1 = tmp_path / "01_ufsatm_pr1181"
    sub0.mkdir()
    sub1.mkdir()

    payload0 = GitHubReviewPayload(
        commit_id="a" * 40,
        comments=[GitHubInlineComment(path="a.F90", line=10, body="Fix A")],
    )
    (sub0 / "review_payload.json").write_text(
        payload0.to_gh_api_json(), encoding="utf-8"
    )
    (sub0 / "review_payload_body.md").write_text("WM summary body", encoding="utf-8")

    payload1 = GitHubReviewPayload(
        commit_id="b" * 40,
        comments=[GitHubInlineComment(path="b.F90", line=5, body="Fix B")],
    )
    (sub1 / "review_payload.json").write_text(
        payload1.to_gh_api_json(), encoding="utf-8"
    )
    (sub1 / "review_payload_body.md").write_text("ATM summary body", encoding="utf-8")

    manifest = StackManifest(
        root_pr_url="https://github.com/ufs-community/ufs-weather-model/pull/3472",
        root_repo="ufs-community/ufs-weather-model",
        root_pr_number=3472,
        nodes=[
            StackNode(
                node_id="00_wm_pr3472",
                depth=0,
                repo="ufs-community/ufs-weather-model",
                pr_number=3472,
                kind=StackNodeKind.OPEN_PR,
                resolution_method=ResolutionMethod.ROOT,
                postable=True,
                recommended_verdict="REQUEST_CHANGES",
                payload_json_path="00_wm_pr3472/review_payload.json",
                payload_body_path="00_wm_pr3472/review_payload_body.md",
            ),
            StackNode(
                node_id="01_ufsatm_pr1181",
                depth=1,
                repo="NOAA-EMC/ufsatm",
                pr_number=1181,
                kind=StackNodeKind.OPEN_PR,
                resolution_method=ResolutionMethod.PR_BODY_LINK,
                postable=True,
                recommended_verdict="APPROVE",
                payload_json_path="01_ufsatm_pr1181/review_payload.json",
                payload_body_path=None,
            ),
            StackNode(
                node_id="02_c3_pr9",
                depth=2,
                repo="ufs-community/c3",
                pr_number=9,
                kind=StackNodeKind.MERGED_PR,
                resolution_method=ResolutionMethod.COMMIT_PULLS_API,
                postable=False,
            ),
        ],
        required_orgs=["NOAA-EMC", "ufs-community"],
    )
    manifest_path = tmp_path / "stack_manifest.json"
    manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    return manifest_path


def test_parse_pr_event_overrides() -> None:
    parsed = parse_pr_event_overrides(
        [
            "ufs-community/c3#9=approve",
            "https://github.com/NOAA-EMC/ufsatm/pull/1181=COMMENT",
        ]
    )
    assert parsed == {
        "ufs-community/c3#9": "APPROVE",
        "noaa-emc/ufsatm#1181": "COMMENT",
    }
    with pytest.raises(ValueError, match="Invalid --pr-event"):
        parse_pr_event_overrides(["no-equals-here"])
    with pytest.raises(ValueError, match="Invalid event"):
        parse_pr_event_overrides(["org/repo#1=BOGUS"])


def test_copy_to_clipboard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "shutil.which", lambda cmd: "/usr/bin/pbcopy" if cmd == "pbcopy" else None
    )
    monkeypatch.setattr(
        "subprocess.run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0),
    )
    assert copy_to_clipboard("hello") is True

    monkeypatch.setattr("shutil.which", lambda cmd: None)
    assert copy_to_clipboard("hello") is False


def test_cli_validation_and_empty_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SystemExit) as exc1:
        main(["--manifest", str(tmp_path / "missing.json")])
    assert exc1.value.code == 1

    with pytest.raises(SystemExit) as exc2:
        main([])
    assert exc2.value.code == 1

    empty_manifest = tmp_path / "empty.json"
    empty_manifest.write_text(
        StackManifest(
            root_pr_url="https://github.com/o/r/pull/1",
            root_repo="o/r",
            root_pr_number=1,
            nodes=[],
        ).model_dump_json(),
        encoding="utf-8",
    )
    assert main(["--manifest", str(empty_manifest)]) == 0

    manifest_path = _write_sample_stack(tmp_path)
    with pytest.raises(SystemExit) as exc3:
        main(["--manifest", str(manifest_path), "--pr-event", "bad"])
    assert exc3.value.code == 1

    monkeypatch.setattr(
        "ufs_chem_pr_review_mcp.cli.post.resolve_github_token", lambda _: None
    )
    with pytest.raises(SystemExit) as exc4:
        main(["--manifest", str(manifest_path)])
    assert exc4.value.code == 1


@respx.mock
def test_cli_dry_run_ready_and_warnings(tmp_path: Path) -> None:
    base = "https://api.github.com"
    manifest_path = _write_sample_stack(tmp_path)

    respx.get(f"{base}/user").mock(
        return_value=httpx.Response(200, json={"login": "reviewer1"})
    )
    respx.get(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472").mock(
        return_value=httpx.Response(
            200,
            json={
                "state": "open",
                "head": {"sha": "a" * 40},
                "user": {"login": "other-dev"},
            },
        )
    )
    respx.get(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews").mock(
        return_value=httpx.Response(
            200, json=[{"id": 1, "state": "COMMENTED", "user": {"login": "x"}}]
        )
    )
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181").mock(
        return_value=httpx.Response(
            200,
            json={
                "state": "open",
                "head": {"sha": "b" * 40},
                "user": {"login": "reviewer1"},
            },
        )
    )
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181/reviews").mock(
        return_value=httpx.Response(
            200, json=[{"id": 88, "state": "PENDING", "user": {"login": "reviewer1"}}]
        )
    )

    rc = main(["--manifest", str(manifest_path), "--dry-run", "--token", "tok"])
    assert rc == 0

    # Now test closed PR + SHA drift + missing payload + API error
    (tmp_path / "00_wm_pr3472/review_payload.json").unlink()
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181").mock(
        return_value=httpx.Response(
            200,
            json={
                "state": "closed",
                "head": {"sha": "c" * 40},
                "user": {"login": "other"},
            },
        )
    )
    rc2 = main(["--manifest", str(manifest_path), "--dry-run", "--token", "tok"])
    assert rc2 == 1

    # API error on single PR mode
    single_payload = tmp_path / "single.json"
    single_payload.write_text(
        GitHubReviewPayload(commit_id="a" * 40, comments=[]).to_gh_api_json(),
        encoding="utf-8",
    )
    respx.get(f"{base}/repos/org/repo/pulls/5").mock(return_value=httpx.Response(403))
    rc3 = main(
        [
            "--pr-url",
            "org/repo#5",
            "--payload",
            str(single_payload),
            "--dry-run",
            "--token",
            "tok",
        ]
    )
    assert rc3 == 1


@respx.mock
def test_cli_stage_skip_replace_fail_and_missing(tmp_path: Path) -> None:
    base = "https://api.github.com"
    manifest_path = _write_sample_stack(tmp_path)

    respx.get(f"{base}/user").mock(
        return_value=httpx.Response(200, json={"login": "reviewer1"})
    )
    respx.get(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.post(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews").mock(
        return_value=httpx.Response(200, json={"id": 101, "state": "PENDING"})
    )
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181/reviews").mock(
        return_value=httpx.Response(
            200, json=[{"id": 202, "state": "PENDING", "user": {"login": "reviewer1"}}]
        )
    )

    # Default --on-existing-pending=skip
    rc = main(["--manifest", str(manifest_path), "--stage", "--token", "tok"])
    assert rc == 0
    staged_file = tmp_path / "staged_reviews.json"
    assert staged_file.is_file()
    data = json.loads(staged_file.read_text(encoding="utf-8"))
    assert len(data["records"]) == 2

    # --on-existing-pending=fail
    rc_fail = main(
        [
            "--manifest",
            str(manifest_path),
            "--stage",
            "--on-existing-pending",
            "fail",
            "--token",
            "tok",
        ]
    )
    assert rc_fail == 1

    # --on-existing-pending=replace
    respx.delete(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181/reviews/202").mock(
        return_value=httpx.Response(200, json={"id": 202})
    )
    respx.post(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181/reviews").mock(
        return_value=httpx.Response(200, json={"id": 203, "state": "PENDING"})
    )
    rc_rep = main(
        [
            "--manifest",
            str(manifest_path),
            "--stage",
            "--on-existing-pending",
            "replace",
            "--token",
            "tok",
        ]
    )
    assert rc_rep == 0

    # Missing payload file during --stage
    (tmp_path / "00_wm_pr3472/review_payload.json").unlink()
    rc_miss = main(["--manifest", str(manifest_path), "--stage", "--token", "tok"])
    assert rc_miss == 1


@respx.mock
def test_cli_stage_and_submit_handle_partial_api_errors(tmp_path: Path) -> None:
    base = "https://api.github.com"
    manifest_path = _write_sample_stack(tmp_path)

    respx.get(f"{base}/user").mock(
        return_value=httpx.Response(200, json={"login": "reviewer1"})
    )
    # Stage: PR 1 succeeds, PR 2 fails with 403 -> staged_reviews.json still persists PR 1
    respx.get(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.post(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews").mock(
        return_value=httpx.Response(200, json={"id": 101, "state": "PENDING"})
    )
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181/reviews").mock(
        return_value=httpx.Response(403, text="forbidden")
    )

    rc_stage = main(["--manifest", str(manifest_path), "--stage", "--token", "tok"])
    assert rc_stage == 1
    staged_data = json.loads(
        (tmp_path / "staged_reviews.json").read_text(encoding="utf-8")
    )
    assert len(staged_data["records"]) == 1
    assert staged_data["records"][0]["pr_number"] == 3472

    # Submit: PR 1 fetch succeeds but submit POST fails (422), PR 2 fetch fails (403)
    respx.get(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews").mock(
        return_value=httpx.Response(
            200, json=[{"id": 101, "state": "PENDING", "user": {"login": "reviewer1"}}]
        )
    )
    respx.get(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472").mock(
        return_value=httpx.Response(200, json={"user": {"login": "other-dev"}})
    )
    respx.get(
        f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews/101/comments"
    ).mock(return_value=httpx.Response(200, json=[]))
    respx.post(
        f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews/101/events"
    ).mock(return_value=httpx.Response(422, text="invalid event"))

    rc_sub = main(
        ["--manifest", str(manifest_path), "--submit", "--yes", "--token", "tok"]
    )
    assert rc_sub == 1


@respx.mock
def test_cli_submit_yes_auto_self_pr_and_interactive(tmp_path: Path) -> None:
    base = "https://api.github.com"
    manifest_path = _write_sample_stack(tmp_path)

    respx.get(f"{base}/user").mock(
        return_value=httpx.Response(200, json={"login": "reviewer1"})
    )
    respx.get(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews").mock(
        return_value=httpx.Response(
            200, json=[{"id": 101, "state": "PENDING", "user": {"login": "reviewer1"}}]
        )
    )
    respx.get(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472").mock(
        return_value=httpx.Response(200, json={"user": {"login": "other-dev"}})
    )
    respx.get(
        f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews/101/comments"
    ).mock(return_value=httpx.Response(200, json=[{"id": 1}]))
    respx.post(
        f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews/101/events"
    ).mock(
        return_value=httpx.Response(200, json={"id": 101, "state": "CHANGES_REQUESTED"})
    )

    # Second PR is self-authored
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181/reviews").mock(
        return_value=httpx.Response(
            200, json=[{"id": 202, "state": "PENDING", "user": {"login": "reviewer1"}}]
        )
    )
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181").mock(
        return_value=httpx.Response(200, json={"user": {"login": "reviewer1"}})
    )
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181/reviews/202/comments").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.post(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181/reviews/202/events").mock(
        return_value=httpx.Response(200, json={"id": 202, "state": "COMMENTED"})
    )

    # --yes with --event auto refuses APPROVE on self-authored PR (returns 1)
    rc_self_err = main(
        [
            "--manifest",
            str(manifest_path),
            "--submit",
            "--event",
            "auto",
            "--yes",
            "--token",
            "tok",
        ]
    )
    assert rc_self_err == 1

    # --yes with --pr-event override to COMMENT on self-authored PR succeeds
    rc_ok = main(
        [
            "--manifest",
            str(manifest_path),
            "--submit",
            "--event",
            "REQUEST_CHANGES",
            "--pr-event",
            "NOAA-EMC/ufsatm#1181=COMMENT",
            "--yes",
            "--token",
            "tok",
        ]
    )
    assert rc_ok == 0

    # Interactive mode: skip first, accept default (Enter) on second, and quit / missing pending
    targets, _ = load_targets_from_manifest(manifest_path)
    client = GitHubClient(token="tok")
    try:
        responses = iter(["s", ""])
        assert (
            run_submit(
                client=client,
                targets=targets,
                auth_login="reviewer1",
                global_event="REQUEST_CHANGES",
                overrides={},
                assume_yes=False,
                input_fn=lambda _: next(responses),
            )
            == 0
        )

        # Quit immediately
        assert (
            run_submit(
                client=client,
                targets=targets,
                auth_login="reviewer1",
                global_event="REQUEST_CHANGES",
                overrides={},
                assume_yes=False,
                input_fn=lambda _: "q",
            )
            == 0
        )

        # No pending review found
        respx.get(
            f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/reviews"
        ).mock(return_value=httpx.Response(200, json=[]))
        respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181/reviews").mock(
            return_value=httpx.Response(200, json=[])
        )
        assert (
            run_submit(
                client=client,
                targets=targets,
                auth_login="reviewer1",
                global_event="REQUEST_CHANGES",
                overrides={},
                assume_yes=True,
            )
            == 0
        )
    finally:
        client.close()


def test_cli_walk_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest_path = _write_sample_stack(tmp_path)
    targets, _ = load_targets_from_manifest(manifest_path)

    opened: list[str] = []

    def _fake_open(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr("webbrowser.open", _fake_open)

    # First target has body, second target's body deleted -> covers missing body & clipboard False
    (tmp_path / "01_ufsatm_pr1181/review_payload_body.md").unlink()
    rc = run_walk_ui(
        targets,
        open_browser=True,
        copy_fn=lambda _: True,
        input_fn=lambda _: "",
    )
    assert rc == 0
    assert len(opened) == 2

    # Also test CLI --walk-ui dispatch with clipboard returning False
    monkeypatch.setattr(
        "ufs_chem_pr_review_mcp.cli.post.copy_to_clipboard", lambda _: False
    )
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert main(["--manifest", str(manifest_path), "--walk-ui"]) == 0
