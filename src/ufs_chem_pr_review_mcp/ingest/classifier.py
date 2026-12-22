"""File language detection and comment classification engine."""

import re
from pathlib import Path

from ufs_chem_pr_review_mcp.models.common import (
    ReviewCategory,
    SupportedLanguage,
)

FORTRAN_KEYWORDS = re.compile(
    r"\b(module|subroutine|function|use\s+\w+|implicit\s+none|end\s+subroutine|end\s+module)\b",
    re.IGNORECASE,
)
CPP_KEYWORDS = re.compile(
    r"(#include\s*<|std::|namespace\s+\w+|class\s+\w+|template\s*<)",
    re.IGNORECASE,
)

# Explicit tag-to-category mapping for `- **Tag**:` bullets in review reports.
_TAG_CATEGORY_RULES: list[tuple[ReviewCategory, tuple[str, ...]]] = [
    (
        ReviewCategory.OVERENGINEERING,
        (
            "delete",
            "deduplicate",
            "shrink",
            "yagni",
            "ponytail",
            "stdlib",
            "simplification",
            "overengineering",
            "over-engineering",
            "dead-code",
        ),
    ),
    (
        ReviewCategory.CHEMISTRY_PHYSICS,
        ("physics", "chemistry", "units", "kinetics", "stoichiometry"),
    ),
    (
        ReviewCategory.ESMF_NUOPC,
        ("esmf", "nuopc", "cap", "coupling"),
    ),
    (
        ReviewCategory.CONCURRENCY_HPC,
        ("concurrency", "hpc", "openmp", "mpi", "kokkos", "gpu", "threading"),
    ),
    (
        ReviewCategory.BUILD_PACKAGING,
        ("build", "cmake", "docker", "packaging", "ci", "workflow", "submodules"),
    ),
    (
        ReviewCategory.STYLE_DOCS,
        ("docs", "documentation", "style", "nit", "formatting", "typo", "governance"),
    ),
    (
        ReviewCategory.CORRECTNESS,
        (
            "correctness",
            "defect",
            "bug",
            "validation",
            "verification",
            "error-handling",
            "stateful-pipeline",
            "edge-case",
            "security",
            "architecture",
            "fortran",
            "cpp",
            "python",
            "bash",
        ),
    ),
]

# Structured finding header prefixes (e.g., "**Simplification: ...**", "**Validation: ...**")
# preserved inside stored local-review comment bodies after `- **Tag**:` is stripped.
_STRUCTURED_HEADER_RE = re.compile(
    r"(?m)^\*\*([A-Za-z][A-Za-z0-9 /\-]{1,32}):\s",
)

_STRUCTURED_HEADER_MAP: dict[str, ReviewCategory] = {
    "ponytail": ReviewCategory.OVERENGINEERING,
    "simplification": ReviewCategory.OVERENGINEERING,
    "over-engineering": ReviewCategory.OVERENGINEERING,
    "dead code": ReviewCategory.OVERENGINEERING,
    "physics": ReviewCategory.CHEMISTRY_PHYSICS,
    "chemistry": ReviewCategory.CHEMISTRY_PHYSICS,
    "esmf": ReviewCategory.ESMF_NUOPC,
    "nuopc": ReviewCategory.ESMF_NUOPC,
    "concurrency": ReviewCategory.CONCURRENCY_HPC,
    "hpc": ReviewCategory.CONCURRENCY_HPC,
    "performance": ReviewCategory.CONCURRENCY_HPC,
    "build": ReviewCategory.BUILD_PACKAGING,
    "ci": ReviewCategory.BUILD_PACKAGING,
    "cmake": ReviewCategory.BUILD_PACKAGING,
    "documentation": ReviewCategory.STYLE_DOCS,
    "docs": ReviewCategory.STYLE_DOCS,
    "governance": ReviewCategory.STYLE_DOCS,
    "style": ReviewCategory.STYLE_DOCS,
    "nit": ReviewCategory.STYLE_DOCS,
    "correctness": ReviewCategory.CORRECTNESS,
    "validation": ReviewCategory.CORRECTNESS,
    "verification": ReviewCategory.CORRECTNESS,
    "error handling": ReviewCategory.CORRECTNESS,
    "bug": ReviewCategory.CORRECTNESS,
    "security": ReviewCategory.CORRECTNESS,
    "defect": ReviewCategory.CORRECTNESS,
}

# Category keywords mapping (fallback when no explicit tag or structured header is present)
CATEGORY_RULES: list[tuple[ReviewCategory, list[str]]] = [
    (
        ReviewCategory.CHEMISTRY_PHYSICS,
        [
            "ppm",
            "ppb",
            "kg/kg",
            "molar",
            "molecular weight",
            "emission",
            "aerosol",
            "photolysis",
            "stoichiometry",
            "half-life",
            "reaction rate",
            "mixing ratio",
        ],
    ),
    (
        ReviewCategory.ESMF_NUOPC,
        [
            "nuopc",
            "esmf",
            "cap",
            "advertise",
            "realize",
            "importstate",
            "exportstate",
            "field dictionary",
            "coupling",
            "clock",
            "alarm",
            "esmf_logfounderror",
            "esmf_stateget",
        ],
    ),
    (
        ReviewCategory.CONCURRENCY_HPC,
        [
            "mpi_",
            "openmp",
            "omp",
            "thread",
            "deadlock",
            "barrier",
            "race condition",
            "kokkos",
            "offload",
            "cuda",
            "gpu",
            "bandwidth",
        ],
    ),
    (
        ReviewCategory.OVERENGINEERING,
        [
            "yagni",
            "over-engineer",
            "overengineered",
            "unused",
            "dead code",
            "unnecessary abstraction",
            "wrapper",
            "simplify",
            "boilerplate",
            "ponytail",
            "delete",
        ],
    ),
    (
        ReviewCategory.CORRECTNESS,
        [
            "bug",
            "crash",
            "segfault",
            "out of bounds",
            "uninitialized",
            "leak",
            "memory leak",
            "null",
            "nullptr",
            "nan",
            "infinity",
            "off-by-one",
            "divide by zero",
        ],
    ),
    (
        ReviewCategory.BUILD_PACKAGING,
        [
            "cmake",
            "spack",
            "compiler",
            "docker",
            "container",
            "target_link_libraries",
            "find_package",
            "build error",
            "dockerfile",
        ],
    ),
]


def detect_language(file_path: str, content: str | None = None) -> SupportedLanguage:
    """Detect language from file path extension, with content inspection for ambiguous headers."""
    path = Path(file_path)
    name = path.name.lower()
    suffix = path.suffix.lower()

    if name in ("cmakelists.txt",) or suffix == ".cmake":
        return SupportedLanguage.CMAKE
    if name in ("dockerfile", "containerfile") or suffix in (".dockerfile",):
        return SupportedLanguage.DOCKERFILE

    if suffix in (".f90", ".f95", ".f03", ".f08", ".f"):
        return SupportedLanguage.FORTRAN
    if suffix in (".cpp", ".cxx", ".cc", ".hpp", ".hxx"):
        return SupportedLanguage.CPP
    if suffix == ".c":
        return SupportedLanguage.C
    if suffix == ".py":
        return SupportedLanguage.PYTHON
    if suffix in (".sh", ".bash", ".zsh"):
        return SupportedLanguage.SHELL
    if suffix in (".yaml", ".yml"):
        return SupportedLanguage.YAML
    if suffix in (".md", ".markdown"):
        return SupportedLanguage.MARKDOWN

    # Ambiguous headers: .h and .inc
    if suffix in (".h", ".inc"):
        if content:
            if FORTRAN_KEYWORDS.search(content):
                return SupportedLanguage.FORTRAN
            if CPP_KEYWORDS.search(content):
                return SupportedLanguage.CPP
        if suffix == ".inc":
            return SupportedLanguage.FORTRAN
        return SupportedLanguage.C

    return SupportedLanguage.UNKNOWN


_NON_PHYSICS_EXTENSIONS = frozenset(
    {".md", ".markdown", ".yml", ".yaml", ".json", ".toml", ".cmake", ".sh", ".bash"}
)
_PHYSICS_STRONG_KEYWORDS = (
    "ppm",
    "ppb",
    "kg/kg",
    "molar",
    "molecular weight",
    "photolysis",
    "stoichiometry",
    "half-life",
    "reaction rate",
    "mixing ratio",
)
_MW_WORD_RE = re.compile(r"\bmw\b")
_UNIT_CONVERSION_RE = re.compile(r"\bunit(?:s)?\s+(?:conversion|mismatch|scaling)\b")


def classify_tag(tag_text: str | None) -> ReviewCategory | None:
    """Map an explicit review `- **Tag**:` value to a canonical ReviewCategory."""
    if not tag_text:
        return None
    cleaned = tag_text.strip().strip("`").strip("[]").lower()
    if not cleaned:
        return None
    tokens = [tok.strip() for tok in re.split(r"[/,|]+", cleaned) if tok.strip()]
    for category, slugs in _TAG_CATEGORY_RULES:
        if any(tok in slugs for tok in tokens):
            return category
    return None


def _classify_structured_header(body: str) -> ReviewCategory | None:
    """Map a structured Review Comment Template header (e.g. '**Validation: ...**') to a category."""
    for match in _STRUCTURED_HEADER_RE.finditer(body):
        header_key = " ".join(match.group(1).strip().lower().split())
        if header_key in _STRUCTURED_HEADER_MAP:
            return _STRUCTURED_HEADER_MAP[header_key]
    return None


def classify_comment(
    body: str,
    has_diff_followup: bool = False,
    *,
    path: str | None = None,
    tag: str | None = None,
) -> tuple[ReviewCategory, int]:
    """Classify review comment into ReviewCategory and criticality rating (1 to 5)."""
    lower = body.lower()

    # 1. Explicit `- **Tag**:` wins when provided
    assigned_category = classify_tag(tag)

    # 2. Structured finding header (e.g. "**Validation: ...**") in stored local-review bodies
    if assigned_category is None:
        assigned_category = _classify_structured_header(body)

    # 3. Keyword fallback
    if assigned_category is None:
        assigned_category = ReviewCategory.STYLE_DOCS
        suffix = Path(path).suffix.lower() if path else ""
        non_physics_doc = suffix in _NON_PHYSICS_EXTENSIONS or suffix == ".py"

        for category, keywords in CATEGORY_RULES:
            if category == ReviewCategory.CHEMISTRY_PHYSICS:
                has_strong = (
                    any(kw in lower for kw in _PHYSICS_STRONG_KEYWORDS)
                    or bool(_MW_WORD_RE.search(lower))
                    or bool(_UNIT_CONVERSION_RE.search(lower))
                )
                if has_strong:
                    assigned_category = category
                    break
                if not non_physics_doc and any(kw in lower for kw in keywords):
                    assigned_category = category
                    break
                continue
            if any(kw in lower for kw in keywords):
                assigned_category = category
                break

    # Determine criticality
    # Blocker: crash, segfault, invalid physics/chemistry, data corruption
    if any(k in lower for k in ["crash", "segfault", "data corruption", "fatal"]):
        criticality = 5
    elif any(
        k in lower
        for k in [
            "leak",
            "uninitialized",
            "off-by-one",
            "race condition",
            "ppm",
            "molecular weight",
        ]
    ):
        criticality = 4
    elif assigned_category in (
        ReviewCategory.OVERENGINEERING,
        ReviewCategory.ESMF_NUOPC,
        ReviewCategory.BUILD_PACKAGING,
    ):
        criticality = 3
    elif any(
        k in lower for k in ["typo", "whitespace", "format", "spelling", "formatting"]
    ):
        criticality = 1
    elif any(k in lower for k in ["doc", "style", "comment", "rename", "refactor"]):
        criticality = 2
    else:
        criticality = 2 if not has_diff_followup else 3

    return assigned_category, criticality
