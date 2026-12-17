---
description: Mandatory CI verification gate (pre-commit, linters, type checks, and 100% test coverage) before committing or finishing changes
---

# Repository Rules: Mandatory Pre-Commit & CI Gate

Before committing, pushing, opening/updating a PR, or concluding a turn after modifying any file in this repository, you **MUST** run and pass all CI checks locally:

1. **Pre-Commit Hooks (formatting, linting, type checking, YAML validation)**:
   ```bash
   uv run pre-commit run --all-files
   ```
   If any hook modifies files or fails (`trailing-whitespace`, `end-of-file-fixer`, `ruff-check`, `ruff-format`, `mypy`, `yamlfix`, `yamllint`), fix all issues and re-run until every hook passes cleanly.

2. **CI Lint, Format, Type & YAML Checks** (mirrors `.github/workflows/ci.yaml`):
   ```bash
   uv run ruff format --check
   uv run ruff check
   uv run mypy
   uv run yamllint .
   ```

3. **Unit Test Suite & Strict 100% Coverage Gate**:
   ```bash
   uv run pytest --cov=ufs_chem_pr_review_mcp --cov-report=term-missing --cov-fail-under=100
   ```
   - Every test must pass and total statement coverage across `src/ufs_chem_pr_review_mcp` **must remain 100%**.
   - Never commit or push when any branch or statement is uncovered.
