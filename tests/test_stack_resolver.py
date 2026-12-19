"""Unit tests for recursive submodule PR stack resolver and resolve_pr_stack MCP tool."""

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from ufs_chem_pr_review_mcp.ingest.client import GitHubClient
from ufs_chem_pr_review_mcp.ingest.stack_resolver import (
    _classify_pr_kind,
    _make_node_id,
    _pick_best_pr,
    extract_pr_links_from_body,
    extract_updated_submodules,
    parse_gitmodules,
    resolve_github_repo_from_url,
    resolve_pr_stack,
)
from ufs_chem_pr_review_mcp.models.stack import (
    ResolutionMethod,
    StackManifest,
    StackNodeKind,
)
from ufs_chem_pr_review_mcp.server import create_mcp_server


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def test_parse_gitmodules_and_url_resolution() -> None:
    gm = """
# comment
; semicolon comment
[submodule "UFSATM"]
\tpath = UFSATM
\turl = https://github.com/devuser/ufsatm.git
\tbranch = feat-132
\tignored line without equals
[submodule "rel"]
\tpath = extern/rel
\turl = ../sibling.git
[submodule "rel2"]
\tpath = extern/rel2
\turl = ../../other-org/tool.git
[submodule "ssh"]
\tpath = extern/ssh
\turl = git@github.com:NCAR/ccpp-framework.git
[submodule "gitlab"]
\tpath = extern/gl
\turl = https://gitlab.com/org/proj.git
"""
    parsed = parse_gitmodules(gm)
    assert parsed["UFSATM"] == ("https://github.com/devuser/ufsatm.git", "feat-132")
    assert parsed["extern/rel"] == ("../sibling.git", None)

    assert (
        resolve_github_repo_from_url("https://github.com/devuser/ufsatm.git", "org/p")
        == "devuser/ufsatm"
    )
    assert (
        resolve_github_repo_from_url("git@github.com:NCAR/ccpp-framework.git", "org/p")
        == "NCAR/ccpp-framework"
    )
    assert (
        resolve_github_repo_from_url(
            "../sibling.git", "ufs-community/ufs-weather-model"
        )
        == "ufs-community/sibling"
    )
    assert (
        resolve_github_repo_from_url(
            "../../other-org/tool.git", "ufs-community/ufs-weather-model"
        )
        == "other-org/tool"
    )
    assert resolve_github_repo_from_url("../", "org/p") is None
    assert (
        resolve_github_repo_from_url("https://gitlab.com/org/proj.git", "org/p") is None
    )


def test_extract_updated_submodules_and_helpers() -> None:
    old_sha = "1" * 40
    new_sha = "2" * 40
    files: list[dict[str, Any]] = [
        {"filename": "normal.F90", "patch": "@@ -1 +1 @@\n-a\n+b"},
        {"filename": "deleted_sub", "patch": f"-Subproject commit {old_sha}\n"},
        {
            "filename": "same_sub",
            "patch": f"-Subproject commit {old_sha}\n+Subproject commit {old_sha}\n",
        },
        {
            "filename": "UFSATM",
            "patch": f"-Subproject commit {old_sha}\n+Subproject commit {new_sha}\n",
        },
        {
            "filename": "",
            "patch": f"+Subproject commit {new_sha}\n",
        },
    ]
    assert extract_updated_submodules(files) == [("UFSATM", old_sha, new_sha)]

    body = (
        "* https://github.com/NOAA-EMC/ufsatm/pull/1181\n"
        "* https://github.com/NOAA-EMC/ufsatm/pull/1181\n"
        "* https://github.com/NCAR/ccpp-framework/pull/800\n"
    )
    assert extract_pr_links_from_body(body) == {
        "noaa-emc/ufsatm": [1181],
        "ncar/ccpp-framework": [800],
    }

    assert _classify_pr_kind({"state": "open"}) == StackNodeKind.OPEN_PR
    assert (
        _classify_pr_kind({"state": "closed", "merged_at": "2026-01-01T00:00:00Z"})
        == StackNodeKind.MERGED_PR
    )
    assert (
        _classify_pr_kind({"state": "closed", "merged_at": None})
        == StackNodeKind.CLOSED_PR
    )

    assert _pick_best_pr([]) is None
    assert _pick_best_pr([{"number": 1, "state": "open"}]) == {
        "number": 1,
        "state": "open",
    }
    assert _pick_best_pr(
        [{"number": 2, "state": "closed", "merged_at": "2026-01-01"}]
    ) == {"number": 2, "state": "closed", "merged_at": "2026-01-01"}
    assert _pick_best_pr([{"number": 3, "state": "closed"}]) == {
        "number": 3,
        "state": "closed",
    }

    used: set[str] = set()
    assert _make_node_id(0, "org/repo", 1, None, used) == "00_repo_pr1"
    assert _make_node_id(0, "org/repo", 1, None, used) == "00_repo_pr1_2"


@respx.mock
def test_resolve_pr_stack_multilevel_with_forks_and_fallbacks(tmp_path: Path) -> None:
    base = "https://api.github.com"
    sha_wm_base = "a" * 40
    sha_wm_head = "b" * 40
    sha_atm_old = "c" * 40
    sha_atm_new = "d" * 40
    sha_fw_old = "e" * 40
    sha_fw_new = "f" * 40
    sha_phys_old = "1" * 40
    sha_phys_new = "2" * 40
    sha_c3_old = "3" * 40
    sha_c3_new = "4" * 40

    # L0: ufs-community/ufs-weather-model#3472
    respx.get(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 3472,
                "state": "open",
                "title": "Restrict Fortran lines",
                "html_url": "https://github.com/ufs-community/ufs-weather-model/pull/3472",
                "user": {"login": "wm-dev"},
                "base": {"sha": sha_wm_base},
                "head": {"sha": sha_wm_head},
                "body": "Subcomponent: https://github.com/NOAA-EMC/ufsatm/pull/1181",
            },
        )
    )
    respx.get(f"{base}/repos/ufs-community/ufs-weather-model/pulls/3472/files").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "filename": "UFSATM",
                    "patch": f"-Subproject commit {sha_atm_old}\n+Subproject commit {sha_atm_new}",
                },
                {
                    "filename": "ext_non_gh",
                    "patch": f"-Subproject commit {sha_c3_old}\n+Subproject commit {sha_c3_new}",
                },
            ],
        )
    )
    respx.get(
        f"{base}/repos/ufs-community/ufs-weather-model/contents/.gitmodules"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "encoding": "base64",
                "content": _b64(
                    '[submodule "UFSATM"]\n'
                    "\tpath = UFSATM\n"
                    "\turl = https://github.com/devfork/ufsatm.git\n"
                    "\tbranch = feat-132\n"
                    '[submodule "ext_non_gh"]\n'
                    "\tpath = ext_non_gh\n"
                    "\turl = https://gitlab.com/someone/ext.git\n"
                ),
            },
        )
    )

    # Fork lookup for devfork/ufsatm -> NOAA-EMC/ufsatm
    respx.get(f"{base}/repos/devfork/ufsatm").mock(
        return_value=httpx.Response(
            200, json={"fork": True, "parent": {"full_name": "NOAA-EMC/ufsatm"}}
        )
    )

    # L1: NOAA-EMC/ufsatm#1181 (resolved via PR body link, exact SHA match)
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 1181,
                "state": "open",
                "title": "UFSATM bump",
                "html_url": "https://github.com/NOAA-EMC/ufsatm/pull/1181",
                "user": {"login": "atm-dev"},
                "base": {"sha": sha_atm_old},
                "head": {"sha": sha_atm_new},
                "body": "Notes: https://github.com/other/extra/pull/77",
            },
        )
    )
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/pulls/1181/files").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "filename": "ccpp/framework",
                    "patch": f"-Subproject commit {sha_fw_old}\n+Subproject commit {sha_fw_new}",
                },
                {
                    "filename": "ccpp/physics",
                    "patch": f"-Subproject commit {sha_phys_old}\n+Subproject commit {sha_phys_new}",
                },
            ],
        )
    )
    respx.get(f"{base}/repos/NOAA-EMC/ufsatm/contents/.gitmodules").mock(
        return_value=httpx.Response(
            200,
            json={
                "encoding": "base64",
                "content": _b64(
                    '[submodule "ccpp/framework"]\n'
                    "\tpath = ccpp/framework\n"
                    "\turl = https://github.com/NCAR/ccpp-framework.git\n"
                    '[submodule "ccpp/physics"]\n'
                    "\tpath = ccpp/physics\n"
                    "\turl = https://github.com/devfork/ccpp-physics.git\n"
                    "\tbranch = wrap-132\n"
                ),
            },
        )
    )

    # L2a: NCAR/ccpp-framework (resolved via /commits/{sha}/pulls -> merged PR #800)
    respx.get(f"{base}/repos/NCAR/ccpp-framework").mock(
        return_value=httpx.Response(200, json={"fork": False})
    )
    respx.get(f"{base}/repos/NCAR/ccpp-framework/commits/{sha_fw_new}/pulls").mock(
        return_value=httpx.Response(
            200, json=[{"number": 800, "state": "closed", "merged_at": "2026-12-10"}]
        )
    )
    respx.get(f"{base}/repos/NCAR/ccpp-framework/pulls/800").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 800,
                "state": "closed",
                "merged_at": "2026-12-10T00:00:00Z",
                "title": "Capgen 132",
                "html_url": "https://github.com/NCAR/ccpp-framework/pull/800",
                "user": {"login": "ncar-dev"},
                "base": {"sha": sha_fw_old},
                "head": {"sha": sha_fw_new},
                "body": "",
            },
        )
    )
    respx.get(f"{base}/repos/NCAR/ccpp-framework/pulls/800/files").mock(
        return_value=httpx.Response(200, json=[{"filename": "capgen.py"}])
    )

    # L2b: ufs-community/ccpp-physics (commits/pulls empty -> fork-branch backup ?head=devfork:wrap-132)
    respx.get(f"{base}/repos/devfork/ccpp-physics").mock(
        return_value=httpx.Response(
            200,
            json={"fork": True, "parent": {"full_name": "ufs-community/ccpp-physics"}},
        )
    )
    respx.get(f"{base}/repos/devfork/ccpp-physics/commits/{sha_phys_new}/pulls").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get(
        f"{base}/repos/ufs-community/ccpp-physics/commits/{sha_phys_new}/pulls"
    ).mock(return_value=httpx.Response(200, json=[]))
    respx.get(f"{base}/repos/ufs-community/ccpp-physics/pulls").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "number": 429,
                    "state": "open",
                    "title": "Wrap physics lines",
                    "html_url": "https://github.com/ufs-community/ccpp-physics/pull/429",
                    "user": {"login": "phys-dev"},
                    "base": {"sha": sha_phys_old},
                    "head": {"sha": sha_phys_new},
                    "body": "",
                }
            ],
        )
    )
    respx.get(f"{base}/repos/ufs-community/ccpp-physics/pulls/429/files").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "filename": "C3",
                    "patch": f"-Subproject commit {sha_c3_old}\n+Subproject commit {sha_c3_new}",
                }
            ],
        )
    )
    respx.get(f"{base}/repos/ufs-community/ccpp-physics/contents/.gitmodules").mock(
        return_value=httpx.Response(
            200,
            json={
                "encoding": "base64",
                "content": _b64(
                    '[submodule "C3"]\n'
                    "\tpath = C3\n"
                    "\turl = https://github.com/ufs-community/c3.git\n"
                ),
            },
        )
    )

    # L3: ufs-community/c3 (no PR -> COMMIT_RANGE_ONLY fallback via compare)
    respx.get(f"{base}/repos/ufs-community/c3").mock(
        return_value=httpx.Response(200, json={"fork": False})
    )
    respx.get(f"{base}/repos/ufs-community/c3/commits/{sha_c3_new}/pulls").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get(
        f"{base}/repos/ufs-community/c3/compare/{sha_c3_old}...{sha_c3_new}"
    ).mock(
        return_value=httpx.Response(
            200, json={"files": [{"filename": "CCPP/cu_c3_driver_post.F90"}]}
        )
    )

    client = GitHubClient(token="tok")
    try:
        manifest = resolve_pr_stack(
            client,
            "https://github.com/ufs-community/ufs-weather-model/pull/3472",
            max_depth=5,
            output_dir=tmp_path,
        )
    finally:
        client.close()

    assert (tmp_path / "stack_manifest.json").is_file()
    by_repo = {n.repo: n for n in manifest.nodes}
    assert by_repo["ufs-community/ufs-weather-model"].depth == 0
    assert by_repo["NOAA-EMC/ufsatm"].resolution_method == ResolutionMethod.PR_BODY_LINK
    assert by_repo["NOAA-EMC/ufsatm"].fork_repo == "devfork/ufsatm"
    assert by_repo["NCAR/ccpp-framework"].kind == StackNodeKind.MERGED_PR
    assert by_repo["NCAR/ccpp-framework"].postable is False
    assert (
        by_repo["ufs-community/ccpp-physics"].resolution_method
        == ResolutionMethod.FORK_HEAD_API
    )
    assert by_repo["ufs-community/c3"].kind == StackNodeKind.COMMIT_RANGE_ONLY
    assert (
        by_repo["https://gitlab.com/someone/ext.git"].kind == StackNodeKind.UNREACHABLE
    )
    assert manifest.required_orgs == ["NOAA-EMC", "ufs-community"]


@respx.mock
def test_resolve_pr_stack_edge_cases_drift_cycles_depth_and_errors() -> None:
    base = "https://api.github.com"
    s0 = "0" * 40
    s1 = "1" * 40
    s2 = "2" * 40
    s3 = "3" * 40
    s4 = "4" * 40

    # Root PR links fork repo PR #5 whose head != s2 (SHA drift) + duplicate submodule + unreachable compare
    respx.get(f"{base}/repos/org/root/pulls/1").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 1,
                "state": "open",
                "base": {"sha": s0},
                "head": {"sha": s1},
                "body": "https://github.com/forkuser/sub1/pull/99\nhttps://github.com/community-org/sub1/pull/5",
            },
        )
    )
    respx.get(f"{base}/repos/org/root/pulls/1/files").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "filename": "sub1",
                    "patch": f"-Subproject commit {s0}\n+Subproject commit {s2}",
                },
                {
                    "filename": "sub1_dup",
                    "patch": f"-Subproject commit {s0}\n+Subproject commit {s2}",
                },
                {
                    "filename": "sub2",
                    "patch": f"-Subproject commit {s0}\n+Subproject commit {s3}",
                },
            ],
        )
    )
    respx.get(f"{base}/repos/org/root/contents/.gitmodules").mock(
        return_value=httpx.Response(
            200,
            json={
                "encoding": "base64",
                "content": _b64(
                    '[submodule "sub1"]\n\tpath = sub1\n\turl = https://github.com/forkuser/sub1.git\n\tbranch = dev\n'
                    '[submodule "sub1_dup"]\n\tpath = sub1_dup\n\turl = https://github.com/forkuser/sub1.git\n'
                    '[submodule "sub2"]\n\tpath = sub2\n\turl = https://github.com/org/sub2.git\n'
                ),
            },
        )
    )
    respx.get(f"{base}/repos/forkuser/sub1").mock(
        return_value=httpx.Response(
            200, json={"fork": True, "parent": {"full_name": "org/sub1"}}
        )
    )
    # Candidate PR #99 fails (404), community-org/sub1#5 succeeds with different head SHA (drift)
    respx.get(f"{base}/repos/forkuser/sub1/pulls/99").mock(
        return_value=httpx.Response(404)
    )
    respx.get(f"{base}/repos/community-org/sub1/pulls/5").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 5,
                "state": "open",
                "base": {"sha": s0, "repo": {"full_name": "Community-Org/sub1"}},
                "head": {"sha": s4},
                "body": "https://github.com/org/sub3/pull/7",
            },
        )
    )
    # Fetching files for Community-Org/sub1#5 fails -> warning appended
    respx.get(f"{base}/repos/Community-Org/sub1/pulls/5/files").mock(
        return_value=httpx.Response(500, text="boom")
    )
    # sub2 repo info fails, commits/pulls fails, compare fails -> UNREACHABLE
    respx.get(f"{base}/repos/org/sub2").mock(return_value=httpx.Response(404))
    respx.get(f"{base}/repos/org/sub2/commits/{s3}/pulls").mock(
        return_value=httpx.Response(404)
    )
    respx.get(f"{base}/repos/org/sub2/compare/{s0}...{s3}").mock(
        return_value=httpx.Response(404)
    )

    client = GitHubClient(token="tok")
    try:
        manifest = resolve_pr_stack(client, "org/root#1", max_depth=1)
    finally:
        client.close()

    sub1_node = next(n for n in manifest.nodes if n.repo == "Community-Org/sub1")
    assert "Community-Org" in manifest.required_orgs
    assert sub1_node.sha_matches_pr_head is False
    assert sub1_node.warning is not None
    assert "Parent gitlink points to" in sub1_node.warning
    assert any("Cycle or duplicate" in w for w in manifest.warnings)
    sub2_node = next(n for n in manifest.nodes if n.repo == "org/sub2")
    assert sub2_node.kind == StackNodeKind.UNREACHABLE


@respx.mock
def test_resolve_pr_stack_max_depth_and_gitmodules_error_and_fork_head_error() -> None:
    base = "https://api.github.com"
    s0 = "0" * 40
    s1 = "1" * 40
    s2 = "2" * 40

    respx.get(f"{base}/repos/org/root/pulls/1").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 1,
                "state": "open",
                "base": {"sha": s0},
                "head": {"sha": s1},
                "body": "",
            },
        )
    )
    respx.get(f"{base}/repos/org/root/pulls/1/files").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "filename": "sub",
                    "patch": f"-Subproject commit {s0}\n+Subproject commit {s2}",
                }
            ],
        )
    )
    respx.get(f"{base}/repos/org/root/contents/.gitmodules").mock(
        return_value=httpx.Response(
            200,
            json={
                "encoding": "base64",
                "content": _b64(
                    '[submodule "sub"]\n\tpath = sub\n\turl = https://github.com/fork/sub.git\n\tbranch = b1\n'
                ),
            },
        )
    )
    respx.get(f"{base}/repos/fork/sub").mock(
        return_value=httpx.Response(
            200, json={"fork": True, "parent": {"full_name": "org/sub"}}
        )
    )
    respx.get(f"{base}/repos/fork/sub/commits/{s2}/pulls").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get(f"{base}/repos/org/sub/commits/{s2}/pulls").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get(f"{base}/repos/org/sub/pulls").mock(return_value=httpx.Response(500))
    respx.get(f"{base}/repos/org/sub/compare/{s0}...{s2}").mock(
        return_value=httpx.Response(
            200,
            json={
                "files": [
                    {
                        "filename": "deep",
                        "patch": f"-Subproject commit {s0}\n+Subproject commit {s1}",
                    }
                ]
            },
        )
    )

    client = GitHubClient(token="tok")
    try:
        manifest = resolve_pr_stack(client, "org/root#1", max_depth=1)
    finally:
        client.close()
    assert any("Reached max_depth=1" in w for w in manifest.warnings)

    # Also verify .gitmodules fetch error path
    respx.get(f"{base}/repos/org/root/contents/.gitmodules").mock(
        return_value=httpx.Response(404)
    )
    client2 = GitHubClient(token="tok")
    try:
        manifest2 = resolve_pr_stack(client2, "org/root#1", max_depth=2)
    finally:
        client2.close()
    assert any("Could not fetch .gitmodules" in w for w in manifest2.warnings)


@respx.mock
def test_resolve_pr_stack_clears_stale_warning_when_later_candidate_matches() -> None:
    base = "https://api.github.com"
    s0 = "0" * 40
    s1 = "1" * 40
    s2 = "2" * 40
    s_other = "9" * 40

    respx.get(f"{base}/repos/org/root/pulls/1").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 1,
                "state": "open",
                "base": {"sha": s0},
                "head": {"sha": s1},
                "body": "https://github.com/org/sub/pull/10\nhttps://github.com/org/sub/pull/11",
            },
        )
    )
    respx.get(f"{base}/repos/org/root/pulls/1/files").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "filename": "sub",
                    "patch": f"-Subproject commit {s0}\n+Subproject commit {s2}",
                }
            ],
        )
    )
    respx.get(f"{base}/repos/org/root/contents/.gitmodules").mock(
        return_value=httpx.Response(
            200,
            json={
                "encoding": "base64",
                "content": _b64(
                    '[submodule "sub"]\n\tpath = sub\n\turl = https://github.com/org/sub.git\n'
                ),
            },
        )
    )
    respx.get(f"{base}/repos/org/sub").mock(
        return_value=httpx.Response(200, json={"fork": False})
    )
    respx.get(f"{base}/repos/org/sub/pulls/10").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 10,
                "state": "open",
                "base": {"sha": s0},
                "head": {"sha": s_other},
            },
        )
    )
    respx.get(f"{base}/repos/org/sub/pulls/11").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 11,
                "state": "open",
                "base": {"sha": s0},
                "head": {"sha": s2},
            },
        )
    )
    respx.get(f"{base}/repos/org/sub/pulls/11/files").mock(
        return_value=httpx.Response(200, json=[])
    )

    client = GitHubClient(token="tok")
    try:
        manifest = resolve_pr_stack(client, "org/root#1", max_depth=2)
    finally:
        client.close()

    sub_node = next(n for n in manifest.nodes if n.repo == "org/sub")
    assert sub_node.pr_number == 11
    assert sub_node.sha_matches_pr_head is True
    assert sub_node.warning is None
    assert manifest.warnings == []


@pytest.mark.asyncio
async def test_mcp_resolve_pr_stack_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mcp = create_mcp_server(db_path=None)

    # Invalid max_depth
    res_bad = await mcp.call_tool(
        "resolve_pr_stack", {"pr_url": "org/repo#1", "max_depth": 0}
    )
    assert "Invalid max_depth" in res_bad[0][0].text  # type: ignore[index]

    # Missing token
    monkeypatch.setattr(
        "ufs_chem_pr_review_mcp.server.resolve_github_token", lambda _: None
    )
    res_no_tok = await mcp.call_tool("resolve_pr_stack", {"pr_url": "org/repo#1"})
    assert "GitHub authentication required" in res_no_tok[0][0].text  # type: ignore[index]

    # Invalid PR URL -> error JSON
    monkeypatch.setattr(
        "ufs_chem_pr_review_mcp.server.resolve_github_token", lambda _: "tok"
    )
    res_err = await mcp.call_tool("resolve_pr_stack", {"pr_url": "not-a-url"})
    assert "Failed to resolve PR stack" in res_err[0][0].text  # type: ignore[index]

    # Valid call mocked
    fake_manifest = StackManifest(
        root_pr_url="https://github.com/org/repo/pull/1",
        root_repo="org/repo",
        root_pr_number=1,
        nodes=[],
        required_orgs=[],
    )
    monkeypatch.setattr(
        "ufs_chem_pr_review_mcp.server._resolve_pr_stack_impl",
        lambda **kwargs: fake_manifest,
    )
    res_ok = await mcp.call_tool(
        "resolve_pr_stack",
        {"pr_url": "org/repo#1", "output_dir": str(tmp_path)},
    )
    data = json.loads(res_ok[0][0].text)  # type: ignore[index]
    assert data["root_repo"] == "org/repo"

    # Existing stack_manifest.json refuses overwrite by default
    (tmp_path / "stack_manifest.json").write_text("{}", encoding="utf-8")
    res_blocked = await mcp.call_tool(
        "resolve_pr_stack",
        {"pr_url": "org/repo#1", "output_dir": str(tmp_path)},
    )
    blocked_data = json.loads(res_blocked[0][0].text)  # type: ignore[index]
    assert "Refusing to overwrite" in blocked_data["error"]


@respx.mock
def test_resolve_pr_stack_refuses_manifest_overwrite_by_default(
    tmp_path: Path,
) -> None:
    base = "https://api.github.com"
    sha_old = "a" * 40
    sha_new = "b" * 40
    respx.get(f"{base}/repos/org/repo/pulls/1").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 1,
                "state": "open",
                "merged_at": None,
                "title": "Root",
                "html_url": "https://github.com/org/repo/pull/1",
                "user": {"login": "dev"},
                "base": {"sha": sha_old},
                "head": {"sha": sha_new},
                "body": "",
            },
        )
    )
    respx.get(f"{base}/repos/org/repo/pulls/1/files").mock(
        return_value=httpx.Response(200, json=[])
    )
    (tmp_path / "stack_manifest.json").write_text("{}", encoding="utf-8")
    client = GitHubClient(token="tok")
    try:
        with pytest.raises(FileExistsError, match="Refusing to overwrite"):
            resolve_pr_stack(
                client=client,
                pr_url="https://github.com/org/repo/pull/1",
                output_dir=tmp_path,
            )
        manifest = resolve_pr_stack(
            client=client,
            pr_url="https://github.com/org/repo/pull/1",
            output_dir=tmp_path,
            overwrite=True,
        )
        assert manifest.root_repo == "org/repo"
    finally:
        client.close()
