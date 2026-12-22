"""Pydantic schemas and parsers for recording local review comments and managing reconciliation."""

import hashlib
import html
import re
import subprocess
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ufs_chem_pr_review_mcp.models.common import ReviewCategory, SupportedLanguage
from ufs_chem_pr_review_mcp.models.github import (
    GitHubInlineComment,
    GitHubReviewPayload,
)

# Maximum number of lines highlighted by a GitHub multi-line inline comment
# when the comment does not include a 1-click ``suggestion`` block.
MAX_INLINE_SELECTION_LINES = 10

_SUGGESTION_FENCE_RE = re.compile(r"(?im)^[ \t]*`{3,}[ \t]*suggestion\b[^\n]*$")


class FindingSeverity(str, Enum):
    """Review finding severity levels matching review-pr skill standard."""

    P0_BLOCKER = "P0"
    P1_MAJOR = "P1"
    P2_MODERATE = "P2"
    P3_MINOR = "P3"

    @property
    def label(self) -> str:
        """Human-readable priority label."""
        labels = {
            FindingSeverity.P0_BLOCKER: "Blocker",
            FindingSeverity.P1_MAJOR: "Major",
            FindingSeverity.P2_MODERATE: "Moderate",
            FindingSeverity.P3_MINOR: "Minor",
        }
        return labels[self]

    @property
    def default_criticality(self) -> int:
        """Map severity level to database criticality integer (1 to 5)."""
        mapping = {
            FindingSeverity.P0_BLOCKER: 5,
            FindingSeverity.P1_MAJOR: 4,
            FindingSeverity.P2_MODERATE: 3,
            FindingSeverity.P3_MINOR: 1,
        }
        return mapping[self]


class LocalReviewCommentInput(BaseModel):
    """Input payload for a single review comment synthesized by the deep-dive review assistant."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str = Field(
        description="Relative file path within the repository where the finding applies"
    )
    line: int | None = Field(
        default=None,
        ge=1,
        description="Line number in the new code (None for top-level or file-level comment)",
    )
    start_line: int | None = Field(
        default=None,
        ge=1,
        description="Starting line number for multi-line comment ranges",
    )
    body: str = Field(
        description="Markdown text of the review comment explaining the issue, rationale, and recommendation"
    )
    summary: str | None = Field(
        default=None,
        description="Optional human-friendly 1-3 sentence summary rendered above the collapsible Detail block in GitHub inline comments",
    )
    category: ReviewCategory = Field(
        default=ReviewCategory.CORRECTNESS,
        description="Review taxonomy category (e.g. physics_chemistry, over_engineering, style_standards, performance)",
    )
    severity: FindingSeverity = Field(
        default=FindingSeverity.P2_MODERATE,
        description="Prioritized severity ranking: P0 (Blocker), P1 (Major), P2 (Moderate/Ponytail), P3 (Nit)",
    )
    criticality: int | None = Field(
        default=None,
        ge=1,
        le=5,
        description="Explicit criticality (1-5). If None, inferred automatically from severity tier",
    )
    language: SupportedLanguage = Field(
        default=SupportedLanguage.UNKNOWN,
        description="Programming language of the target file (Fortran, C++, Python, Bash, etc.)",
    )
    diff_hunk: str | None = Field(
        default=None,
        description="Relevant unified diff hunk context associated with this comment",
    )
    suggested_change: str | None = Field(
        default=None,
        description="Exact replacement code snippet suitable for a GitHub suggestion block",
    )
    author_login: str = Field(
        default="antigravity-review",
        description="Author attribution for the comment (e.g. 'antigravity-review', 'user')",
    )

    def resolved_criticality(self) -> int:
        """Return explicit criticality or fall back to severity mapping."""
        return (
            self.criticality
            if self.criticality is not None
            else self.severity.default_criticality
        )


class RecordReviewCommentsInput(BaseModel):
    """Input payload for record_review_comments MCP tool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str | None = Field(
        default=None,
        description="Target repository in owner/repo format, e.g. 'ufs-community/CATChem'",
    )
    pr_number: int | None = Field(
        default=None,
        ge=1,
        description="Pull request number",
    )
    pr_url: str | None = Field(
        default=None,
        description="Full GitHub PR URL (e.g. 'https://github.com/ufs-community/CATChem/pull/123')",
    )
    comments: list[LocalReviewCommentInput] = Field(
        default_factory=list,
        description="List of structured review comments to insert",
    )
    review_file_path: str | None = Field(
        default=None,
        description="Path to a markdown review report file from which findings will be extracted automatically",
    )
    markdown_text: str | None = Field(
        default=None,
        description="Raw markdown review report content from which findings will be extracted automatically",
    )
    payload_output_path: str | None = Field(
        default=None,
        description="Optional file path where the pending-only review_payload.json for gh api will be written",
    )
    source_tag: str = Field(
        default="agent-deep-dive",
        description="Source identifier tag indicating review provenance",
    )

    @model_validator(mode="after")
    def validate_inputs(self) -> "RecordReviewCommentsInput":
        if not self.pr_url and not (self.repo and self.pr_number):
            raise ValueError("Must provide either pr_url or both repo and pr_number.")
        if not self.comments and not self.review_file_path and not self.markdown_text:
            raise ValueError(
                "Must provide at least one of: comments, review_file_path, or markdown_text."
            )
        return self


class RecordedCommentSummary(BaseModel):
    """Summary of an individual comment recorded in the database."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    comment_node_id: str = Field(description="Deterministic synthetic node ID")
    path: str = Field(description="File path of the finding")
    line: int | None = Field(default=None, description="Line number of the finding")
    category: ReviewCategory = Field(description="Assigned category")
    severity: FindingSeverity = Field(
        description="Assigned severity tier (P0, P1, P2, P3)"
    )
    priority_label: str = Field(
        description="Human-readable priority label: Blocker, Major, Moderate, Minor"
    )
    criticality: int = Field(description="Assigned criticality score (1-5)")
    status: str = Field(description="'inserted' or 'updated'")


class RecordReviewCommentsResponse(BaseModel):
    """Output confirmation payload from record_review_comments tool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(description="Target repository evaluated")
    pr_number: int = Field(description="Target PR number")
    total_received: int = Field(
        description="Total candidate findings parsed or received"
    )
    inserted_count: int = Field(
        description="Number of new comments inserted into database"
    )
    updated_count: int = Field(
        description="Number of existing comments updated in place"
    )
    db_path: str | None = Field(
        default=None,
        description="Absolute path to the SQLite review database, or None in DB-less mode",
    )
    database_enabled: bool = Field(
        default=True,
        description="Whether findings were persisted to an external SQLite database",
    )
    review_payload_path: str | None = Field(
        default=None,
        description="Absolute path to the generated pending-only review_payload.json file for gh api",
    )
    review_body_path: str | None = Field(
        default=None,
        description="Absolute path to the generated Markdown file containing the review body for copy-paste submission",
    )
    recorded_comments: list[RecordedCommentSummary] = Field(
        default_factory=list,
        description="List of recorded comments and their synthetic node IDs",
    )


class ReconciliationStats(BaseModel):
    """Statistics summarizing reconciliation between local synthetic comments and incoming GitHub comments."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(description="Repository reconciled")
    pr_number: int = Field(description="PR number reconciled")
    local_comments_found: int = Field(
        description="Total local synthetic comments present before sync"
    )
    reconciled_count: int = Field(
        description="Count of local synthetic comments superseded by official GitHub comments"
    )
    retained_local_count: int = Field(
        description="Count of local comments retained (unposted on GitHub)"
    )


def generate_synthetic_node_id(
    repo_name: str,
    pr_number: int,
    path: str,
    line: int | None,
    category: str,
    body: str,
) -> str:
    """Generate a deterministic synthetic comment_node_id for a local review finding.

    Format: local-review:{repo}#{pr_number}:{path}:{line}:{fingerprint}
    where fingerprint is a 12-character SHA-256 hex digest of category and body.
    """
    norm_path = path.strip().replace("\\", "/")
    norm_line = str(line) if line is not None else "0"
    content_key = f"{category}:{body.strip()}".encode("utf-8")
    fingerprint = hashlib.sha256(content_key).hexdigest()[:12]
    return f"local-review:{repo_name}#{pr_number}:{norm_path}:{norm_line}:{fingerprint}"


def parse_review_markdown_findings(
    markdown_text: str,
) -> list[LocalReviewCommentInput]:
    """Parse prioritized findings and suggestions from a review-pr markdown report.

    Extracts:
    - Section 5 items: ### [P0] Title, Location, Problem, Rationale, ```suggestion``` blocks.
    - Categorizes severity, maps file path, extracts line numbers, and builds structured comments.
    """
    from ufs_chem_pr_review_mcp.ingest.classifier import detect_language

    comments: list[LocalReviewCommentInput] = []

    pattern = re.compile(
        r"###\s*`?\[(P[0-3])\]`?\s*([^\n]+)\n"
        r"(?:.*?- \*\*Location\*\*:\s*\[?`?([^:`\n\]]+)(?::|#L)?(\d+)?(?:-L?(\d+))?`?\]?[^\n]*\n)?"
        r"(.*?)(?=(?:\n###\s*`?\[P[0-3]\]`?|\n##\s|\Z))",
        re.DOTALL,
    )
    post_loc_pattern = re.compile(
        r"- \*\*Recommended Post Location\*\*:\s*[^\n]*?(?::|#L|lines?\s+`?)(\d+)(?:-L?(\d+))?",
        re.IGNORECASE,
    )

    for m in pattern.finditer(markdown_text):
        sev_str, title, raw_path, raw_line, raw_end_line, content = m.groups()
        severity = FindingSeverity(sev_str)
        path = (
            raw_path.strip().strip("`").replace("file://", "").split("#")[0].strip()
            if raw_path
            else "unknown"
        )
        # Strip leading slashes if file:/// was used without relative path prefix
        if path.startswith("/"):
            path = path.lstrip("/")

        first_line = int(raw_line) if raw_line else None
        end_line = int(raw_end_line) if raw_end_line else None

        post_match = post_loc_pattern.search(content)
        if post_match:
            first_line = int(post_match.group(1))
            end_line = int(post_match.group(2)) if post_match.group(2) else None

        if first_line is not None and end_line is not None and end_line > first_line:
            start_line: int | None = first_line
            line: int | None = end_line
        else:
            start_line = None
            line = first_line

        summary_match = re.search(
            r"^\s*-\s*\*\*Summary\*\*:\s*(.+?)(?=\n\s*(?:-\s*\*\*|\*\*|```|\n)|\Z)",
            content,
            flags=re.MULTILINE | re.DOTALL | re.IGNORECASE,
        )
        summary = (
            re.sub(r"\s+", " ", summary_match.group(1)).strip()
            if summary_match
            else None
        )

        tag_match = re.search(
            r"^\s*-\s*\*\*Tag\*\*:\s*`?\[?([^\]`\n|]+)\]?`?",
            content,
            flags=re.MULTILINE | re.IGNORECASE,
        )
        extracted_tag = tag_match.group(1).strip() if tag_match else None

        cleaned_content = re.sub(
            r"^\s*-\s*\*\*Summary\*\*:\s*.+?(?=\n\s*(?:-\s*\*\*|\*\*|```|\n)|\Z)\n?",
            "",
            content,
            flags=re.MULTILINE | re.DOTALL | re.IGNORECASE,
        )
        cleaned_content = re.sub(
            r"^\s*- \*\*(?:Recommended Post Location|Tag)\*\*:[^\n]*\n?",
            "",
            cleaned_content,
            flags=re.MULTILINE,
        )
        cleaned_content = re.sub(r"\n+---\s*\Z", "", cleaned_content).strip()

        sugg_match = re.search(
            r"(`{3,})suggestion\n(.*?)\n\1", cleaned_content, re.DOTALL
        )
        suggested_change = sugg_match.group(2) if sugg_match else None

        category = _infer_finding_category(
            title, cleaned_content, tag=extracted_tag, path=path
        )
        lang = detect_language(path)

        body = f"**[{severity.value} - {severity.label}] {title.strip()}**\n\n{cleaned_content}"
        comments.append(
            LocalReviewCommentInput(
                path=path,
                line=line,
                start_line=start_line,
                body=body,
                summary=summary,
                category=category,
                severity=severity,
                language=lang,
                suggested_change=suggested_change,
                author_login="antigravity-review",
            )
        )

    return comments


def parse_diff_right_ranges(diff_text: str) -> dict[str, list[tuple[int, int]]]:
    """Extract valid right-side (new file) line ranges per file from a unified diff."""
    ranges: dict[str, list[tuple[int, int]]] = {}
    current_file: str | None = None
    hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("+++ b/"):
            current_file = raw_line[6:].strip()
            ranges.setdefault(current_file, [])
        elif raw_line.startswith("@@ ") and current_file:
            hm = hunk_re.match(raw_line)
            if hm:
                start = int(hm.group(1))
                count = int(hm.group(2)) if hm.group(2) is not None else 1
                if count > 0:
                    ranges[current_file].append((start, start + count - 1))

    return ranges


def _range_in_hunks(
    start_line: int, end_line: int, hunks: list[tuple[int, int]]
) -> bool:
    """Return True if [start_line, end_line] lies inside at least one diff hunk."""
    return any(h_start <= start_line and end_line <= h_end for h_start, h_end in hunks)


def _first_diff_anchor(
    diff_ranges: dict[str, list[tuple[int, int]]],
) -> tuple[str, int] | None:
    """Return ``(path, first_right_line)`` for the first diff file with at least one right-side hunk."""
    for path, hunks in diff_ranges.items():
        if hunks:
            return (path, hunks[0][0])
    return None


_SUGGESTION_BLOCK_RE = re.compile(
    r"(?m)^([ \t]*(`{3,})suggestion\b[^\n]*\n.*?\n[ \t]*\2)[ \t]*$",
    re.DOTALL,
)


def _normalize_comment_summary(summary: str | None, max_sentences: int = 3) -> str:
    """Normalize a friendly inline comment summary to at most ``max_sentences`` sentences."""
    if not summary:
        return ""
    text = re.sub(r"\s+", " ", summary).strip()
    if text.startswith(("- ", "* ")):
        text = text[2:].strip()
    if not text:
        return ""

    # Split into at most max_sentences while ignoring punctuation inside backticks.
    in_code = False
    sentence_ends: list[int] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "`":
            in_code = not in_code
        elif not in_code and ch in ".!?":
            next_i = i + 1
            while next_i < n and text[next_i] in "\"')]}":
                next_i += 1
            if next_i == n or text[next_i].isspace():
                sentence_ends.append(next_i)
                if len(sentence_ends) == max_sentences:
                    return text[:next_i].strip()
        i += 1
    return text


def _format_friendly_inline_body(
    comment: LocalReviewCommentInput, rendered_text: str
) -> str:
    """Render a friendly 1-3 sentence summary above a collapsed Detail block when summary is set.

    Any GitHub ``suggestion`` fenced blocks are kept outside ``<details>`` so the
    one-click Commit suggestion button remains immediately accessible.
    """
    clean_summary = _normalize_comment_summary(comment.summary, max_sentences=3)
    if not clean_summary or "<summary><b>Detail</b></summary>" in rendered_text:
        return rendered_text

    badge = f"**[{comment.severity.value} - {comment.severity.label}]**"
    if re.match(
        rf"^\*\*\[{re.escape(comment.severity.value)}\b",
        clean_summary,
    ):
        header_summary = clean_summary
    else:
        header_summary = f"{badge} {clean_summary}"

    suggestion_blocks: list[str] = []

    def _extract_suggestion(match: re.Match[str]) -> str:
        suggestion_blocks.append(match.group(1).strip())
        return ""

    detail_body = _SUGGESTION_BLOCK_RE.sub(_extract_suggestion, rendered_text)
    detail_body = re.sub(r"\n{3,}", "\n\n", detail_body).strip()

    parts = [header_summary]
    if detail_body:
        parts.append(
            "<details>\n"
            "<summary><b>Detail</b></summary>\n\n"
            f"{detail_body}\n\n"
            "</details>"
        )
    parts.extend(suggestion_blocks)
    return "\n\n".join(parts)


def _demote_suggestion_fences(text: str) -> str:
    """Convert GitHub ``suggestion`` code fences to plain fences so relocated comments never patch line 1."""
    return re.sub(r"(?im)^([ \t]*`{3,})[ \t]*suggestion\b[^\n]*$", r"\1", text)


def _format_out_of_diff_note(loc_label: str, rendered_text: str) -> str:
    """Format an out-of-diff finding with a visible title and collapsible details block."""
    parts = rendered_text.split("\n\n", 1)
    first_line = parts[0].strip()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if re.match(r"^\*\*\[P\d+\b", first_line) and rest:
        heading = html.escape(first_line.strip("* ").strip())
        heading_html = re.sub(r"`([^`]+)`", r"<code>\1</code>", heading)
        loc_html = f"<code>{html.escape(loc_label)}</code>"
        return (
            "<details>\n"
            f"<summary><b>{heading_html}</b> ({loc_html})</summary>\n\n"
            f"**Location:** `{loc_label}`\n\n"
            f"{rest}\n\n"
            "</details>"
        )
    summary_label = (
        "<b>General</b>"
        if loc_label == "General"
        else f"<b><code>{html.escape(loc_label)}</code></b>"
    )
    return (
        "<details>\n"
        f"<summary>{summary_label}</summary>\n\n"
        f"{rendered_text}\n\n"
        "</details>"
    )


def get_mcp_server_commit_hash() -> str:
    """Return the git commit hash of the ufs-chem-pr-review-mcp repository."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parents[3],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return "unknown"


_MODEL_VENDOR_RE = re.compile(
    r"^\s*-\s*\*\*(?:SI|AI)\s+Model\s*(?:&|and)\s*Vendor\*\*\s*:\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)


_THINKING_EFFORT_SUFFIX_RE = re.compile(
    r"\(\s*thinking\s+effort\s*:[^)]*\)",
    re.IGNORECASE,
)

_VENDOR_PREFIXES: tuple[str, ...] = (
    "google deepmind ",
    "github ",
    "anthropic ",
    "google ",
    "openai ",
    "meta ",
    "xai ",
)

_GENERIC_MODEL_NAMES: frozenset[str] = frozenset(
    {
        "ai",
        "anthropic",
        "chatgpt",
        "claude",
        "copilot",
        "deepseek",
        "gemini",
        "google",
        "google deepmind",
        "gpt",
        "grok",
        "llama",
        "llm",
        "meta",
        "mistral",
        "n/a",
        "openai",
        "qwen",
        "tbd",
        "unknown",
        "xai",
    }
)


def validate_model_name(model_name: str | None) -> str:
    """Validate that model_name is non-empty and specifies a concrete model version/variant.

    Rejects ``None``, blank strings, bare model family names (e.g. ``'Gemini'``,
    ``'Claude'``, ``'GPT'``), vendor-prefixed bare family names (e.g.
    ``'Google Gemini'``, ``'Google / Gemini (Thinking Effort: Medium)'``), and
    placeholders (e.g. ``'Unknown'``, ``'TBD'``).
    """
    if model_name is None or not model_name.strip():
        raise ValueError(
            "model_name is required and cannot be empty. "
            "Specify the exact model version or variant (e.g. 'Gemini 2.5 Pro', "
            "'Gemini 4 Neon', 'Claude Opus 4.6', 'GPT-5.4')."
        )
    raw = model_name.strip()

    cleaned = _THINKING_EFFORT_SUFFIX_RE.sub("", raw).strip()
    if "/" in cleaned:
        segments = [seg.strip() for seg in cleaned.split("/") if seg.strip()]
        candidate = segments[-1] if segments else ""
    else:
        candidate = cleaned

    normalized = " ".join(candidate.lower().split())
    for prefix in _VENDOR_PREFIXES:
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix) :].strip()
            break

    if not normalized or normalized in _GENERIC_MODEL_NAMES:
        raise ValueError(
            f"model_name '{raw}' is too generic (bare model family or placeholder). "
            "Specify the exact model version or variant (e.g. 'Gemini 2.5 Pro', "
            "'Gemini 4 Neon', 'Claude Opus 4.6', 'GPT-5.4')."
        )
    return raw


def parse_review_model_attribution(markdown_text: str) -> str | None:
    """Extract the 'SI Model & Vendor' (or legacy 'AI Model & Vendor') attribution string from review markdown if present."""
    match = _MODEL_VENDOR_RE.search(markdown_text)
    if match:
        val = match.group(1).strip()
        if val:
            return val
    return None


_EXEC_SUMMARY_SECTION_RE = re.compile(
    r"^##\s+1\.\s+Executive\s+Summary.*?\n(.*?)(?=^##\s+\d+\.|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)

_OVERVIEW_SECTION_RE = re.compile(
    r"^#{3,4}\s+Overview\b[^\n]*\n(.*?)(?=^#{2,4}\s|^\s*[-*]\s+\*\*|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)

_HAIKU_SECTION_RE = re.compile(
    r"^#{3,4}\s+Haiku\b[^\n]*\n(.*?)(?=^#{2,4}\s|^\s*[-*]\s+\*\*|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)


def _normalize_haiku(haiku: str | None) -> str | None:
    """Normalize a PR-inspired haiku into a clean multi-line italic blockquote."""
    if not haiku:
        return None
    cleaned = re.sub(
        r"^#{3,4}\s+Haiku\b[^\n]*\n+",
        "",
        haiku.strip(),
        flags=re.IGNORECASE,
    ).strip()
    lines: list[str] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(">"):
            line = line.lstrip(">").strip()
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        if len(line) >= 2 and (
            (line.startswith("*") and line.endswith("*"))
            or (line.startswith("_") and line.endswith("_"))
        ):
            line = line[1:-1].strip()
        if line:
            lines.append(line)
    if not lines:
        return None
    return "\n".join(f"> *{line}*" for line in lines)


def parse_review_haiku(markdown_text: str) -> str | None:
    """Extract the '### Haiku' stanza from Section 1 of a review markdown document."""
    sec_match = _EXEC_SUMMARY_SECTION_RE.search(markdown_text)
    if not sec_match:
        return None
    haiku_match = _HAIKU_SECTION_RE.search(sec_match.group(1))
    if not haiku_match:
        return None
    return _normalize_haiku(haiku_match.group(1))


def _normalize_overview(overview: str | None) -> str | None:
    """Normalize an overview paragraph, stripping any accidental heading or bullet prefix."""
    if not overview:
        return None
    cleaned = re.sub(
        r"^#{3,4}\s+Overview\b[^\n]*\n+",
        "",
        overview.strip(),
        flags=re.IGNORECASE,
    ).strip()
    if cleaned.startswith(("- ", "* ")):
        cleaned = cleaned[2:].strip()
    cleaned = re.sub(
        r"^\*\*Overview\*\*:?\s*", "", cleaned, flags=re.IGNORECASE
    ).strip()
    return cleaned or None


def parse_review_overview(markdown_text: str) -> str | None:
    """Extract the '### Overview' prose paragraph from Section 1 of a review markdown document."""
    sec_match = _EXEC_SUMMARY_SECTION_RE.search(markdown_text)
    if not sec_match:
        return None
    ov_match = _OVERVIEW_SECTION_RE.search(sec_match.group(1))
    if not ov_match:
        return None
    return _normalize_overview(ov_match.group(1))


def parse_review_executive_summary(
    markdown_text: str, max_bullets: int = 5
) -> list[str]:
    """Extract up to ``max_bullets`` executive summary bullets from Section 1 of a review markdown document."""
    match = _EXEC_SUMMARY_SECTION_RE.search(markdown_text)
    if not match:
        return []

    section_body = match.group(1)
    bullets: list[str] = []
    skip_prefixes = (
        "**target repo",
        "**si model",
        "**ai model",
        "**change groups reviewed",
    )

    lines = section_body.splitlines()
    i = 0
    while i < len(lines):
        raw_line = lines[i]
        stripped = raw_line.strip()
        if raw_line.startswith("- ") or raw_line.startswith("* "):
            item_text = stripped[2:].strip()
            lower_item = item_text.lower()
            if any(lower_item.startswith(p) for p in skip_prefixes):
                i += 1
                while i < len(lines) and (
                    lines[i].startswith("  ") or lines[i].startswith("\t")
                ):
                    i += 1
                continue

            sub_items: list[str] = []
            i += 1
            while i < len(lines) and (
                lines[i].startswith("  ") or lines[i].startswith("\t")
            ):
                sub_s = lines[i].strip()
                if sub_s.startswith(("- ", "* ")):
                    sub_items.append(sub_s[2:].strip())
                elif sub_s:
                    sub_items.append(sub_s)
                i += 1

            if not item_text.endswith(":") and sub_items:
                combined = f"{item_text} {' '.join(sub_items)}"
                bullets.append(combined)
            elif item_text.endswith(":") and sub_items:
                combined = f"{item_text} {'; '.join(sub_items)}"
                bullets.append(combined)
            elif item_text:
                bullets.append(item_text)
        else:
            i += 1

    return bullets[:max_bullets]


_SUBMODULE_CI_SECTION_RE = re.compile(
    r"^###\s+Updated\s+Submodule\s+CI\s+Status\b[^\n]*\n(.*?)(?=^#{2,3}\s|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)


def parse_review_submodule_ci_status(markdown_text: str) -> str | None:
    """Extract the '### Updated Submodule CI Status' markdown block from a review report if non-empty."""
    match = _SUBMODULE_CI_SECTION_RE.search(markdown_text)
    if not match:
        return None
    body = match.group(1).strip()
    if not body:
        return None
    if "|" not in body and re.search(
        r"\b(?:no\s+(?:updated\s+)?submodules(?:\s+present(?:\s+or\s+updated)?)?|none)\b",
        body,
        re.IGNORECASE,
    ):
        return None
    return body


def _normalize_executive_summary_bullets(
    executive_summary: list[str] | str | None, max_bullets: int = 5
) -> list[str]:
    """Normalize caller-supplied executive summary items to at most ``max_bullets`` clean bullet strings."""
    if not executive_summary:
        return []
    raw_items: list[str]
    if isinstance(executive_summary, str):
        raw_items = [
            line.strip()
            for line in executive_summary.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
    else:
        raw_items = [
            str(item).strip() for item in executive_summary if str(item).strip()
        ]

    cleaned: list[str] = []
    for item in raw_items:
        if item.startswith(("- ", "* ")):
            item = item[2:].strip()
        if item:
            cleaned.append(item)
    return cleaned[:max_bullets]


def build_pending_review_payload(
    comments: list[LocalReviewCommentInput],
    diff_text: str | None = None,
    commit_id: str | None = None,
    mcp_commit_hash: str | None = None,
    model_vendor: str | None = None,
    *,
    model_name: str,
    thinking_effort: str | None = None,
    haiku: str | None = None,
    overview: str | None = None,
    executive_summary: list[str] | str | None = None,
    submodule_ci_report: str | None = None,
    max_selection_lines: int = MAX_INLINE_SELECTION_LINES,
) -> GitHubReviewPayload:
    """Build a pending-only GitHubReviewPayload (no event field) from review findings.

    If ``diff_text`` contains right-side diff hunks, file-level and out-of-diff
    findings are anchored to the first available right-side diff line of their
    modified file (or the first modified file in the PR diff for unmodified/PR-wide
    findings), aggregated into at most one collapsed-per-finding inline comment per
    anchor line. Only when no right-side diff hunks exist do they fall back to the
    top-level review summary body.
    """
    validated_model_name = validate_model_name(model_name)
    mcp_commit = mcp_commit_hash or get_mcp_server_commit_hash()
    commit_ref = (
        f"[{mcp_commit[:8]}](https://github.com/benkozi/ufs-chem-pr-review-mcp/commit/{mcp_commit})"
        if mcp_commit != "unknown"
        else "unknown"
    )
    inline_footer = (
        "\n\n---\n"
        f"*Note: this comment generated by [ufs-chem-pr-review-mcp](https://github.com/benkozi/ufs-chem-pr-review-mcp) @ {commit_ref}*"
    )
    diff_ranges = parse_diff_right_ranges(diff_text) if diff_text else {}
    fallback_anchor = _first_diff_anchor(diff_ranges)
    has_diff_filter = bool(diff_text and diff_text.strip())

    inline_comments: list[GitHubInlineComment] = []
    relocated_by_anchor: dict[tuple[str, int], list[tuple[str, bool]]] = {}
    out_of_diff_notes: list[str] = []

    def _record_relocated(path: str, loc_label: str, raw_rendered: str) -> None:
        sanitized = _demote_suggestion_fences(raw_rendered)
        formatted = _format_out_of_diff_note(loc_label, sanitized)
        if fallback_anchor is not None:
            file_hunks = diff_ranges.get(path, []) if path != "unknown" else []
            if file_hunks:
                anchor = (path, file_hunks[0][0])
                is_external = False
            else:
                anchor = fallback_anchor
                is_external = True
            relocated_by_anchor.setdefault(anchor, []).append((formatted, is_external))
        else:
            out_of_diff_notes.append(formatted)

    for c in comments:
        temp_comment = GitHubInlineComment(
            path=c.path,
            line=c.line or 1,
            body=c.body,
            suggested_change=c.suggested_change,
        )
        rendered_text = temp_comment.rendered_body()
        friendly_rendered = _format_friendly_inline_body(c, rendered_text)
        inline_body = (
            friendly_rendered
            if "ufs-chem-pr-review-mcp" in friendly_rendered
            else f"{friendly_rendered.rstrip()}{inline_footer}"
        )

        if c.line is None or c.path == "unknown":
            loc_label = c.path if c.path != "unknown" else "General"
            _record_relocated(c.path, loc_label, rendered_text)
            continue

        s_line = (
            c.start_line
            if (c.start_line is not None and c.start_line < c.line)
            else None
        )
        end_line = c.line
        has_suggestion = c.suggested_change is not None or bool(
            _SUGGESTION_FENCE_RE.search(rendered_text)
        )
        if (
            s_line is not None
            and not has_suggestion
            and max_selection_lines >= 1
            and (end_line - s_line + 1) > max_selection_lines
        ):
            end_line = s_line + max_selection_lines - 1
            if end_line == s_line:
                s_line = None

        if has_diff_filter:
            file_hunks = diff_ranges.get(c.path, [])
            eff_start = s_line if s_line is not None else end_line
            if _range_in_hunks(eff_start, end_line, file_hunks):
                inline_comments.append(
                    GitHubInlineComment(
                        path=c.path,
                        line=end_line,
                        side="RIGHT",
                        start_line=s_line,
                        start_side="RIGHT" if s_line is not None else None,
                        body=inline_body,
                    )
                )
            elif (
                not has_suggestion
                and s_line is not None
                and _range_in_hunks(s_line, s_line, file_hunks)
            ):
                inline_comments.append(
                    GitHubInlineComment(
                        path=c.path,
                        line=s_line,
                        side="RIGHT",
                        body=inline_body,
                    )
                )
            elif not has_suggestion and _range_in_hunks(c.line, c.line, file_hunks):
                inline_comments.append(
                    GitHubInlineComment(
                        path=c.path,
                        line=c.line,
                        side="RIGHT",
                        body=inline_body,
                    )
                )
            else:
                loc_str = (
                    f"{c.path}:{c.start_line}-{c.line}"
                    if (c.start_line is not None and c.start_line < c.line)
                    else f"{c.path}:{c.line}"
                )
                _record_relocated(c.path, loc_str, rendered_text)
        else:
            inline_comments.append(
                GitHubInlineComment(
                    path=c.path,
                    line=end_line,
                    side="RIGHT",
                    start_line=s_line,
                    start_side="RIGHT" if s_line is not None else None,
                    body=inline_body,
                )
            )

    for (anchor_path, anchor_line), entries in relocated_by_anchor.items():
        notes = [note for note, _ in entries]
        has_external = any(is_ext for _, is_ext in entries)
        if len(notes) > 1:
            header = (
                "**PR-Wide & Out-of-Diff Findings**"
                if has_external
                else "**File-Level & Out-of-Diff Findings**"
            )
            combined_body = f"{header}\n\n" + "\n\n".join(notes)
        else:
            combined_body = notes[0]
        relocated_body = (
            combined_body
            if "ufs-chem-pr-review-mcp" in combined_body
            else f"{combined_body.rstrip()}{inline_footer}"
        )
        inline_comments.append(
            GitHubInlineComment(
                path=anchor_path,
                line=anchor_line,
                side="RIGHT",
                body=relocated_body,
            )
        )

    if model_vendor and model_vendor.strip():
        base_model_attr = f"{model_vendor.strip()} / {validated_model_name}"
    else:
        base_model_attr = validated_model_name

    if (
        thinking_effort
        and thinking_effort.strip()
        and "thinking effort" not in base_model_attr.lower()
    ):
        base_model_attr = (
            f"{base_model_attr} (Thinking Effort: {thinking_effort.strip()})"
        )
    model_line = f"*SI Model & Vendor: {base_model_attr}*"

    provenance_line = (
        f"*Machine-generated comments by "
        f"[ufs-chem-pr-review-mcp](https://github.com/benkozi/ufs-chem-pr-review-mcp) @ {commit_ref}*"
    )
    pending_line = (
        f"*Pending code review ({len(inline_comments)} inline diff comment(s), "
        f"{len(out_of_diff_notes)} file/out-of-diff finding(s)).*"
    )
    header_lines = [provenance_line, model_line, pending_line]
    summary_parts = ["\n".join(header_lines)]
    clean_haiku = _normalize_haiku(haiku)
    if clean_haiku:
        summary_parts.append(clean_haiku)
    clean_overview = _normalize_overview(overview)
    exec_bullets = _normalize_executive_summary_bullets(
        executive_summary, max_bullets=5
    )
    if clean_overview or exec_bullets:
        exec_sections: list[str] = []
        if clean_overview:
            exec_sections.append(clean_overview)
        if exec_bullets:
            exec_sections.append("\n".join(f"- {b}" for b in exec_bullets))
        summary_parts.append(
            "<details>\n"
            "<summary><b>Overview</b></summary>\n\n"
            + "\n\n".join(exec_sections)
            + "\n\n</details>"
        )
    cleaned_sub = ""
    if submodule_ci_report and submodule_ci_report.strip():
        cleaned_sub = re.sub(
            r"^###\s+Updated\s+Submodule\s+CI\s+Status\b[^\n]*\n+",
            "",
            submodule_ci_report.strip(),
            flags=re.IGNORECASE,
        ).strip()
    if cleaned_sub:
        summary_parts.append(
            "<details>\n"
            "<summary><b>Updated Submodule CI Status</b></summary>\n\n"
            f"{cleaned_sub}\n\n"
            "</details>"
        )
    else:
        summary_parts.append(
            "<details>\n"
            "<summary><b>Updated Submodule CI Status</b> (No submodules present or updated)</summary>\n\n"
            "No submodules present or updated.\n\n"
            "</details>"
        )
    if out_of_diff_notes:
        summary_parts.append(
            "<details>\n"
            "<summary><b>File-Level &amp; Out-of-Diff Findings</b></summary>\n\n"
            + "\n\n---\n\n".join(out_of_diff_notes)
            + "\n\n</details>"
        )

    return GitHubReviewPayload(
        commit_id=commit_id,
        body="\n\n".join(summary_parts),
        comments=inline_comments,
    )


def _infer_finding_category(
    title: str,
    content: str,
    *,
    tag: str | None = None,
    path: str | None = None,
) -> ReviewCategory:
    """Infer ReviewCategory from explicit Tag metadata, structured header, or fallback keywords."""
    from ufs_chem_pr_review_mcp.ingest.classifier import (
        _classify_structured_header,
        classify_tag,
    )

    tag_cat = classify_tag(tag)
    if tag_cat is not None:
        return tag_cat

    header_cat = _classify_structured_header(content)
    if header_cat is not None:
        return header_cat

    combined = f"{title} {content}".lower()
    suffix = Path(path).suffix.lower() if path else ""
    non_physics_file = suffix in {
        ".py",
        ".md",
        ".markdown",
        ".yml",
        ".yaml",
        ".json",
        ".cmake",
        ".sh",
        ".bash",
    }

    if any(
        k in combined
        for k in [
            "chemistry",
            "molar",
            "mixing ratio",
            "reaction",
            "photolysis",
            "physics",
        ]
    ) or (not non_physics_file and "emission" in combined):
        return ReviewCategory.CHEMISTRY_PHYSICS
    if any(
        k in combined
        for k in [
            "esmf",
            "nuopc",
            "fieldbundle",
        ]
    ):
        return ReviewCategory.ESMF_NUOPC
    if any(
        k in combined
        for k in [
            "leak",
            "allocation",
            "stat=",
            "errmsg",
            "esmf_log",
            "crash",
            "segfault",
            "allocate",
            "uninitialized",
            "deadlock",
        ]
    ):
        return ReviewCategory.CORRECTNESS
    if any(
        k in combined
        for k in [
            "ponytail",
            "yagni",
            "dead code",
            "removable",
            "shrink",
            "delete",
            "wrapper",
        ]
    ):
        return ReviewCategory.OVERENGINEERING

    if any(
        k in combined
        for k in [
            "kind",
            "standard",
            "pure",
            "openmp",
            "raii",
            "formatting",
            "flang",
            "typo",
            "naming",
        ]
    ):
        return ReviewCategory.STYLE_DOCS
    return ReviewCategory.CORRECTNESS
