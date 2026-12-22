"""Local Model Context Protocol (MCP) server for UFS-Chem code reviews."""

import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from ufs_chem_pr_review_mcp.config import (
    RetrievalWeightsConfig,
    Settings,
    is_cloud_synced_path,
    load_repositories_config,
)
from ufs_chem_pr_review_mcp.db.repository import ReviewDatabase
from ufs_chem_pr_review_mcp.ingest.classifier import detect_language
from ufs_chem_pr_review_mcp.ingest.client import (
    GitHubApiError,
    GitHubClient,
    resolve_github_token,
)
from ufs_chem_pr_review_mcp.ingest.diff_tracker import normalize_fortran_continuations
from ufs_chem_pr_review_mcp.ingest.stack_resolver import (
    collect_submodule_ci_status,
    format_submodule_ci_markdown,
)
from ufs_chem_pr_review_mcp.ingest.stack_resolver import (
    resolve_pr_stack as _resolve_pr_stack_impl,
)
from ufs_chem_pr_review_mcp.logs import configure_logging, get_logger
from ufs_chem_pr_review_mcp.models.common import (
    OutputFormat,
    ReviewCategory,
    ReviewMode,
    SupportedLanguage,
)
from ufs_chem_pr_review_mcp.models.github import (
    ExistingPrComment,
    GitHubInlineComment,
    GitHubReviewPayload,
    parse_github_pr_url,
)
from ufs_chem_pr_review_mcp.models.local_review import (
    LocalReviewCommentInput,
    RecordReviewCommentsResponse,
    build_pending_review_payload,
    parse_review_executive_summary,
    parse_review_haiku,
    parse_review_markdown_findings,
    parse_review_model_attribution,
    parse_review_overview,
    parse_review_submodule_ci_status,
    validate_model_name,
)
from ufs_chem_pr_review_mcp.models.mcp_tools import (
    ChangedFileSummary,
    DatabaseUnavailableResponse,
    DomainFinding,
    GuidelineResourceInfo,
    PonytailFinding,
    ReviewContextResponse,
    SubmoduleCiEntry,
)
from ufs_chem_pr_review_mcp.models.patch import (
    CodePatch,
    build_unified_diff_patch,
)
from ufs_chem_pr_review_mcp.rules.ponytail import evaluate_ponytail_rules
from ufs_chem_pr_review_mcp.rules.ufs_chem import evaluate_ufs_chem_rules

logger = get_logger("server")

READ_ONLY_ANNOTATIONS = ToolAnnotations(readOnlyHint=True)
MUTATING_ANNOTATIONS = ToolAnnotations(readOnlyHint=False)


def _split_diff_by_file(diff_text: str) -> dict[str, str]:
    """Split unified diff text into a mapping of file_path -> file_diff_text."""
    files: dict[str, str] = {}
    current_file: str | None = None
    current_lines: list[str] = []

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if current_file and current_lines:
                files[current_file] = "\n".join(current_lines)
            m = re.search(r"b/(.+)$", line)
            current_file = m.group(1) if m else "unknown"
            current_lines = [line]
        else:
            if current_file:
                current_lines.append(line)

    if current_file and current_lines:
        files[current_file] = "\n".join(current_lines)

    return files


def _db_unavailable_json(tool_name: str) -> str:
    """Serialize a structured response indicating no review database is attached."""
    resp = DatabaseUnavailableResponse(
        tool=tool_name,
        message=(
            "No review database is configured (UFS_PR_REVIEW_DB_PATH is unset or does not exist). "
            "Set UFS_PR_REVIEW_DB_PATH to an existing SQLite database, post an issue to obtain "
            "a copy, or create one from scratch with the 'create-review-db' skill / "
            "'ufs-chem-pr-review-sync --create-db --db <path>'."
        ),
    )
    return resp.model_dump_json(indent=2)


def _open_optional_database(active_db_path: Path | None) -> ReviewDatabase | None:
    """Open an existing SQLite review database if configured, or return None for DB-less mode."""
    if active_db_path is None:
        logger.info(
            "UFS_PR_REVIEW_DB_PATH is not set; starting MCP server in DB-less mode."
        )
        return None

    resolved = active_db_path.expanduser()
    if not resolved.is_file():
        logger.warning(
            "Configured database path does not exist (%s); starting MCP server in DB-less mode "
            "without creating a database. Use the 'create-review-db' skill or "
            "'ufs-chem-pr-review-sync --create-db --db <path>' to create one.",
            resolved,
        )
        return None

    try:
        if os.access(resolved, os.W_OK):
            candidate = ReviewDatabase(
                resolved, read_only=False, create_if_missing=False
            )
            candidate.init_schema()
            return candidate
        candidate = ReviewDatabase(resolved, read_only=True, create_if_missing=False)
        conn = candidate.get_connection()
        try:
            conn.execute("SELECT 1 FROM review_comments LIMIT 1;")
        finally:
            conn.close()
        logger.info(
            "Database path %s is read-only; starting MCP server in read-only DB mode.",
            resolved,
        )
        return candidate
    except (sqlite3.DatabaseError, OSError) as exc:
        logger.warning(
            "Could not open review database at %s (%s); falling back to DB-less mode.",
            resolved,
            exc,
        )
        return None


class _RetrievalWeightsLoader:
    """mtime-cached loader for live-reloading retrieval weights from repositories.yaml."""

    def __init__(self, config_path: Path) -> None:
        self._config_path = config_path
        self._last_mtime_ns: int | None = None
        self._cached = RetrievalWeightsConfig()

    def get_weights(self) -> RetrievalWeightsConfig:
        """Return current retrieval weights, reloading automatically when config mtime changes."""
        try:
            mtime_ns = self._config_path.stat().st_mtime_ns
        except OSError:
            return self._cached

        if mtime_ns != self._last_mtime_ns:
            try:
                loaded = load_repositories_config(self._config_path)
                self._cached = loaded.retrieval
                self._last_mtime_ns = mtime_ns
            except Exception as exc:
                logger.warning(
                    "Failed to reload retrieval weights from %s (%s); keeping previous weights.",
                    self._config_path,
                    exc,
                )
        return self._cached


def _build_context_response(
    diff_text: str,
    target_repo: str,
    pr_number: int | None,
    review_mode: ReviewMode,
    include_ponytail: bool,
    max_context_comments: int,
    db: ReviewDatabase | None,
    existing_pr_comments: list[ExistingPrComment] | None = None,
    retrieval_weights: RetrievalWeightsConfig | None = None,
    *,
    base_sha: str | None = None,
    head_sha: str | None = None,
    changed_files: list[ChangedFileSummary] | None = None,
    include_diff: bool = True,
    diff_output_path: str | None = None,
    submodule_ci_entries: list[SubmoduleCiEntry] | None = None,
    submodule_ci_markdown: str | None = None,
) -> ReviewContextResponse:
    """Analyze diff, run rules, and retrieve historical context."""
    file_diffs = _split_diff_by_file(diff_text)
    touched_files = list(file_diffs.keys())

    detected_languages: set[SupportedLanguage] = set()
    ponytail_findings: list[PonytailFinding] = []
    domain_findings: list[DomainFinding] = []
    suggested_patches: list[CodePatch] = []

    for fpath, fdiff in file_diffs.items():
        lang = detect_language(fpath)
        detected_languages.add(lang)

        # Normalize Fortran continuations if applicable
        eval_diff = fdiff
        if lang == SupportedLanguage.FORTRAN:
            norm_lines, _ = normalize_fortran_continuations(fdiff.splitlines())
            eval_diff = "\n".join(norm_lines)

        # Run Ponytail audit
        if include_ponytail:
            pt_list = evaluate_ponytail_rules(fpath, eval_diff, lang)
            ponytail_findings.extend(pt_list)
            for pt in pt_list:
                if pt.patch:
                    suggested_patches.append(pt.patch)

        # Run UFS-Chem domain rules
        dom_list = evaluate_ufs_chem_rules(fpath, eval_diff, lang)
        domain_findings.extend(dom_list)
        for dom in dom_list:
            if dom.patch:
                suggested_patches.append(dom.patch)

    # Retrieve historical comments when an external database is attached
    if db is not None:
        history = db.query_relevant_comments(
            target_repo=target_repo,
            touched_files=touched_files,
            languages=list(detected_languages),
            limit=max_context_comments,
            weights=retrieval_weights,
        )
        database_enabled = True
        prompt = (
            "Please review this pull request diff using the historical review context, "
            "automated ponytail over-engineering findings, and domain correctness rules provided. "
            "Produce a Critical Summary covering high-risk issues, lines removable, and inline suggestions."
        )
    else:
        history = []
        database_enabled = False
        prompt = (
            "Please review this pull request diff using the automated ponytail over-engineering "
            "findings and domain correctness rules provided (running in DB-less mode without "
            "historical review precedents). Produce a Critical Summary covering high-risk issues, "
            "lines removable, and inline suggestions."
        )

    latest_indexed_at: str | None = None
    db_path_str: str | None = None
    cloud_synced = False
    if db is not None:
        db_path_str = str(db.db_path)
        cloud_synced = is_cloud_synced_path(db.db_path)
        latest_indexed_at = db.get_latest_comment_timestamp(target_repo)

    return ReviewContextResponse(
        repo=target_repo,
        pr_number=pr_number,
        base_sha=base_sha,
        head_sha=head_sha,
        review_mode=review_mode,
        database_enabled=database_enabled,
        db_path=db_path_str,
        latest_indexed_at=latest_indexed_at,
        is_cloud_synced=cloud_synced,
        touched_files=touched_files,
        changed_files=changed_files or [],
        detected_languages=list(detected_languages),
        historical_matches=history,
        ponytail_findings=ponytail_findings,
        domain_findings=domain_findings,
        suggested_patches=suggested_patches,
        diff_text=diff_text if include_diff else None,
        diff_output_path=diff_output_path,
        existing_pr_comments=existing_pr_comments or [],
        submodule_ci_entries=submodule_ci_entries or [],
        submodule_ci_markdown=submodule_ci_markdown,
        critical_summary_prompt=prompt,
    )


def _render_markdown(ctx: ReviewContextResponse) -> str:
    """Render a structured markdown code review."""
    lines: list[str] = []

    if ctx.review_mode in (ReviewMode.SUMMARY_AND_INLINE, ReviewMode.SUMMARY_ONLY):
        lines.append(
            f"## Code Review Summary: `{ctx.repo}`"
            + (f" (PR #{ctx.pr_number})" if ctx.pr_number else "")
        )
        lines.append("")
        lines.append("### Critical Summary")
        if not ctx.domain_findings and not ctx.ponytail_findings:
            lines.append(
                "No critical issues or domain violations identified. Code looks clean."
            )
        else:
            lines.append(
                f"- **Domain / Correctness Issues**: {len(ctx.domain_findings)}"
            )
            lines.append(
                f"- **Over-engineering Catches**: {len(ctx.ponytail_findings)}"
            )

        lines.append("")
        lines.append("### Ponytail Audit")
        if not ctx.ponytail_findings:
            lines.append("> Lean already. Ship.")
        else:
            total_saved = sum(f.lines_saved_estimate for f in ctx.ponytail_findings)
            lines.append(f"> Net lines removable estimate: **{total_saved} lines**")
            for pf in ctx.ponytail_findings:
                lines.append(
                    f"- `L{pf.line_number}` `{pf.file_path}`: **[{pf.tag}]** {pf.what_to_cut}. {pf.replacement}."
                )
        lines.append("")

    if ctx.review_mode in (ReviewMode.SUMMARY_AND_INLINE, ReviewMode.INLINE_ONLY):
        if ctx.existing_pr_comments:
            lines.append("### Existing PR Discussions & Pending Drafts")
            for epc in ctx.existing_pr_comments:
                draft_prefix = "[PENDING REVIEW DRAFT] " if epc.is_pending else ""
                loc = (
                    f"`{epc.path}:{epc.line}`"
                    if epc.path and epc.line
                    else "Conversation thread"
                )
                body_preview = (
                    epc.body.strip().splitlines()[0] if epc.body.strip() else ""
                )
                if len(body_preview) > 120:
                    body_preview = body_preview[:117] + "..."
                lines.append(
                    f"- {draft_prefix}**@{epc.author}** ({loc}): {body_preview}"
                )
            lines.append("")

        if ctx.domain_findings:
            lines.append("### Domain Findings & Inline Recommendations")
            for df in ctx.domain_findings:
                lines.append(
                    f"- `{df.file_path}:{df.line_number}` **[{df.rule_name}]** (Criticality: {df.criticality}/5)"
                )
                lines.append(f"  {df.explanation}")
                if df.replacement_code:
                    lines.append(f"  ```suggestion\n  {df.replacement_code}\n  ```")
            lines.append("")

        if ctx.suggested_patches:
            lines.append("### Machine-Applicable Patches")
            lines.append("Run `git apply` with the following unified diff:")
            lines.append("```diff")
            patch_res = build_unified_diff_patch(ctx.suggested_patches)
            lines.append(patch_res.patch_text.strip())
            lines.append("```")
            lines.append("")

    return "\n".join(lines)


def _render_github_json(ctx: ReviewContextResponse) -> str:
    """Render GitHub Review API JSON payload."""
    comments: list[GitHubInlineComment] = []

    for df in ctx.domain_findings:
        comments.append(
            GitHubInlineComment(
                path=df.file_path,
                line=df.line_number,
                side="RIGHT",
                body=df.explanation,
                suggested_change=df.replacement_code,
            )
        )

    for pf in ctx.ponytail_findings:
        comments.append(
            GitHubInlineComment(
                path=pf.file_path,
                line=pf.line_number,
                side="RIGHT",
                body=f"[{pf.tag}] {pf.what_to_cut}. {pf.replacement}.",
                suggested_change=pf.replacement_code
                if pf.replacement_code is not None
                else None,
            )
        )

    summary_text = _render_markdown(ctx)
    payload = GitHubReviewPayload(
        body=summary_text,
        comments=comments,
    )
    return payload.to_gh_api_json()


def _format_context_response(ctx: ReviewContextResponse, output_format: str) -> str:
    """Format ReviewContextResponse into specified OutputFormat (patch, github_json, json, or markdown)."""
    fmt = OutputFormat(output_format)
    if fmt == OutputFormat.PATCH:
        return build_unified_diff_patch(ctx.suggested_patches).patch_text
    if fmt == OutputFormat.GITHUB_JSON:
        return _render_github_json(ctx)
    if fmt == OutputFormat.JSON:
        return ctx.model_dump_json(indent=2)
    return _render_markdown(ctx)


def _parse_existing_comments(
    pr_comments: list[dict[str, Any]],
    issue_comments: list[dict[str, Any]],
    pending_comments: list[dict[str, Any]],
) -> list[ExistingPrComment]:
    """Parse raw GitHub API comments into strongly typed ExistingPrComment models."""
    existing: list[ExistingPrComment] = []
    seen_ids: set[int] = set()

    for c in pr_comments:
        cid = c.get("id")
        if cid is not None and cid in seen_ids:
            continue
        if cid is not None:
            seen_ids.add(cid)
        user = c.get("user")
        author = user.get("login", "unknown") if isinstance(user, dict) else "unknown"
        existing.append(
            ExistingPrComment(
                comment_id=cid,
                author=author,
                body=c.get("body", ""),
                created_at=c.get("created_at"),
                path=c.get("path"),
                line=c.get("line") or c.get("original_line"),
                side=c.get("side", "RIGHT"),
                is_pending=False,
                review_id=c.get("pull_request_review_id"),
                in_reply_to_id=c.get("in_reply_to_id"),
            )
        )

    for c in issue_comments:
        cid = c.get("id")
        if cid is not None and cid in seen_ids:
            continue
        if cid is not None:
            seen_ids.add(cid)
        user = c.get("user")
        author = user.get("login", "unknown") if isinstance(user, dict) else "unknown"
        existing.append(
            ExistingPrComment(
                comment_id=cid,
                author=author,
                body=c.get("body", ""),
                created_at=c.get("created_at"),
                path=None,
                line=None,
                side="RIGHT",
                is_pending=False,
                review_id=None,
                in_reply_to_id=None,
            )
        )

    for c in pending_comments:
        cid = c.get("id")
        if cid is not None and cid in seen_ids:
            continue
        if cid is not None:
            seen_ids.add(cid)
        user = c.get("user")
        author = user.get("login", "unknown") if isinstance(user, dict) else "unknown"
        existing.append(
            ExistingPrComment(
                comment_id=cid,
                author=author,
                body=c.get("body", ""),
                created_at=c.get("created_at"),
                path=c.get("path"),
                line=c.get("line") or c.get("original_line"),
                side=c.get("side", "RIGHT"),
                is_pending=True,
                review_id=c.get("review_id"),
                in_reply_to_id=c.get("in_reply_to_id"),
            )
        )

    return existing


def create_mcp_server(db_path: Path | None = None) -> FastMCP:
    """Initialize and configure the FastMCP server instance."""
    settings = Settings()
    active_db_path = db_path if db_path is not None else settings.db_path

    # Configure logging strictly to sys.stderr to protect stdout JSON-RPC transport
    configure_logging(level=settings.log_level, stream=sys.stderr)

    db = _open_optional_database(active_db_path)
    weights_loader = _RetrievalWeightsLoader(settings.config_file)

    mcp = FastMCP("ufs-chem-pr-review-mcp")

    # 1. evaluate_diff
    @mcp.tool(
        annotations=READ_ONLY_ANNOTATIONS,
        description="Evaluates a git diff text. Matches historical review comments, runs ponytail and domain audits, and outputs structured review context, markdown, or patches.",
    )
    def evaluate_diff(
        diff_text: str,
        target_repo: str = "ufs-community/CATChem",
        output_format: str = "markdown",
        review_mode: str = "summary_and_inline",
        include_ponytail_audit: bool = True,
        max_context_comments: int = 15,
    ) -> str:
        ctx = _build_context_response(
            diff_text=diff_text,
            target_repo=target_repo,
            pr_number=None,
            review_mode=ReviewMode(review_mode),
            include_ponytail=include_ponytail_audit,
            max_context_comments=max_context_comments,
            db=db,
            retrieval_weights=weights_loader.get_weights(),
        )
        return _format_context_response(ctx, output_format)

    # 2. evaluate_pr
    @mcp.tool(
        annotations=READ_ONLY_ANNOTATIONS,
        description="Evaluates a GitHub pull request in a UFS-Chem repository. Parses the PR diff, retrieves matching historical review comments, runs ponytail and domain audits, and outputs structured review context.",
    )
    def evaluate_pr(
        repo: str | None = None,
        pr_number: int | None = None,
        pr_url: str | None = None,
        output_format: str = "markdown",
        review_mode: str = "summary_and_inline",
        include_ponytail_audit: bool = True,
        max_context_comments: int = 15,
        include_diff: bool = True,
        diff_output_path: str | None = None,
        include_submodule_ci: bool = False,
    ) -> str:
        if pr_url:
            try:
                comp = parse_github_pr_url(pr_url)
                target_repo = comp.full_repo
                target_pr = comp.pr_number
            except ValueError as e:
                return json.dumps(
                    {"error": str(e), "message": "Invalid pr_url provided."}
                )
        elif repo and pr_number:
            target_repo = repo
            target_pr = pr_number
        else:
            return json.dumps(
                {
                    "error": "Missing arguments",
                    "message": "Must provide either pr_url or both repo and pr_number.",
                }
            )

        token = resolve_github_token(settings.github_token)
        client = GitHubClient(token=token)
        base_sha: str | None = None
        head_sha: str | None = None
        changed_files: list[ChangedFileSummary] = []
        submodule_ci_entries: list[SubmoduleCiEntry] = []
        submodule_ci_markdown: str | None = None
        try:
            diff_text = client.get_pr_diff(target_repo, target_pr)
            pr_comments = client.get_pr_comments(target_repo, target_pr)
            issue_comments = client.get_issue_comments(target_repo, target_pr)
            pending_comments = client.get_pending_review_comments(
                target_repo, target_pr
            )
            try:
                pr_meta = client.get_pull_request(target_repo, target_pr)
                base_obj = pr_meta.get("base")
                head_obj = pr_meta.get("head")
                if isinstance(base_obj, dict) and isinstance(base_obj.get("sha"), str):
                    base_sha = base_obj["sha"]
                if isinstance(head_obj, dict) and isinstance(head_obj.get("sha"), str):
                    head_sha = head_obj["sha"]
            except Exception:
                pass
            pr_files: list[dict[str, Any]] = []
            try:
                raw_files = client.get_pr_files(target_repo, target_pr)
                if isinstance(raw_files, list):
                    pr_files = raw_files
                    changed_files = [
                        ChangedFileSummary(
                            path=str(f.get("filename", "")),
                            status=str(f.get("status", "modified")),
                            additions=int(f.get("additions", 0)),
                            deletions=int(f.get("deletions", 0)),
                        )
                        for f in pr_files
                        if f.get("filename")
                    ]
            except Exception:
                pass
            if include_submodule_ci and head_sha:
                submodule_ci_entries = collect_submodule_ci_status(
                    client, target_repo, head_sha, pr_files
                )
                submodule_ci_markdown = format_submodule_ci_markdown(
                    submodule_ci_entries
                )
        except GitHubApiError as e:
            return json.dumps(
                {"error": str(e), "message": "Failed to fetch PR diff from GitHub."}
            )
        finally:
            client.close()

        written_diff_path: str | None = None
        if diff_output_path:
            out_p = Path(diff_output_path).expanduser()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(diff_text, encoding="utf-8")
            written_diff_path = str(out_p.resolve())

        existing_comments = _parse_existing_comments(
            pr_comments=pr_comments,
            issue_comments=issue_comments,
            pending_comments=pending_comments,
        )

        ctx = _build_context_response(
            diff_text=diff_text,
            target_repo=target_repo,
            pr_number=target_pr,
            review_mode=ReviewMode(review_mode),
            include_ponytail=include_ponytail_audit,
            max_context_comments=max_context_comments,
            db=db,
            existing_pr_comments=existing_comments,
            retrieval_weights=weights_loader.get_weights(),
            base_sha=base_sha,
            head_sha=head_sha,
            changed_files=changed_files,
            include_diff=include_diff,
            diff_output_path=written_diff_path,
            submodule_ci_entries=submodule_ci_entries,
            submodule_ci_markdown=submodule_ci_markdown,
        )
        return _format_context_response(ctx, output_format)

    # 3. search_review_history
    @mcp.tool(
        annotations=READ_ONLY_ANNOTATIONS,
        description="Performs full-text search across historical review comments and threads with metadata filters.",
    )
    def search_review_history(
        query: str,
        repo: str | None = None,
        language: str | None = None,
        category: str | None = None,
        min_criticality: int | None = None,
        has_diff_followup_only: bool = False,
        limit: int = 10,
    ) -> str:
        if db is None:
            return _db_unavailable_json("search_review_history")
        results = db.search_review_comments(
            query=query,
            repo=repo,
            language=SupportedLanguage(language) if language else None,
            category=ReviewCategory(category) if category else None,
            min_criticality=min_criticality,
            has_diff_followup_only=has_diff_followup_only,
            limit=limit,
        )
        return json.dumps([r.model_dump(mode="json") for r in results], indent=2)

    # 4. get_repo_review_stats
    @mcp.tool(
        annotations=READ_ONLY_ANNOTATIONS,
        description="Retrieves review statistics for a UFS-Chem repository (total PRs, comments, top reviewers, followup acceptance rate).",
    )
    def get_repo_review_stats(repo: str) -> str:
        if db is None:
            return _db_unavailable_json("get_repo_review_stats")
        stats = db.get_repo_stats(repo)
        stats["database_enabled"] = True
        stats["db_path"] = str(db.db_path)
        stats["is_cloud_synced"] = is_cloud_synced_path(db.db_path)
        stats["latest_indexed_at"] = db.get_latest_comment_timestamp(repo)
        return json.dumps(stats, indent=2)

    # 5. format_review_output
    @mcp.tool(
        annotations=READ_ONLY_ANNOTATIONS,
        description="Helper tool that converts structured findings into GitHub Review JSON, Markdown, or unified diff patch.",
    )
    def format_review_output(
        findings: list[dict[str, Any]],
        critical_summary: str,
        suggested_patches: list[dict[str, Any]] | None = None,
        output_format: str = "markdown",
        review_mode: str = "summary_and_inline",
    ) -> str:
        patches = [CodePatch.model_validate(p) for p in (suggested_patches or [])]
        fmt = OutputFormat(output_format)

        if fmt == OutputFormat.PATCH:
            # If explicit patches provided, use them; otherwise extract from findings
            if not patches:
                for f in findings:
                    if f.get("suggested_change"):
                        patches.append(
                            CodePatch(
                                file_path=f["path"],
                                start_line=f["line"],
                                end_line=f["line"],
                                original_code="",
                                replacement_code=f["suggested_change"] + "\n",
                                unified_hunk=f"@@ -{f['line']},1 +{f['line']},1 @@\n+{f['suggested_change']}\n",
                            )
                        )
            return build_unified_diff_patch(patches).patch_text

        if fmt == OutputFormat.GITHUB_JSON:
            comments = [
                GitHubInlineComment(
                    path=f["path"],
                    line=f["line"],
                    side=f.get("side", "RIGHT"),
                    start_line=f.get("start_line"),
                    start_side=f.get("start_side"),
                    body=f.get("body", ""),
                    suggested_change=f.get("suggested_change"),
                )
                for f in findings
            ]
            payload = GitHubReviewPayload(
                body=critical_summary,
                comments=comments,
            )
            return payload.to_gh_api_json()

        # Markdown output
        lines = [f"## Code Review Summary\n\n{critical_summary}\n"]
        for f in findings:
            lines.append(f"- `{f.get('path')}:{f.get('line')}`: {f.get('body')}")
            if f.get("suggested_change"):
                lines.append(f"  ```suggestion\n  {f['suggested_change']}\n  ```")
        return "\n".join(lines)

    # 6. generate_patch
    @mcp.tool(
        annotations=READ_ONLY_ANNOTATIONS,
        description="Assembles structured CodePatch objects into a single unified diff patch string compatible with git apply.",
    )
    def generate_patch(patches: list[dict[str, Any]]) -> str:
        patch_objs = [CodePatch.model_validate(p) for p in patches]
        res = build_unified_diff_patch(patch_objs)
        return res.model_dump_json(indent=2)

    # 7. record_review_comments
    @mcp.tool(
        annotations=MUTATING_ANNOTATIONS,
        description=(
            "Records code review comments and findings into the configured external SQLite "
            "review database (when UFS_PR_REVIEW_DB_PATH is set and writable) and always writes "
            "a pending-only review_payload.json alongside review_file_path for gh api."
        ),
    )
    def record_review_comments(
        repo: str | None = None,
        pr_number: int | None = None,
        pr_url: str | None = None,
        comments: list[dict[str, Any]] | None = None,
        review_file_path: str | None = None,
        markdown_text: str | None = None,
        payload_output_path: str | None = None,
        diff_text: str | None = None,
        commit_id: str | None = None,
        source_tag: str = "agent-deep-dive",
        model_vendor: str | None = None,
        model_name: str | None = None,
        thinking_effort: str | None = None,
        haiku: str | None = None,
        overview: str | None = None,
        executive_summary: list[str] | str | None = None,
        submodule_ci_report: str | None = None,
        overwrite: bool = False,
    ) -> str:
        if pr_url:
            try:
                comp = parse_github_pr_url(pr_url)
                target_repo = comp.full_repo
                target_pr = comp.pr_number
            except ValueError as e:
                return json.dumps(
                    {"error": str(e), "message": "Invalid pr_url provided."}
                )
        elif repo and pr_number:
            target_repo = repo
            target_pr = pr_number
        else:
            return json.dumps(
                {
                    "error": "Missing target",
                    "message": "Must provide pr_url or both repo and pr_number.",
                }
            )

        parsed_comments: list[LocalReviewCommentInput] = []
        resolved_payload_path: Path | None = (
            Path(payload_output_path) if payload_output_path else None
        )

        if comments:
            for c in comments:
                parsed_comments.append(LocalReviewCommentInput.model_validate(c))

        extracted_model_attr: str | None = None
        extracted_haiku: str | None = None
        extracted_overview: str | None = None
        extracted_exec_summary: list[str] = []
        extracted_submodule_ci: str | None = None
        if review_file_path:
            fpath = Path(review_file_path)
            if fpath.exists():
                text = fpath.read_text(encoding="utf-8")
                parsed_comments.extend(parse_review_markdown_findings(text))
                extracted_model_attr = parse_review_model_attribution(text)
                extracted_haiku = parse_review_haiku(text)
                extracted_overview = parse_review_overview(text)
                extracted_exec_summary = parse_review_executive_summary(text)
                extracted_submodule_ci = parse_review_submodule_ci_status(text)
                if resolved_payload_path is None:
                    resolved_payload_path = fpath.parent / "review_payload.json"
            else:
                logger.warning(f"review_file_path does not exist: {review_file_path}")

        if markdown_text:
            parsed_comments.extend(parse_review_markdown_findings(markdown_text))
            if extracted_model_attr is None:
                extracted_model_attr = parse_review_model_attribution(markdown_text)
            if extracted_haiku is None:
                extracted_haiku = parse_review_haiku(markdown_text)
            if extracted_overview is None:
                extracted_overview = parse_review_overview(markdown_text)
            if not extracted_exec_summary:
                extracted_exec_summary = parse_review_executive_summary(markdown_text)
            if extracted_submodule_ci is None:
                extracted_submodule_ci = parse_review_submodule_ci_status(markdown_text)

        if not parsed_comments:
            return json.dumps(
                {
                    "error": "No findings found",
                    "message": "No comments provided and no findings could be parsed from markdown.",
                }
            )

        effective_vendor = model_vendor
        effective_model_input = model_name
        if not effective_vendor and not effective_model_input and extracted_model_attr:
            effective_model_input = extracted_model_attr
        try:
            effective_model = validate_model_name(effective_model_input)
        except ValueError as e:
            return json.dumps(
                {
                    "error": "Invalid model_name",
                    "message": str(e),
                },
                indent=2,
            )

        if db is not None and not db.read_only:
            inserted, updated, summaries = db.record_local_review_comments(
                repo_name=target_repo,
                pr_number=target_pr,
                comments=parsed_comments,
            )
            db_enabled = True
            db_path_str: str | None = str(db.db_path)
        else:
            inserted = 0
            updated = 0
            summaries = []
            db_enabled = False
            db_path_str = str(db.db_path) if db is not None else None
            logger.info(
                "Skipping SQLite persistence for %s#%s (%s); continuing with review_payload.json generation.",
                target_repo,
                target_pr,
                "read-only database" if db is not None else "DB-less mode",
            )

        written_payload_str: str | None = None
        written_body_str: str | None = None
        if resolved_payload_path is not None:
            resolved_payload_path.parent.mkdir(parents=True, exist_ok=True)
            if diff_text is None and target_repo and target_pr:
                try:
                    token = resolve_github_token(settings.github_token)
                    client = GitHubClient(token=token)
                    try:
                        diff_text = client.get_pr_diff(target_repo, target_pr)
                    finally:
                        client.close()
                except Exception as exc:
                    logger.warning(
                        "Could not auto-fetch PR diff for hunk validation: %s", exc
                    )
                    try:
                        gh_res = subprocess.run(
                            ["gh", "pr", "diff", str(target_pr), "--repo", target_repo],
                            capture_output=True,
                            text=True,
                            check=False,
                            timeout=10,
                        )
                        if gh_res.returncode == 0 and gh_res.stdout:
                            diff_text = gh_res.stdout
                    except Exception:
                        pass

            effective_haiku = haiku if haiku is not None else extracted_haiku
            effective_overview = (
                overview if overview is not None else extracted_overview
            )
            effective_exec_summary = (
                executive_summary
                if executive_summary is not None
                else extracted_exec_summary
            )
            effective_submodule_ci = (
                submodule_ci_report
                if submodule_ci_report is not None
                else extracted_submodule_ci
            )

            pending_payload = build_pending_review_payload(
                comments=parsed_comments,
                diff_text=diff_text,
                commit_id=commit_id,
                model_vendor=effective_vendor,
                model_name=effective_model,
                thinking_effort=thinking_effort,
                haiku=effective_haiku,
                overview=effective_overview,
                executive_summary=effective_exec_summary,
                submodule_ci_report=effective_submodule_ci,
            )
            resolved_body_path = resolved_payload_path.with_name(
                f"{resolved_payload_path.stem}_body.md"
            )
            if not overwrite:
                existing_paths = [
                    str(p.resolve())
                    for p in (resolved_payload_path, resolved_body_path)
                    if p.exists()
                ]
                if existing_paths:
                    return json.dumps(
                        {
                            "error": "Refusing to overwrite existing review artifact(s)",
                            "existing_paths": existing_paths,
                            "message": (
                                "Use a dedicated per-cycle subdirectory (e.g. YYYYMMDD-HHMM-r2/) "
                                "or pass overwrite=True explicitly."
                            ),
                        },
                        indent=2,
                    )
            if pending_payload.body:
                resolved_body_path.write_text(
                    pending_payload.body.rstrip() + "\n", encoding="utf-8"
                )
                written_body_str = str(resolved_body_path.resolve())
            json_only_payload = pending_payload.model_copy(update={"body": None})
            resolved_payload_path.write_text(
                json_only_payload.to_gh_api_json() + "\n", encoding="utf-8"
            )
            written_payload_str = str(resolved_payload_path.resolve())

        response = RecordReviewCommentsResponse(
            repo=target_repo,
            pr_number=target_pr,
            total_received=len(parsed_comments),
            inserted_count=inserted,
            updated_count=updated,
            db_path=db_path_str,
            database_enabled=db_enabled,
            review_payload_path=written_payload_str,
            review_body_path=written_body_str,
            recorded_comments=summaries,
        )
        return response.model_dump_json(indent=2)

    @mcp.tool(annotations=MUTATING_ANNOTATIONS)
    def resolve_pr_stack(
        pr_url: str,
        max_depth: int = 5,
        output_dir: str | None = None,
        overwrite: bool = False,
    ) -> str:
        """Recursively discover updated git submodule PRs for a GitHub PR stack.

        Traverses updated gitlink entries up to ``max_depth`` (cycle-safe), resolves
        fork-pointed ``.gitmodules`` entries to canonical upstream repositories, matches
        associated PRs via PR-body links, commit-to-PRs API, and fork-branch fallback,
        and returns a structured ``StackManifest`` JSON payload. When ``output_dir`` is
        provided, also writes ``<output_dir>/stack_manifest.json`` for use with
        ``ufs-chem-pr-review-post``.
        """
        if max_depth < 1 or max_depth > 10:
            return json.dumps(
                {
                    "error": "Invalid max_depth",
                    "message": "max_depth must be between 1 and 10.",
                }
            )

        token = resolve_github_token(settings.github_token)
        if not token:
            return json.dumps(
                {
                    "error": "GitHub authentication required",
                    "message": (
                        "GitHub CLI ('gh') is not authenticated and no token was found. "
                        "Authenticate via 'gh auth login' or set UFS_PR_REVIEW_GITHUB_TOKEN / GITHUB_TOKEN."
                    ),
                }
            )

        out_path = Path(output_dir).expanduser() if output_dir else None
        if (
            out_path is not None
            and not overwrite
            and (out_path / "stack_manifest.json").exists()
        ):
            return json.dumps(
                {
                    "error": "Refusing to overwrite existing stack_manifest.json",
                    "existing_path": str((out_path / "stack_manifest.json").resolve()),
                    "message": (
                        "Use a dedicated per-cycle subdirectory (e.g. YYYYMMDD-HHMM-r2/) "
                        "or pass overwrite=True explicitly."
                    ),
                },
                indent=2,
            )
        client = GitHubClient(token=token)
        try:
            manifest = _resolve_pr_stack_impl(
                client=client,
                pr_url=pr_url,
                max_depth=max_depth,
                output_dir=out_path,
                overwrite=overwrite,
            )
            return manifest.model_dump_json(indent=2)
        except (ValueError, GitHubApiError) as exc:
            return json.dumps(
                {
                    "error": "Failed to resolve PR stack",
                    "pr_url": pr_url,
                    "message": str(exc),
                }
            )
        finally:
            client.close()

    # Resources
    @mcp.resource("ufs-chem://repositories")
    def get_repositories_resource() -> str:
        """JSON listing of all tracked UFS-Chem repositories."""
        if db is not None:
            repos = db.list_repositories()
        else:
            try:
                cfg = load_repositories_config(settings.config_file)
                repos = [
                    {
                        "name": r.name,
                        "url": r.url,
                        "default_branch": r.default_branch,
                        "last_synced_at": "",
                    }
                    for r in cfg.repositories
                    if r.enabled
                ]
            except FileNotFoundError:
                repos = []
        return json.dumps(repos, indent=2)

    @mcp.resource("ufs-chem://guidelines")
    def list_guidelines_resource() -> str:
        """JSON listing of all available guideline categories and their descriptions."""
        categories = [
            GuidelineResourceInfo(
                category="fortran",
                uri="ufs-chem://guidelines/fortran",
                description="OMD Fortran 2018+ standards (Flux Protocol): explicit typing, OpenMP default(none), pure compute kernels, fpm test verification.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="cpp",
                uri="ufs-chem://guidelines/cpp",
                description="OMD C++23 standards (Forge Protocol): strict RAII, std::mdspan Fortran layout, Kokkos abstractions, GTest verification.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="bash",
                uri="ufs-chem://guidelines/bash",
                description="OMD Bash standards: set -euo pipefail, Google style, EE2 J-Job hierarchy, no background processes.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="python",
                uri="ufs-chem://guidelines/python",
                description="OMD Python standards (Aero Protocol): Pangeo stack, lazy Dask execution, typed APIs, dual-backend NumPy/Dask verification.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="ee2",
                uri="ufs-chem://guidelines/ee2",
                description="NCO HPC Environment Equivalence (EE2): standard operational paths ($DATA, $COMROOT), standard fatal error prefixes.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="hpc-libraries",
                uri="ufs-chem://guidelines/hpc-libraries",
                description="HPC scientific libraries: ESMF return code checking, ParallelIO (PIO), NetCDF-4 collective I/O, Zarr cloud data.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="code-review-generic",
                uri="ufs-chem://guidelines/code-review-generic",
                description="OMD comprehensive scientific and HPC code review instructions covering C, C++, Fortran, Python, and Bash.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="makefile",
                uri="ufs-chem://guidelines/makefile",
                description="OMD GNU Make guidelines: target hygiene, order-only prerequisites, auto-dependencies, and no recursive make.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="cmake",
                uri="ufs-chem://guidelines/cmake",
                description="OMD CMake, ecbuild, and CTest HPC guidelines: target-based usage requirements, Fortran module isolation, compiler flag hygiene, and anti-pattern test gating.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="ee2-review-gate",
                uri="ufs-chem://guidelines/ee2-review-gate",
                description="NCO EE2 20-item review gate and portability routing ([portable] vs [WCOSS]) for operational vs research code.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="github-actions",
                uri="ufs-chem://guidelines/github-actions",
                description="GitHub Actions 3-pillar security and efficiency guidelines: script injection prevention, SHA pinning, least-privilege permissions, and caching.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="rdhpcs-hpc",
                uri="ufs-chem://guidelines/rdhpcs-hpc",
                description="NOAA RDHPCS HPC workload manager (Slurm/PBS) guidelines: resource allocation consistency, QOS tiers, /home execution restrictions, and module purging.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="chemistry_physics",
                uri="ufs-chem://guidelines/chemistry_physics",
                description="Chemistry & Physics guidelines: molecular weights, molar-to-mass mixing ratios, mass conservation.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="esmf_nuopc",
                uri="ufs-chem://guidelines/esmf_nuopc",
                description="ESMF & NUOPC Cap guidelines: ESMF_StateGet error checking, field realization, clock coordination.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
            GuidelineResourceInfo(
                category="ponytail",
                uri="ufs-chem://guidelines/ponytail",
                description="Ponytail over-engineering guidelines: dead code elimination, native constructs, YAGNI, shrinking code footprint.",
                upstream_source="NOAA-EMC/omd-skills",
            ),
        ]
        return json.dumps([c.model_dump(mode="json") for c in categories], indent=2)

    @mcp.resource("ufs-chem://guidelines/{category}")
    def get_guidelines_resource(category: str) -> str:
        """Markdown guidelines and common reviewer pitfalls for specific review categories."""
        guidelines_dir = Path(__file__).parent / "resources" / "guidelines"
        file_map = {
            "fortran": "fortran.instructions.md",
            "cpp": "cpp.instructions.md",
            "c++": "cpp.instructions.md",
            "bash": "bash.instructions.md",
            "shell": "bash.instructions.md",
            "python": "python.instructions.md",
            "ee2": "ee2-standards.md",
            "hpc-libraries": "hpc-libraries.md",
            "hpc_libraries": "hpc-libraries.md",
            "code-review-generic": "code-review-generic.instructions.md",
            "code_review_generic": "code-review-generic.instructions.md",
            "code-review": "code-review-generic.instructions.md",
            "makefile": "makefile.instructions.md",
            "make": "makefile.instructions.md",
            "cmake": "cmake.instructions.md",
            "ecbuild": "cmake.instructions.md",
            "ctest": "cmake.instructions.md",
            "ee2-review-gate": "ee2-review-gate.md",
            "ee2_review_gate": "ee2-review-gate.md",
            "ee2-gate": "ee2-review-gate.md",
            "github-actions": "github-actions.md",
            "github_actions": "github-actions.md",
            "gha": "github-actions.md",
            "rdhpcs-hpc": "rdhpcs-hpc.md",
            "rdhpcs_hpc": "rdhpcs-hpc.md",
            "hpc": "rdhpcs-hpc.md",
            "slurm": "rdhpcs-hpc.md",
            "pbs": "rdhpcs-hpc.md",
        }
        normalized = category.lower().strip()
        if normalized in file_map:
            doc_file = guidelines_dir / file_map[normalized]
            if doc_file.is_file():
                return doc_file.read_text(encoding="utf-8")

        guidelines = {
            "chemistry_physics": (
                "# Chemistry & Physics Review Guidelines\n\n"
                "- Check mixing ratio normalization: ppm/ppb requires conversion by molecular weight ratio (M_spec / M_air).\n"
                "- Verify mass conservation across photolysis and reaction kinetics.\n"
                "- Ensure standard temperature and pressure (STP) versus ambient pressure state corrections."
            ),
            "esmf_nuopc": (
                "# ESMF & NUOPC Cap Guidelines\n\n"
                "- Check that ESMF_StateGet return code (rc) is checked with ESMF_LogFoundError.\n"
                "- Ensure all advertised fields are realized before state coupling.\n"
                "- Verify clock and timestep coordination."
            ),
            "ponytail": (
                "# Ponytail Over-engineering Guidelines\n\n"
                "- Delete dead code and commented-out snippets.\n"
                "- Favor stdlib / native over unnecessary third-party packages or custom reimplementations.\n"
                "- Collapse scalar loops into modern array syntax where appropriate."
            ),
        }
        return guidelines.get(
            category,
            f"# Guidelines for {category}\n\nNo specific guidelines registered.",
        )

    # Prompts
    @mcp.prompt()
    def review_pr(
        repo: str,
        pr_number: str,
        output_format: str = "markdown",
        review_mode: str = "summary_and_inline",
    ) -> str:
        return (
            f"Please conduct an in-depth code review for {repo} PR #{pr_number}.\n"
            f"1. Call `evaluate_pr(repo='{repo}', pr_number={pr_number}, output_format='{output_format}', review_mode='{review_mode}')`.\n"
            "2. Audit for over-engineering (ponytail findings: delete, stdlib, native, yagni, shrink).\n"
            "3. Verify atmospheric chemistry physical unit consistency, molecular weights, and ESMF return checks.\n"
            "4. Verify NOAA OMD coding standards (Flux Fortran, Forge C++, Aero Python) and NCO EE2 operational requirements.\n"
            "5. Provide the critical review summary and format inline suggestions using ```suggestion blocks or patch hunks so the user can immediately apply them."
        )

    return mcp


def main() -> None:
    """Entry point for running the MCP server over STDIO."""
    server = create_mcp_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
