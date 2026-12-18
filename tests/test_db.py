"""Unit tests for SQLite schema, DAL, FTS5 searching, and match_score calculation."""

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from ufs_chem_pr_review_mcp.config import RetrievalWeightsConfig
from ufs_chem_pr_review_mcp.db.repository import (
    ReviewDatabase,
    compute_domain_multiplier,
    compute_match_score,
    sanitize_fts_query,
)
from ufs_chem_pr_review_mcp.db.schema import CURRENT_SCHEMA_VERSION, init_db
from ufs_chem_pr_review_mcp.models.common import (
    DiffFollowUpStatus,
    RepoDomain,
    RepoTier,
    ReviewCategory,
    SupportedLanguage,
)


def test_sanitize_fts_query() -> None:
    # Operators and code punctuation
    assert (
        sanitize_fts_query('ESMF_StateGet(state, "tracer")')
        == '"ESMF_StateGet" "state" "tracer"'
    )
    assert sanitize_fts_query("x - y + z * w") == '"x" "y" "z" "w"'
    assert sanitize_fts_query("Chem_Init::run()") == '"Chem_Init" "run"'
    assert sanitize_fts_query('unclosed "quote') == '"unclosed" "quote"'
    assert sanitize_fts_query("") == '""'
    assert sanitize_fts_query("   ") == '""'


def test_compute_match_score() -> None:
    # Exact path match + followup + high criticality
    score_exact = compute_match_score(
        comment_path="chem/reactions.F90",
        diff_path="chem/reactions.F90",
        comment_lang=SupportedLanguage.FORTRAN,
        diff_lang=SupportedLanguage.FORTRAN,
        has_diff_followup=True,
        criticality=5,
        bm25_rank=-5.0,
    )
    # Expected: 50.0 (exact) + 20.0 (followup) + 25.0 (5*5) + 10.0 (lang) + rank bonus
    assert score_exact > 100.0

    # Directory match only, no followup, low criticality
    score_dir = compute_match_score(
        comment_path="chem/reactions.F90",
        diff_path="chem/other.F90",
        comment_lang=SupportedLanguage.FORTRAN,
        diff_lang=SupportedLanguage.FORTRAN,
        has_diff_followup=False,
        criticality=1,
        bm25_rank=0.0,
    )
    # Expected: 25.0 (dir) + 0.0 + 5.0 (1*5) + 10.0 (lang) = 40.0
    assert score_dir == 40.0

    # Unrelated path, different language
    score_unrelated = compute_match_score(
        comment_path="docs/index.md",
        diff_path="src/calc.py",
        comment_lang=SupportedLanguage.MARKDOWN,
        diff_lang=SupportedLanguage.PYTHON,
        has_diff_followup=False,
        criticality=2,
        bm25_rank=0.0,
    )
    # Expected: 0.0 + 0.0 + 10.0 (2*5) + 0.0 = 10.0
    assert score_unrelated == 10.0


def test_init_db_and_migration(tmp_db_path: Path) -> None:
    conn = sqlite3.connect(tmp_db_path)
    init_db(conn)

    # Verify user_version
    cursor = conn.cursor()
    cursor.execute("PRAGMA user_version;")
    version = cursor.fetchone()[0]
    assert version == CURRENT_SCHEMA_VERSION

    # Idempotent re-initialization
    init_db(conn)
    cursor.execute("PRAGMA user_version;")
    assert cursor.fetchone()[0] == CURRENT_SCHEMA_VERSION
    conn.close()


def test_repository_crud_and_cascade(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()

    # Upsert repo
    repo_id = db.upsert_repository(
        "ufs-community/CATChem", "https://github.com/ufs-community/CATChem", "develop"
    )
    assert repo_id > 0

    repo = db.get_repository("ufs-community/CATChem")
    assert repo is not None
    assert repo["name"] == "ufs-community/CATChem"
    assert repo["default_branch"] == "develop"

    # Upsert PR
    now = datetime.now(timezone.utc)
    pr_id = db.upsert_pull_request(
        repo_name="ufs-community/CATChem",
        pr_number=101,
        title="Fix Photolysis Rate",
        author_login="scientist1",
        state="open",
        base_sha="base123",
        head_sha="head456",
        created_at=now,
        updated_at=now,
        merged_at=None,
    )
    assert pr_id > 0

    pr = db.get_pull_request("ufs-community/CATChem", 101)
    assert pr is not None
    assert pr.title == "Fix Photolysis Rate"

    # Insert comment
    comment_id = db.insert_review_comment(
        repo_name="ufs-community/CATChem",
        pr_number=101,
        comment_node_id="PRRC_test1",
        author_login="reviewerA",
        author_association="MEMBER",
        body="Missing molecular weight normalization in unit conversion",
        path="chem/reactions.F90",
        line=120,
        original_line=120,
        start_line=None,
        side="RIGHT",
        diff_hunk="@@ -115,10 +115,10 @@",
        language=SupportedLanguage.FORTRAN,
        category=ReviewCategory.CHEMISTRY_PHYSICS,
        criticality=5,
        has_diff_followup=True,
        diff_followup_status=DiffFollowUpStatus.CODE_MODIFIED,
        created_at=now,
        updated_at=now,
    )
    assert comment_id > 0

    comments = db.get_review_comments_for_pr("ufs-community/CATChem", 101)
    assert len(comments) == 1
    assert comments[0].comment_node_id == "PRRC_test1"
    assert comments[0].criticality == 5


def test_fts_search_and_ranking(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()

    now = datetime.now(timezone.utc)
    db.upsert_repository("ufs-community/CATChem", "url", "main")
    db.upsert_pull_request(
        "ufs-community/CATChem", 1, "PR 1", "u", "open", "b", "h", now, now
    )

    # Insert two comments: one on units, one on allocate
    db.insert_review_comment(
        repo_name="ufs-community/CATChem",
        pr_number=1,
        comment_node_id="C1",
        author_login="rev1",
        author_association="COLLABORATOR",
        body="Molecular weight normalization is missing for aerosol conversion",
        path="chem/aerosol.F90",
        line=42,
        original_line=42,
        start_line=None,
        side="RIGHT",
        diff_hunk="@@ ... @@",
        language=SupportedLanguage.FORTRAN,
        category=ReviewCategory.CHEMISTRY_PHYSICS,
        criticality=5,
        has_diff_followup=True,
        diff_followup_status=DiffFollowUpStatus.CODE_MODIFIED,
        created_at=now,
        updated_at=now,
    )
    db.insert_review_comment(
        repo_name="ufs-community/CATChem",
        pr_number=1,
        comment_node_id="C2",
        author_login="rev2",
        author_association="CONTRIBUTOR",
        body="Missing stat= and errmsg= checks in allocate statement",
        path="chem/memory.F90",
        line=10,
        original_line=10,
        start_line=None,
        side="RIGHT",
        diff_hunk="@@ ... @@",
        language=SupportedLanguage.FORTRAN,
        category=ReviewCategory.CORRECTNESS,
        criticality=4,
        has_diff_followup=False,
        diff_followup_status=DiffFollowUpStatus.DISCUSSION_ONLY,
        created_at=now,
        updated_at=now,
    )

    # Search for "molecular weight"
    results = db.search_review_comments(query="molecular weight")
    assert len(results) == 1
    assert results[0].comment_node_id == "C1"

    # Search with category filter
    results_cat = db.search_review_comments(
        query="statement", category=ReviewCategory.CORRECTNESS
    )
    assert len(results_cat) == 1
    assert results_cat[0].comment_node_id == "C2"

    # Search with min_criticality
    results_crit = db.search_review_comments(query="F90", min_criticality=5)
    assert len(results_crit) == 1
    assert results_crit[0].comment_node_id == "C1"

    # Search with has_diff_followup_only
    results_followup = db.search_review_comments(
        query="chem", has_diff_followup_only=True
    )
    assert len(results_followup) == 1
    assert results_followup[0].comment_node_id == "C1"

    # Search with repo filter
    results_repo = db.search_review_comments(
        query="molecular", repo="ufs-community/CATChem"
    )
    assert len(results_repo) == 1
    assert results_repo[0].comment_node_id == "C1"

    # Nonexistent PR lookup
    assert db.get_pull_request("ufs-community/CATChem", 999) is None


def test_query_relevant_comments_scored(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    now = datetime.now(timezone.utc)
    db.upsert_repository("ufs-community/CATChem", "url", "main")
    db.upsert_pull_request(
        "ufs-community/CATChem", 1, "PR 1", "u", "open", "b", "h", now, now
    )

    # Insert comment on reactions.F90
    db.insert_review_comment(
        repo_name="ufs-community/CATChem",
        pr_number=1,
        comment_node_id="C1",
        author_login="rev1",
        author_association="MEMBER",
        body="Always check rc error return code from ESMF_StateGet",
        path="chem/reactions.F90",
        line=10,
        original_line=10,
        start_line=None,
        side="RIGHT",
        diff_hunk="@@ ... @@",
        language=SupportedLanguage.FORTRAN,
        category=ReviewCategory.ESMF_NUOPC,
        criticality=4,
        has_diff_followup=True,
        diff_followup_status=DiffFollowUpStatus.CODE_MODIFIED,
        created_at=now,
        updated_at=now,
    )

    # Insert second comment on reactions.F90 without matching identifiers
    db.insert_review_comment(
        repo_name="ufs-community/CATChem",
        pr_number=1,
        comment_node_id="C2",
        author_login="rev2",
        author_association="MEMBER",
        body="Formatting and indentation looks clean",
        path="chem/reactions.F90",
        line=20,
        original_line=20,
        start_line=None,
        side="RIGHT",
        diff_hunk="@@ ... @@",
        language=SupportedLanguage.FORTRAN,
        category=ReviewCategory.CORRECTNESS,
        criticality=1,
        has_diff_followup=False,
        diff_followup_status=DiffFollowUpStatus.DISCUSSION_ONLY,
        created_at=now,
        updated_at=now,
    )

    # Query relevant comments for diff touching chem/reactions.F90
    matches = db.query_relevant_comments(
        target_repo="ufs-community/CATChem",
        touched_files=["chem/reactions.F90"],
        languages=[SupportedLanguage.FORTRAN],
        identifiers=["ESMF_StateGet", "rc"],
        limit=5,
    )
    assert len(matches) == 2
    assert matches[0].match_score is not None
    assert matches[0].match_score > 90.0


def test_get_repo_stats(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    now = datetime.now(timezone.utc)
    db.upsert_repository("ufs-community/CATChem", "url", "main")
    db.upsert_pull_request(
        "ufs-community/CATChem", 1, "PR 1", "u", "open", "b", "h", now, now
    )
    db.insert_review_comment(
        repo_name="ufs-community/CATChem",
        pr_number=1,
        comment_node_id="C1",
        author_login="reviewer1",
        author_association="MEMBER",
        body="body",
        path="file.F90",
        line=1,
        original_line=1,
        start_line=None,
        side="RIGHT",
        diff_hunk=None,
        language=SupportedLanguage.FORTRAN,
        category=ReviewCategory.CHEMISTRY_PHYSICS,
        criticality=5,
        has_diff_followup=True,
        diff_followup_status=DiffFollowUpStatus.CODE_MODIFIED,
        created_at=now,
        updated_at=now,
    )
    stats = db.get_repo_stats("ufs-community/CATChem")
    assert stats["total_prs"] == 1
    assert stats["total_comments"] == 1
    assert stats["diff_followup_count"] == 1
    assert stats["diff_followup_rate"] == 1.0
    assert stats["top_reviewers"] == [{"author_login": "reviewer1", "count": 1}]


def test_db_read_only_and_missing_lookups(tmp_db_path: Path) -> None:
    # Initialize schema first with read_only=False
    init_db = ReviewDatabase(tmp_db_path, read_only=False, create_if_missing=True)
    init_db.init_schema()

    db = ReviewDatabase(tmp_db_path, read_only=True)
    conn = db.get_connection()
    cursor = conn.cursor()
    cursor.execute("PRAGMA query_only;")
    assert cursor.fetchone()[0] == 1
    conn.close()

    # Nonexistent repo lookup
    assert db.get_repository("nonexistent/repo") is None


def test_db_unregistered_errors(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    now = datetime.now(timezone.utc)

    # Upsert PR for unregistered repo raises ValueError
    with pytest.raises(ValueError) as exc:
        db.upsert_pull_request(
            "unregistered/repo", 1, "T", "a", "open", "b", "h", now, now
        )
    assert "Repository not registered" in str(exc.value)

    # Insert comment for unregistered PR raises ValueError
    db.upsert_repository("reg/repo", "url")
    with pytest.raises(ValueError) as exc:
        db.insert_review_comment(
            repo_name="reg/repo",
            pr_number=999,
            comment_node_id="C",
            author_login="u",
            author_association="NONE",
            body="b",
            path="p",
            line=1,
            original_line=1,
            start_line=None,
            side="RIGHT",
            diff_hunk=None,
            language=SupportedLanguage.PYTHON,
            category=ReviewCategory.STYLE_DOCS,
            criticality=1,
            has_diff_followup=False,
            diff_followup_status=DiffFollowUpStatus.NO_RESPONSE,
            created_at=now,
            updated_at=now,
        )
    assert "Pull request not registered" in str(exc.value)


def test_db_list_and_update_synced(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    db.upsert_repository("repo/a", "url_a", "main")
    db.upsert_repository("repo/b", "url_b", "develop")
    repos = db.list_repositories()
    assert len(repos) == 2
    assert repos[0]["name"] == "repo/a"

    now = datetime.now(timezone.utc)
    db.update_repo_synced_at("repo/a", now)
    repo_a = db.get_repository("repo/a")
    assert repo_a is not None
    assert repo_a["last_synced_at"] != ""


def test_db_search_with_language_filter_and_empty_query(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    now = datetime.now(timezone.utc)
    db.upsert_repository("test/repo", "url", "main")
    db.upsert_pull_request("test/repo", 1, "Title", "user", "open", "b", "h", now, now)
    db.insert_review_comment(
        repo_name="test/repo",
        pr_number=1,
        comment_node_id="C_PY",
        author_login="user",
        author_association="NONE",
        body="python style comment",
        path="script.py",
        line=5,
        original_line=5,
        start_line=None,
        side="RIGHT",
        diff_hunk=None,
        language=SupportedLanguage.PYTHON,
        category=ReviewCategory.STYLE_DOCS,
        criticality=2,
        has_diff_followup=False,
        diff_followup_status=DiffFollowUpStatus.NO_RESPONSE,
        created_at=now,
        updated_at=now,
    )

    # Search with language filter
    results = db.search_review_comments(
        query="comment", language=SupportedLanguage.PYTHON
    )
    assert len(results) == 1
    assert results[0].language == SupportedLanguage.PYTHON

    # Search with empty query
    empty_results = db.query_relevant_comments(
        target_repo="test/repo",
        touched_files=[],
        languages=[],
        identifiers=None,
    )
    assert isinstance(empty_results, list)


def test_db_refuses_implicit_creation_by_default(tmp_path: Path) -> None:
    missing_dir = tmp_path / "nonexistent_parent"
    missing_db = missing_dir / "reviews.sqlite3"
    with pytest.raises(FileNotFoundError):
        ReviewDatabase(missing_db)
    assert not missing_db.exists()
    assert not missing_dir.exists()

    # Directory path must also be rejected
    with pytest.raises(FileNotFoundError):
        ReviewDatabase(tmp_path)


def test_db_uri_special_chars_and_checkpoint(tmp_path: Path) -> None:
    special_dir = tmp_path / "My Drive #1"
    db_file = special_dir / "ufs_chem reviews.sqlite3"
    creator = ReviewDatabase(db_file, create_if_missing=True)
    creator.init_schema()
    creator.upsert_repository("ufs-community/CATChem", "https://example.com", "main")
    creator.checkpoint()

    # Re-open existing DB without create_if_missing (uses URI mode=rw)
    rw_db = ReviewDatabase(db_file, create_if_missing=False)
    assert rw_db.get_repository("ufs-community/CATChem") is not None

    # Re-open read-only in a read-only directory (0o555) with no WAL/SHM sidecars
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_file}{suffix}")
        if sidecar.exists():
            sidecar.unlink()
    os.chmod(db_file, 0o444)
    os.chmod(special_dir, 0o555)
    try:
        ro_db = ReviewDatabase(db_file, read_only=True, create_if_missing=False)
        assert ro_db.get_repository("ufs-community/CATChem") is not None
    finally:
        os.chmod(special_dir, 0o755)
        os.chmod(db_file, 0o644)


def _create_v1_database(db_path: Path) -> None:
    """Create a schema v1 SQLite database fixture without v2 repository columns."""
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE repositories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            url TEXT NOT NULL,
            default_branch TEXT NOT NULL DEFAULT 'main',
            last_synced_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE pull_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            repo_id INTEGER NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
            pr_number INTEGER NOT NULL,
            title TEXT NOT NULL,
            author_login TEXT NOT NULL,
            state TEXT NOT NULL,
            base_sha TEXT NOT NULL,
            head_sha TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            merged_at TEXT,
            indexed_at TEXT NOT NULL,
            UNIQUE(repo_id, pr_number)
        );
        CREATE TABLE review_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pr_id INTEGER NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
            comment_node_id TEXT NOT NULL UNIQUE,
            author_login TEXT NOT NULL,
            author_association TEXT NOT NULL,
            body TEXT NOT NULL,
            path TEXT NOT NULL,
            line INTEGER,
            original_line INTEGER,
            start_line INTEGER,
            side TEXT NOT NULL DEFAULT 'RIGHT',
            diff_hunk TEXT,
            language TEXT NOT NULL,
            category TEXT NOT NULL,
            criticality INTEGER NOT NULL CHECK(criticality BETWEEN 1 AND 5),
            has_diff_followup INTEGER NOT NULL CHECK(has_diff_followup IN (0, 1)),
            diff_followup_status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            indexed_at TEXT NOT NULL
        );
        PRAGMA user_version = 1;
        """
    )
    now = datetime.now(timezone.utc).isoformat()
    cur.execute(
        "INSERT INTO repositories (name, url, default_branch, created_at, updated_at) VALUES (?, ?, ?, ?, ?);",
        ("noaa-emc/HELM", "https://github.com/noaa-emc/HELM", "main", now, now),
    )
    repo1_id = cur.lastrowid
    cur.execute(
        "INSERT INTO repositories (name, url, default_branch, created_at, updated_at) VALUES (?, ?, ?, ?, ?);",
        ("NOAA-EMC/HELM", "https://github.com/NOAA-EMC/HELM", "develop", now, now),
    )
    repo2_id = cur.lastrowid

    # repo1 has PR #1 and PR #2; repo2 has overlapping PR #1 and distinct PR #3
    for rid, pr_num in ((repo1_id, 1), (repo1_id, 2), (repo2_id, 1), (repo2_id, 3)):
        cur.execute(
            """
            INSERT INTO pull_requests (
                repo_id, pr_number, title, author_login, state,
                base_sha, head_sha, created_at, updated_at, indexed_at
            )
            VALUES (?, ?, ?, 'u', 'closed', 'b', 'h', ?, ?, ?);
            """,
            (rid, pr_num, f"PR {pr_num}", now, now, now),
        )
    # Attach a comment to repo2's overlapping PR #1 to verify comment migration
    cur.execute(
        "SELECT id FROM pull_requests WHERE repo_id = ? AND pr_number = 1;",
        (repo2_id,),
    )
    dup_pr1_id = cur.fetchone()[0]
    cur.execute(
        """
        INSERT INTO review_comments (
            pr_id, comment_node_id, author_login, author_association,
            body, path, line, original_line, start_line, side, diff_hunk,
            language, category, criticality, has_diff_followup,
            diff_followup_status, created_at, updated_at, indexed_at
        )
        VALUES (?, 'C_DUP_PR1', 'rev', 'MEMBER', 'Check units', 'src/a.F90',
                10, 10, NULL, 'RIGHT', NULL, 'fortran', 'chemistry_physics',
                4, 0, 'no_response', ?, ?, ?);
        """,
        (dup_pr1_id, now, now, now),
    )
    conn.commit()
    conn.close()


def test_v1_to_v2_migration_and_case_dedup(tmp_path: Path) -> None:
    db_path = tmp_path / "v1_legacy.sqlite3"
    _create_v1_database(db_path)

    # First verify read-only v1 compatibility before migrating
    ro_db = ReviewDatabase(db_path, read_only=True)
    ro_repo = ro_db.get_repository("NOAA-EMC/HELM")
    assert ro_repo is not None
    assert ro_repo["domain"] == RepoDomain.CHEM.value
    assert ro_repo["tier"] == RepoTier.CORE.value
    assert ro_repo["base_weight"] == "1.0"
    ro_list = ro_db.list_repositories()
    assert len(ro_list) == 2

    # Now migrate v1 -> v2
    rw_db = ReviewDatabase(db_path, create_if_missing=False)
    rw_db.init_schema()

    repos = rw_db.list_repositories()
    assert len(repos) == 1
    assert repos[0]["name"].lower() == "noaa-emc/helm"
    assert repos[0]["domain"] == RepoDomain.CHEM.value
    assert repos[0]["tier"] == RepoTier.CORE.value
    assert repos[0]["base_weight"] == "1.0"

    # All 3 distinct PRs and the migrated comment on PR #1 must be preserved
    watermarks = rw_db.get_repo_pr_watermarks("NOAA-EMC/HELM")
    assert set(watermarks.keys()) == {1, 2, 3}
    pr1_comments = rw_db.get_review_comments_for_pr("NOAA-EMC/HELM", 1)
    assert len(pr1_comments) == 1
    assert pr1_comments[0].comment_node_id == "C_DUP_PR1"

    # Re-running migration when v2 columns already exist (e.g. partial v1) is idempotent
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA user_version = 1;")
    conn.commit()
    init_db(conn)
    assert conn.execute("PRAGMA user_version;").fetchone()[0] == CURRENT_SCHEMA_VERSION
    conn.close()


def test_case_insensitive_repository_upsert_and_metadata(tmp_db_path: Path) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()

    id1 = db.upsert_repository(
        "noaa-emc/helm",
        "https://github.com/noaa-emc/HELM",
        "main",
        domain=RepoDomain.CHEM,
        tier=RepoTier.CORE,
        base_weight=1.0,
    )
    # Canonical casing update must update existing row, not raise IntegrityError
    id2 = db.upsert_repository(
        "NOAA-EMC/HELM",
        "https://github.com/NOAA-EMC/HELM",
        "develop",
        domain=RepoDomain.COUPLING,
        tier=RepoTier.ECOSYSTEM,
        base_weight=0.85,
    )
    assert id1 == id2
    assert len(db.list_repositories()) == 1

    fetched = db.get_repository("noaa-emc/HELM")
    assert fetched is not None
    assert fetched["name"] == "NOAA-EMC/HELM"
    assert fetched["default_branch"] == "develop"
    assert fetched["domain"] == RepoDomain.COUPLING.value
    assert fetched["tier"] == RepoTier.ECOSYSTEM.value
    assert fetched["base_weight"] == "0.85"


def test_sanitize_fts_query_or_boilerplate_and_cap() -> None:
    q = sanitize_fts_query(
        "CMakeLists README a aero catchem_emis_mod catchem_emis_mod photolysis_rate",
        operator="OR",
        filter_boilerplate=True,
        max_tokens=2,
    )
    assert q == '"catchem_emis_mod" OR "photolysis_rate"'
    assert (
        sanitize_fts_query("CMakeLists README", operator="OR", filter_boilerplate=True)
        == '""'
    )


def test_compute_domain_multiplier_and_cross_cutting_floor() -> None:
    w = RetrievalWeightsConfig()
    assert (
        compute_domain_multiplier(
            "ufs-community/CATChem",
            "ufs-community/catchem",
            RepoDomain.CHEM,
            RepoDomain.CHEM,
            w,
        )
        == 1.25
    )
    assert (
        compute_domain_multiplier(
            "ufs-community/CATChem",
            "NOAA-EMC/AQM",
            RepoDomain.CHEM,
            RepoDomain.CHEM,
            w,
        )
        == 1.0
    )
    assert (
        compute_domain_multiplier(
            "ufs-community/CATChem",
            "NOAA-EMC/ufsatm",
            RepoDomain.CHEM,
            RepoDomain.ATMOSPHERE,
            w,
        )
        == 0.75
    )
    assert (
        compute_domain_multiplier(
            "ufs-community/CATChem",
            "ufs-community/ufs-ci-tools",
            RepoDomain.CHEM,
            RepoDomain.INFRA,
            w,
        )
        == 0.75
    )
    assert (
        compute_domain_multiplier(
            "ufs-community/CATChem",
            "NOAA-GFDL/MOM6",
            RepoDomain.CHEM,
            RepoDomain.OCEAN,
            w,
        )
        == 0.35
    )
    assert (
        compute_domain_multiplier(
            "unknown/repo",
            "NOAA-EMC/ufsatm",
            None,
            RepoDomain.ATMOSPHERE,
            w,
        )
        == 0.75
    )

    # Cross-cutting ESMF_NUOPC from distant ocean repo gets 0.75x floor
    esmf_score = compute_match_score(
        comment_path="src/cap.F90",
        diff_path="src/other.F90",
        comment_lang=SupportedLanguage.FORTRAN,
        diff_lang=SupportedLanguage.FORTRAN,
        has_diff_followup=False,
        criticality=4,
        same_repo=False,
        domain_multiplier=0.35,
        category=ReviewCategory.ESMF_NUOPC,
        repo_base_weight=0.8,
        weights=w,
    )
    # CHEMISTRY_PHYSICS from distant ocean repo stays at 0.35x
    phys_score = compute_match_score(
        comment_path="src/cap.F90",
        diff_path="src/other.F90",
        comment_lang=SupportedLanguage.FORTRAN,
        diff_lang=SupportedLanguage.FORTRAN,
        has_diff_followup=False,
        criticality=4,
        same_repo=False,
        domain_multiplier=0.35,
        category=ReviewCategory.CHEMISTRY_PHYSICS,
        repo_base_weight=0.8,
        weights=w,
    )
    assert esmf_score > phys_score

    # Cross-repo exact CMakeLists.txt collision (+15) < same-repo exact path (+50)
    same_cmake = compute_match_score(
        comment_path="CMakeLists.txt",
        diff_path="CMakeLists.txt",
        comment_lang=SupportedLanguage.CMAKE,
        diff_lang=SupportedLanguage.CMAKE,
        has_diff_followup=False,
        criticality=3,
        same_repo=True,
        domain_multiplier=1.25,
        repo_base_weight=0.5,  # ignored when same_repo=True
        weights=w,
    )
    cross_cmake = compute_match_score(
        comment_path="CMakeLists.txt",
        diff_path="CMakeLists.txt",
        comment_lang=SupportedLanguage.CMAKE,
        diff_lang=SupportedLanguage.CMAKE,
        has_diff_followup=False,
        criticality=3,
        same_repo=False,
        domain_multiplier=0.75,
        repo_base_weight=1.0,
        weights=w,
    )
    assert same_cmake > cross_cmake * 2.0


def test_stratified_retrieval_non_starvation_and_diversity_cap(
    tmp_db_path: Path,
) -> None:
    db = ReviewDatabase(tmp_db_path, create_if_missing=True)
    db.init_schema()
    now = datetime.now(timezone.utc)

    db.upsert_repository(
        "ufs-community/CATChem",
        "https://github.com/ufs-community/CATChem",
        domain=RepoDomain.CHEM,
        tier=RepoTier.CORE,
    )
    db.upsert_repository(
        "NOAA-EMC/AQM",
        "https://github.com/NOAA-EMC/AQM",
        domain=RepoDomain.CHEM,
        tier=RepoTier.ADJACENT,
    )
    db.upsert_repository(
        "ufs-community/ufs-weather-model",
        "https://github.com/ufs-community/ufs-weather-model",
        domain=RepoDomain.COUPLING,
        tier=RepoTier.ECOSYSTEM,
    )

    for repo in (
        "ufs-community/CATChem",
        "NOAA-EMC/AQM",
        "ufs-community/ufs-weather-model",
    ):
        db.upsert_pull_request(repo, 1, "PR", "u", "open", "b", "h", now, now)

    # Seed 10 high-criticality comments in ufs-weather-model matching "aerosol"
    for i in range(10):
        db.insert_review_comment(
            repo_name="ufs-community/ufs-weather-model",
            pr_number=1,
            comment_node_id=f"WM_{i}",
            author_login="rev",
            author_association="MEMBER",
            body=f"Check aerosol tracer handling #{i}",
            path="CMakeLists.txt",
            line=i + 1,
            original_line=i + 1,
            start_line=None,
            side="RIGHT",
            diff_hunk=None,
            language=SupportedLanguage.CMAKE,
            category=ReviewCategory.BUILD_PACKAGING,
            criticality=5,
            has_diff_followup=False,
            diff_followup_status=DiffFollowUpStatus.NO_RESPONSE,
            created_at=now,
            updated_at=now,
        )

    # Seed 1 comment in CATChem and 1 in AQM
    db.insert_review_comment(
        repo_name="ufs-community/CATChem",
        pr_number=1,
        comment_node_id="CAT_1",
        author_login="rev",
        author_association="MEMBER",
        body="Normalize aerosol molecular weight in chem/aerosol.F90",
        path="chem/aerosol.F90",
        line=20,
        original_line=20,
        start_line=None,
        side="RIGHT",
        diff_hunk=None,
        language=SupportedLanguage.FORTRAN,
        category=ReviewCategory.CHEMISTRY_PHYSICS,
        criticality=4,
        has_diff_followup=True,
        diff_followup_status=DiffFollowUpStatus.CODE_MODIFIED,
        created_at=now,
        updated_at=now,
    )
    db.insert_review_comment(
        repo_name="NOAA-EMC/AQM",
        pr_number=1,
        comment_node_id="AQM_1",
        author_login="rev",
        author_association="MEMBER",
        body="Aerosol tracer unit check",
        path="src/aerosol.F90",
        line=15,
        original_line=15,
        start_line=None,
        side="RIGHT",
        diff_hunk=None,
        language=SupportedLanguage.FORTRAN,
        category=ReviewCategory.CHEMISTRY_PHYSICS,
        criticality=4,
        has_diff_followup=False,
        diff_followup_status=DiffFollowUpStatus.NO_RESPONSE,
        created_at=now,
        updated_at=now,
    )

    results = db.query_relevant_comments(
        target_repo="ufs-community/CATChem",
        touched_files=["chem/aerosol.F90", "CMakeLists.txt"],
        languages=[SupportedLanguage.FORTRAN],
        limit=6,
    )
    assert len(results) == 6
    # CATChem must rank #1 despite 10 WM comments
    assert results[0].comment_node_id == "CAT_1"
    # AQM (same domain) must also surface in top results
    assert any(r.comment_node_id == "AQM_1" for r in results)

    # Test diversity cap early return (limit=4 with enough distinct non-target repos)
    results_small = db.query_relevant_comments(
        target_repo="ufs-community/CATChem",
        touched_files=["chem/aerosol.F90"],
        languages=[SupportedLanguage.FORTRAN],
        limit=4,
    )
    assert len(results_small) == 4
    wm_count = sum(
        1 for r in results_small if r.repo_name == "ufs-community/ufs-weather-model"
    )
    assert wm_count <= 2

    # Unknown target repo + empty touched_files with identifiers still returns scored results
    unknown_results = db.query_relevant_comments(
        target_repo="unknown/new-repo",
        touched_files=[],
        languages=[SupportedLanguage.FORTRAN],
        identifiers=["aerosol"],
        limit=3,
    )
    assert len(unknown_results) == 3
    assert all((r.match_score or 0.0) > 0.0 for r in unknown_results)


def test_query_relevant_comments_on_readonly_v1_db(tmp_path: Path) -> None:
    db_path = tmp_path / "v1_ro_query.sqlite3"
    _create_v1_database(db_path)
    # Add comments_fts table to the v1 DB so FTS queries execute against v1 schema
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE VIRTUAL TABLE comments_fts USING fts5(
            body, path, diff_hunk, content='review_comments', content_rowid='id'
        );
        INSERT INTO comments_fts(comments_fts) VALUES('rebuild');
        """
    )
    conn.commit()
    conn.close()

    ro_db = ReviewDatabase(db_path, read_only=True)
    res = ro_db.query_relevant_comments(
        target_repo="NOAA-EMC/HELM",
        touched_files=["src/a.F90"],
        languages=[SupportedLanguage.FORTRAN],
        identifiers=["units"],
        limit=5,
    )
    assert len(res) == 1
    assert res[0].comment_node_id == "C_DUP_PR1"
