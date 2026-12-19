"""Recursive git submodule and subcomponent PR stack resolver."""

import re
from collections import deque
from pathlib import Path
from typing import Any

from ufs_chem_pr_review_mcp.ingest.client import GitHubApiError, GitHubClient
from ufs_chem_pr_review_mcp.logs import get_logger
from ufs_chem_pr_review_mcp.models.github import parse_github_pr_url
from ufs_chem_pr_review_mcp.models.stack import (
    ResolutionMethod,
    StackManifest,
    StackNode,
    StackNodeKind,
)

logger = get_logger("ingest.stack_resolver")

_OLD_SUBPROJECT_RE = re.compile(r"^-Subproject commit ([0-9a-f]{40})", re.MULTILINE)
_NEW_SUBPROJECT_RE = re.compile(r"^\+Subproject commit ([0-9a-f]{40})", re.MULTILINE)
_PR_LINK_RE = re.compile(
    r"https?://github\.com/([a-zA-Z0-9_.-]+)/([a-zA-Z0-9_.-]+)/pull/(\d+)"
)
_GITHUB_URL_RE = re.compile(
    r"^(?:https?://github\.com/|git@github\.com:)([a-zA-Z0-9_.-]+)/([a-zA-Z0-9_.-]+?)(?:\.git)?/?$"
)
_SUBMODULE_HEADER_RE = re.compile(r'^\[submodule\s+"[^"]+"\]\s*$')
_KV_RE = re.compile(r"^\s*([a-zA-Z0-9_-]+)\s*=\s*(.+?)\s*$")


def parse_gitmodules(content: str) -> dict[str, tuple[str, str | None]]:
    """Parse a .gitmodules file into a mapping of submodule_path -> (url, branch)."""
    mapping: dict[str, tuple[str, str | None]] = {}
    current_path: str | None = None
    current_url: str | None = None
    current_branch: str | None = None

    def _flush() -> None:
        if current_path and current_url:
            mapping[current_path] = (current_url, current_branch)

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if _SUBMODULE_HEADER_RE.match(line):
            _flush()
            current_path = None
            current_url = None
            current_branch = None
            continue
        kv = _KV_RE.match(raw_line)
        if not kv:
            continue
        key, val = kv.group(1).lower(), kv.group(2).strip()
        if key == "path":
            current_path = val
        elif key == "url":
            current_url = val
        elif key == "branch":
            current_branch = val

    _flush()
    return mapping


def resolve_github_repo_from_url(url: str, parent_repo: str) -> str | None:
    """Resolve a .gitmodules URL (HTTPS, SSH, or relative) to GitHub 'owner/repo'."""
    cleaned = url.strip()
    match = _GITHUB_URL_RE.match(cleaned)
    if match:
        return f"{match.group(1)}/{match.group(2)}"

    if cleaned.startswith("../") or cleaned.startswith("./"):
        parent_owner = parent_repo.split("/", 1)[0]
        parts = [p for p in cleaned.split("/") if p not in (".", "..", "")]
        if len(parts) == 1:
            repo_name = parts[0].removesuffix(".git")
            return f"{parent_owner}/{repo_name}"
        if len(parts) >= 2:
            owner_name = parts[-2]
            repo_name = parts[-1].removesuffix(".git")
            return f"{owner_name}/{repo_name}"

    return None


def extract_updated_submodules(
    files: list[dict[str, Any]],
) -> list[tuple[str, str | None, str]]:
    """Extract (submodule_path, old_sha, new_sha) for updated or newly added gitlinks."""
    updates: list[tuple[str, str | None, str]] = []
    for file_info in files:
        patch = file_info.get("patch")
        if not isinstance(patch, str) or "Subproject commit" not in patch:
            continue
        new_match = _NEW_SUBPROJECT_RE.search(patch)
        if not new_match:
            # Deleted submodule: ignore
            continue
        old_match = _OLD_SUBPROJECT_RE.search(patch)
        old_sha = old_match.group(1) if old_match else None
        new_sha = new_match.group(1)
        if old_sha == new_sha:
            continue
        filename = str(file_info.get("filename", ""))
        if filename:
            updates.append((filename, old_sha, new_sha))
    return updates


def extract_pr_links_from_body(body: str) -> dict[str, list[int]]:
    """Extract GitHub PR URLs from markdown body grouped by lowercase 'owner/repo'."""
    links: dict[str, list[int]] = {}
    for match in _PR_LINK_RE.finditer(body):
        repo_key = f"{match.group(1)}/{match.group(2)}".lower()
        pr_num = int(match.group(3))
        bucket = links.setdefault(repo_key, [])
        if pr_num not in bucket:
            bucket.append(pr_num)
    return links


def _classify_pr_kind(pr_data: dict[str, Any]) -> StackNodeKind:
    """Classify a GitHub PR payload into OPEN_PR, MERGED_PR, or CLOSED_PR."""
    state = str(pr_data.get("state", "")).lower()
    if state == "open":
        return StackNodeKind.OPEN_PR
    if pr_data.get("merged_at"):
        return StackNodeKind.MERGED_PR
    return StackNodeKind.CLOSED_PR


def _safe_slug(name: str) -> str:
    """Convert a repository short name into a filesystem-safe directory slug."""
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", name).strip("-") or "repo"


def _make_node_id(
    depth: int,
    repo: str,
    pr_number: int | None,
    head_sha: str | None,
    used_ids: set[str],
) -> str:
    """Build a unique, depth-prefixed directory-safe node_id."""
    short_repo = _safe_slug(repo.split("/")[-1])
    suffix = f"pr{pr_number}" if pr_number is not None else (head_sha or "unknown")[:7]
    base_id = f"{depth:02d}_{short_repo}_{suffix}"
    candidate = base_id
    idx = 2
    while candidate in used_ids:
        candidate = f"{base_id}_{idx}"
        idx += 1
    used_ids.add(candidate)
    return candidate


def _pick_best_pr(prs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer an open PR; otherwise return the first merged/closed PR."""
    if not prs:
        return None
    for pr in prs:
        if str(pr.get("state", "")).lower() == "open":
            return pr
    for pr in prs:
        if pr.get("merged_at"):
            return pr
    return prs[0]


def _build_node_paths(node_id: str, postable: bool) -> tuple[str, str, str | None, str]:
    """Build relative review artifact paths for a stack node."""
    return (
        node_id,
        f"{node_id}/review.md",
        f"{node_id}/review_payload.json" if postable else None,
        f"{node_id}/review_payload_body.md",
    )


def resolve_pr_stack(
    client: GitHubClient,
    pr_url: str,
    max_depth: int = 5,
    output_dir: Path | None = None,
    overwrite: bool = False,
) -> StackManifest:
    """Recursively resolve a GitHub PR and all updated git submodule PRs into a StackManifest."""
    parsed = parse_github_pr_url(pr_url)
    root_repo = parsed.full_repo
    root_pr_number = parsed.pr_number

    root_pr = client.get_pull_request(root_repo, root_pr_number)
    root_files = client.get_pr_files(root_repo, root_pr_number)
    root_kind = _classify_pr_kind(root_pr)
    root_postable = root_kind == StackNodeKind.OPEN_PR
    root_base_sha = str((root_pr.get("base") or {}).get("sha") or "") or None
    root_head_sha = str((root_pr.get("head") or {}).get("sha") or "") or None
    root_author = str((root_pr.get("user") or {}).get("login") or "") or None
    root_title = str(root_pr.get("title") or "") or None
    root_html_url = str(
        root_pr.get("html_url")
        or f"https://github.com/{root_repo}/pull/{root_pr_number}"
    )
    root_body = str(root_pr.get("body") or "")

    used_ids: set[str] = set()
    root_node_id = _make_node_id(0, root_repo, root_pr_number, root_head_sha, used_ids)
    root_review_dir, root_review_md, root_payload_json, root_payload_body = (
        _build_node_paths(root_node_id, root_postable)
    )

    root_node = StackNode(
        node_id=root_node_id,
        depth=0,
        parent_node_id=None,
        submodule_path=None,
        repo=root_repo,
        pr_number=root_pr_number,
        pr_url=root_html_url,
        pr_title=root_title,
        pr_author=root_author,
        kind=root_kind,
        resolution_method=ResolutionMethod.ROOT,
        base_sha=root_base_sha,
        head_sha=root_head_sha,
        sha_matches_pr_head=True,
        changed_files_count=len(root_files),
        postable=root_postable,
        review_dir=root_review_dir,
        review_md_path=root_review_md,
        payload_json_path=root_payload_json,
        payload_body_path=root_payload_body,
    )

    nodes: list[StackNode] = [root_node]
    warnings: list[str] = []
    visited: set[tuple[str, str | None, str | None]] = {
        (root_repo.lower(), root_base_sha, root_head_sha)
    }

    # Queue items: (parent_node, parent_files, parent_body)
    queue: deque[tuple[StackNode, list[dict[str, Any]], str]] = deque(
        [(root_node, root_files, root_body)]
    )
    # Accumulate all PR links seen in ancestor bodies (UFS WM often lists the whole tree in root body)
    known_body_links: dict[str, list[int]] = extract_pr_links_from_body(root_body)

    while queue:
        parent_node, parent_files, parent_body = queue.popleft()
        sub_updates = extract_updated_submodules(parent_files)
        if not sub_updates:
            continue

        if parent_node.depth >= max_depth:
            msg = (
                f"Reached max_depth={max_depth} at {parent_node.repo}; "
                f"skipping {len(sub_updates)} deeper submodule update(s)."
            )
            warnings.append(msg)
            logger.warning(msg)
            continue

        # Merge any PR links mentioned in this parent's body
        for repo_k, pr_nums in extract_pr_links_from_body(parent_body).items():
            bucket = known_body_links.setdefault(repo_k, [])
            for n in pr_nums:
                if n not in bucket:
                    bucket.append(n)

        # Fetch .gitmodules at parent's head_sha
        gitmodules_map: dict[str, tuple[str, str | None]] = {}
        if parent_node.head_sha:
            try:
                gm_text = client.get_file_content(
                    parent_node.repo, ".gitmodules", parent_node.head_sha
                )
                gitmodules_map = parse_gitmodules(gm_text)
            except GitHubApiError as exc:
                msg = (
                    f"Could not fetch .gitmodules for {parent_node.repo}@"
                    f"{parent_node.head_sha[:8]}: {exc}"
                )
                warnings.append(msg)
                logger.warning(msg)

        child_depth = parent_node.depth + 1

        for sub_path, old_sha, new_sha in sub_updates:
            gm_entry = gitmodules_map.get(sub_path)
            sub_url = gm_entry[0] if gm_entry else None
            sub_branch = gm_entry[1] if gm_entry else None
            raw_repo = (
                resolve_github_repo_from_url(sub_url, parent_node.repo)
                if sub_url
                else None
            )

            if raw_repo is None:
                node_id = _make_node_id(child_depth, sub_path, None, new_sha, used_ids)
                warn = (
                    f"Submodule '{sub_path}' in {parent_node.repo} has non-GitHub or "
                    f"unresolvable URL ({sub_url!r})."
                )
                warnings.append(warn)
                u_dir, u_md, u_json, u_body = _build_node_paths(node_id, False)
                nodes.append(
                    StackNode(
                        node_id=node_id,
                        depth=child_depth,
                        parent_node_id=parent_node.node_id,
                        submodule_path=sub_path,
                        repo=sub_url or sub_path,
                        kind=StackNodeKind.UNREACHABLE,
                        resolution_method=ResolutionMethod.FAILED,
                        base_sha=old_sha,
                        head_sha=new_sha,
                        postable=False,
                        warning=warn,
                        review_dir=u_dir,
                        review_md_path=u_md,
                        payload_json_path=u_json,
                        payload_body_path=u_body,
                    )
                )
                continue

            # Fork-to-upstream canonical repo normalization
            canonical_repo = raw_repo
            fork_repo: str | None = None
            try:
                repo_info = client.get_repo_info(raw_repo)
                parent_info = repo_info.get("parent")
                if (
                    repo_info.get("fork")
                    and isinstance(parent_info, dict)
                    and parent_info.get("full_name")
                ):
                    fork_repo = raw_repo
                    canonical_repo = str(parent_info["full_name"])
            except GitHubApiError as exc:
                logger.warning(
                    "Could not inspect repo metadata for %s: %s", raw_repo, exc
                )

            visit_key = (canonical_repo.lower(), old_sha, new_sha)
            if visit_key in visited:
                msg = (
                    f"Cycle or duplicate submodule update detected for {canonical_repo} "
                    f"({(old_sha or 'new')[:8]}..{new_sha[:8]}); skipping."
                )
                warnings.append(msg)
                continue
            visited.add(visit_key)

            # Multi-signal PR resolution across raw_repo, fork parent, and any same-named
            # fork-network repository explicitly linked in ancestor PR bodies (e.g.,
            # ufs-community/ccpp-physics when .gitmodules points to a fork of NCAR/ccpp-physics).
            search_repos: list[str] = [raw_repo]
            if canonical_repo.lower() != raw_repo.lower():
                search_repos.append(canonical_repo)
            repo_short = canonical_repo.split("/")[-1].lower()
            for body_repo_key in known_body_links:
                if body_repo_key.split("/")[-1] == repo_short and body_repo_key not in {
                    r.lower() for r in search_repos
                }:
                    search_repos.append(body_repo_key)

            matched_pr: dict[str, Any] | None = None
            resolved_repo = canonical_repo
            res_method = ResolutionMethod.COMPARE_FALLBACK
            sha_matches: bool | None = None
            node_warning: str | None = None

            # Signal 1: Parent/ancestor PR body cross-reference
            for target_repo in search_repos:
                for cand_num in known_body_links.get(target_repo.lower(), []):
                    try:
                        cand_pr = client.get_pull_request(target_repo, cand_num)
                    except GitHubApiError:
                        continue
                    cand_head = str((cand_pr.get("head") or {}).get("sha") or "")
                    cand_merge = str(cand_pr.get("merge_commit_sha") or "")
                    base_repo = (cand_pr.get("base") or {}).get("repo")
                    canonical_name = (
                        str(base_repo["full_name"])
                        if isinstance(base_repo, dict) and base_repo.get("full_name")
                        else target_repo
                    )
                    matched_pr = cand_pr
                    resolved_repo = canonical_name
                    res_method = ResolutionMethod.PR_BODY_LINK
                    if new_sha in (cand_head, cand_merge):
                        sha_matches = True
                        node_warning = None
                        break
                    sha_matches = False
                    node_warning = (
                        f"Parent gitlink points to {new_sha[:8]}, but linked PR "
                        f"{target_repo}#{cand_num} head is {cand_head[:8]}."
                    )
                if matched_pr is not None:
                    break

            # Signal 2a: /commits/{new_sha}/pulls across candidate repos
            if matched_pr is None:
                for target_repo in search_repos:
                    try:
                        commit_prs = client.get_pulls_for_commit(target_repo, new_sha)
                        picked = _pick_best_pr(commit_prs)
                        if picked is not None:
                            pr_num = int(picked["number"])
                            matched_pr = client.get_pull_request(target_repo, pr_num)
                            resolved_repo = target_repo
                            res_method = ResolutionMethod.COMMIT_PULLS_API
                            sha_matches = True
                            break
                    except GitHubApiError as exc:
                        logger.debug(
                            "commits/%s/pulls lookup failed on %s: %s",
                            new_sha[:8],
                            target_repo,
                            exc,
                        )

            # Signal 2b: Fork-branch backup lookup (?head={fork_owner}:{branch})
            if matched_pr is None and fork_repo and sub_branch:
                fork_owner = fork_repo.split("/", 1)[0]
                try:
                    head_prs = client.get_pulls_by_head(
                        canonical_repo, f"{fork_owner}:{sub_branch}", state="all"
                    )
                    for cand_pr in head_prs:
                        cand_head = str((cand_pr.get("head") or {}).get("sha") or "")
                        if cand_head == new_sha:
                            matched_pr = cand_pr
                            resolved_repo = canonical_repo
                            res_method = ResolutionMethod.FORK_HEAD_API
                            sha_matches = True
                            break
                except GitHubApiError as exc:
                    logger.debug(
                        "pulls?head=%s:%s lookup failed on %s: %s",
                        fork_owner,
                        sub_branch,
                        canonical_repo,
                        exc,
                    )

            effective_fork_repo = (
                fork_repo
                if fork_repo and fork_repo.lower() != resolved_repo.lower()
                else None
            )

            child_files: list[dict[str, Any]] = []
            child_body = ""

            if matched_pr is not None:
                child_pr_num = int(matched_pr["number"])
                child_kind = _classify_pr_kind(matched_pr)
                child_postable = child_kind == StackNodeKind.OPEN_PR
                child_head_sha = (
                    str((matched_pr.get("head") or {}).get("sha") or "") or new_sha
                )
                child_base_sha = (
                    str((matched_pr.get("base") or {}).get("sha") or "") or old_sha
                )
                child_author = (
                    str((matched_pr.get("user") or {}).get("login") or "") or None
                )
                child_title = str(matched_pr.get("title") or "") or None
                child_url = str(
                    matched_pr.get("html_url")
                    or f"https://github.com/{resolved_repo}/pull/{child_pr_num}"
                )
                child_body = str(matched_pr.get("body") or "")
                try:
                    child_files = client.get_pr_files(resolved_repo, child_pr_num)
                except GitHubApiError as exc:
                    warn_txt = f"Failed to fetch files for {resolved_repo}#{child_pr_num}: {exc}"
                    node_warning = (
                        f"{node_warning} {warn_txt}".strip()
                        if node_warning
                        else warn_txt
                    )

                if node_warning:
                    warnings.append(node_warning)

                node_id = _make_node_id(
                    child_depth, resolved_repo, child_pr_num, child_head_sha, used_ids
                )
                c_dir, c_md, c_json, c_body = _build_node_paths(node_id, child_postable)
                child_node = StackNode(
                    node_id=node_id,
                    depth=child_depth,
                    parent_node_id=parent_node.node_id,
                    submodule_path=sub_path,
                    repo=resolved_repo,
                    fork_repo=effective_fork_repo,
                    pr_number=child_pr_num,
                    pr_url=child_url,
                    pr_title=child_title,
                    pr_author=child_author,
                    kind=child_kind,
                    resolution_method=res_method,
                    base_sha=child_base_sha,
                    head_sha=child_head_sha,
                    sha_matches_pr_head=sha_matches,
                    changed_files_count=len(child_files),
                    postable=child_postable,
                    warning=node_warning,
                    review_dir=c_dir,
                    review_md_path=c_md,
                    payload_json_path=c_json,
                    payload_body_path=c_body,
                )
                nodes.append(child_node)
                queue.append((child_node, child_files, child_body))
            else:
                # Signal 3: Commit-range fallback
                child_kind = StackNodeKind.COMMIT_RANGE_ONLY
                if old_sha:
                    try:
                        cmp_data = client.compare_commits(
                            canonical_repo, old_sha, new_sha
                        )
                        raw_cmp_files = cmp_data.get("files")
                        if isinstance(raw_cmp_files, list):
                            child_files = raw_cmp_files
                    except GitHubApiError as exc:
                        child_kind = StackNodeKind.UNREACHABLE
                        res_method = ResolutionMethod.FAILED
                        node_warning = (
                            f"Could not compare {canonical_repo} "
                            f"{old_sha[:8]}...{new_sha[:8]}: {exc}"
                        )
                        warnings.append(node_warning)

                node_id = _make_node_id(
                    child_depth, canonical_repo, None, new_sha, used_ids
                )
                f_dir, f_md, f_json, f_body = _build_node_paths(node_id, False)
                child_node = StackNode(
                    node_id=node_id,
                    depth=child_depth,
                    parent_node_id=parent_node.node_id,
                    submodule_path=sub_path,
                    repo=canonical_repo,
                    fork_repo=fork_repo,
                    kind=child_kind,
                    resolution_method=res_method,
                    base_sha=old_sha,
                    head_sha=new_sha,
                    changed_files_count=len(child_files),
                    postable=False,
                    warning=node_warning,
                    review_dir=f_dir,
                    review_md_path=f_md,
                    payload_json_path=f_json,
                    payload_body_path=f_body,
                )
                nodes.append(child_node)
                if child_files:
                    queue.append((child_node, child_files, ""))

    required_orgs = sorted({n.repo.split("/", 1)[0] for n in nodes if n.postable})
    manifest = StackManifest(
        root_pr_url=root_html_url,
        root_repo=root_repo,
        root_pr_number=root_pr_number,
        max_depth=max_depth,
        nodes=nodes,
        required_orgs=required_orgs,
        warnings=warnings,
    )

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = output_dir / "stack_manifest.json"
        if manifest_path.exists() and not overwrite:
            raise FileExistsError(
                f"Refusing to overwrite existing manifest: {manifest_path}. "
                "Use a dedicated per-cycle subdirectory or pass overwrite=True."
            )
        manifest_path.write_text(
            manifest.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        logger.info("Wrote recursive stack manifest to %s", manifest_path)

    return manifest
