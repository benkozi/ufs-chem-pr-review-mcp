# Developer's Guide

Guide for contributing to, testing, and extending `ufs-chem-pr-review-mcp`.

---

## 1. Repository Layout

```text
ufs-chem-pr-review-mcp/
├── src/ufs_chem_pr_review_mcp/
│   ├── server.py                 # FastMCP server, tools, resources, and prompts
│   ├── config.py                 # Pydantic-settings config (UFS_PR_REVIEW_* env prefix)
│   ├── logs.py                   # STDERR-only structured logging (protects MCP STDIO)
│   ├── cli/
│   │   ├── sync.py               # ufs-chem-pr-review-sync CLI (--create-db, refresh, prune)
│   │   └── post.py               # ufs-chem-pr-review-post CLI (--dry-run, --stage, --submit, --walk-ui)
│   ├── db/                       # Optional SQLite + FTS5 schema, repository, and pruning
│   ├── ingest/                   # GitHub REST client, classifier, diff tracker, stack resolver, syncer
│   ├── models/                   # Pydantic v2 models (common, github, local_review, mcp_tools, patch, review, stack)
│   ├── rules/                    # Deterministic Ponytail and UFS-Chem / NOAA OMD rule engines
│   └── resources/guidelines/     # Markdown coding & review guidelines served via ufs-chem://guidelines/*
├── tests/                        # Unit test suite (strict 100% statement coverage gate)
├── .agents/
│   ├── skills/                   # Agent-agnostic SKILL.md runbooks
│   └── rules/                    # Repository workflow & pre-commit rules
├── config/repositories.yaml      # Default repository catalog
└── docs/                         # User guides, skills reference, and MCP capabilities docs
```

---

## 2. Local Environment Setup

Requires Python 3.13+ and [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/benkozi/ufs-chem-pr-review-mcp.git
cd ufs-chem-pr-review-mcp
uv sync --all-groups
uv run pre-commit install
```

---

## 3. Core Architecture & Design Invariants

- **Pydantic v2 Models Everywhere**: Use frozen Pydantic models (`ConfigDict(frozen=True, extra="forbid")`) instead of dataclasses, with explicit `Field(description=...)` on every field.
- **Strict Static Typing**: `mypy` runs with `disallow_untyped_defs = true`, `disallow_incomplete_defs = true`, and `pydantic.mypy` (`init_typed = true`, `init_forbid_extra = true`). Avoid `Any` wherever possible.
- **STDIO Transport Integrity**: All runtime logging must go through `get_logger(...)` (configured to `sys.stderr`). Raw `print()` calls are forbidden by Ruff rule `T20` so stdout remains strictly reserved for JSON-RPC frames.
- **Pending-Only Payload Safety**: `GitHubReviewPayload` omits and forbids `"event"` so `review_payload.json` can only ever stage a private `PENDING` draft review. Explicit review submission is isolated to `GitHubReviewEventSubmission` in `ufs-chem-pr-review-post --submit`.
- **DB-Less by Default**: Never implicitly create SQLite files or parent directories on startup or sync. Database creation is strictly opt-in via `ufs-chem-pr-review-sync --create-db`.

---

## 4. Testing & TDD Workflow

Follow a test-driven (red-green-refactor) workflow for all bug fixes and features:

- Mock all GitHub HTTP calls with [`respx`](https://lundberg.github.io/respx/) so unit tests run offline and deterministically (live network tests must be marked `@pytest.mark.integration`, which is deselected by default).
- Run a targeted test file during development:
  ```bash
  uv run pytest tests/test_stack_resolver.py -v
  ```
- Verify statement coverage on a module:
  ```bash
  uv run pytest tests/test_cli_post.py --cov=ufs_chem_pr_review_mcp.cli.post --cov-report=term-missing
  ```

---

## 5. Mandatory Pre-Commit & CI Verification Gate

Before opening or updating a pull request, every check below must pass locally (mirrors `.github/workflows/ci.yaml`):

```bash
# 1. Pre-commit hooks (whitespace, EOF, ruff, mypy, yamlfix, yamllint)
uv run pre-commit run --all-files

# 2. CI lint, format, type, and YAML checks
uv run ruff format --check
uv run ruff check
uv run mypy
uv run yamllint .

# 3. Full unit test suite with strict 100% statement coverage gate
uv run pytest --cov=ufs_chem_pr_review_mcp --cov-report=term-missing --cov-fail-under=100
```

---

## 6. Extending the Server

- **Adding an MCP Tool**: Define Pydantic input/output models in `src/ufs_chem_pr_review_mcp/models/`, register the tool in `create_mcp_server()` in `src/ufs_chem_pr_review_mcp/server.py` with `READ_ONLY_ANNOTATIONS` or `MUTATING_ANNOTATIONS`, add tests in `tests/`, and document it in [**`docs/mcp-server-capabilities.md`**](mcp-server-capabilities.md).
- **Adding a Domain or Ponytail Rule**: Add deterministic AST/regex checks in `src/ufs_chem_pr_review_mcp/rules/` with corresponding unit tests in `tests/test_ufs_chem_rules.py` or `tests/test_ponytail_rules.py`.
- **Adding or Updating Skills & Guidelines**: Update `.agents/skills/<name>/SKILL.md` or `src/ufs_chem_pr_review_mcp/resources/guidelines/` and reflect changes in [**`docs/skills.md`**](skills.md) or [**`docs/mcp-server-capabilities.md`**](mcp-server-capabilities.md).
