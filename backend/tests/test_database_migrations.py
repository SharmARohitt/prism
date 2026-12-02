"""Regression tests for additive PostgreSQL and Git object-ID migrations."""

from __future__ import annotations

import sqlalchemy
import pytest
from sqlalchemy import MetaData, String, UniqueConstraint, create_mock_engine, func

from prism.database import (
    Base,
    GIT_SHA_COLUMNS,
    GIT_SHA_LENGTH,
    SQLITE_BUSY_TIMEOUT_MS,
    _add_missing_columns,
    _migrate_commit_security_review_uniqueness,
    _migrate_postgresql_enums,
    _widen_git_sha_columns,
)
from prism.models import (
    Commit,
    CommitSecurityReview,
    Finding,
    PullRequest,
    RepoProvider,
    Repository,
)


def _postgresql_statement_recorder():
    statements: list[str] = []
    engine = create_mock_engine(
        "postgresql://",
        lambda statement, *args, **kwargs: statements.append(
            str(statement.compile(dialect=engine.dialect))
        ),
    )
    return engine, statements


class _Inspector:
    def __init__(self, columns_by_table, unique_constraints=None, indexes=None):
        self.columns_by_table = columns_by_table
        self.unique_constraints = unique_constraints or {}
        self.indexes = indexes or {}

    def get_table_names(self):
        return list(self.columns_by_table)

    def get_columns(self, table_name):
        return list(self.columns_by_table[table_name])

    def get_unique_constraints(self, table_name):
        return list(self.unique_constraints.get(table_name, []))

    def get_indexes(self, table_name):
        return list(self.indexes.get(table_name, []))


def test_all_git_object_id_columns_have_sha256_capacity():
    for table_name, column_names in GIT_SHA_COLUMNS.items():
        table = Base.metadata.tables[table_name]
        for column_name in column_names:
            column = table.c[column_name]
            assert column.type.length == GIT_SHA_LENGTH
            assert isinstance(column.type, String)


def test_postgresql_enum_migration_is_additive_idempotent_and_complete():
    engine, statements = _postgresql_statement_recorder()

    connection = engine.connect()
    _migrate_postgresql_enums(connection)
    _migrate_postgresql_enums(connection)

    normalized = [" ".join(statement.split()) for statement in statements]
    alters = [statement for statement in normalized if statement.startswith("ALTER TYPE")]
    assert alters
    assert all("ADD VALUE IF NOT EXISTS" in statement for statement in alters)
    assert not any("DROP" in statement.upper() for statement in normalized)
    assert any(
        "ALTER TYPE jobtype ADD VALUE IF NOT EXISTS 'EXPLAIN_COMMITS'" in statement
        for statement in alters
    )
    assert any(
        "ALTER TYPE relationtype ADD VALUE IF NOT EXISTS 'INTRODUCES'" in statement
        for statement in alters
    )
    assert any(
        "ALTER TYPE symboltype ADD VALUE IF NOT EXISTS 'DATABASE_MODEL'" in statement
        for statement in alters
    )
    # Multiple columns share IndexStatus, but each type is created only once
    # per migration invocation; repeated invocations are guarded by SQL.
    creates = [statement for statement in normalized if "CREATE TYPE" in statement]
    assert sum("CREATE TYPE indexstatus" in statement for statement in creates) == 2


def test_postgresql_enum_migration_is_noop_for_sqlite():
    statements: list[str] = []
    engine = create_mock_engine(
        "sqlite://",
        lambda statement, *args, **kwargs: statements.append(str(statement)),
    )

    connection = engine.connect()
    _migrate_postgresql_enums(connection)

    assert statements == []


def test_postgresql_additive_columns_use_native_enums_timestamps_and_wide_shas(monkeypatch):
    engine, statements = _postgresql_statement_recorder()
    inspector = _Inspector({
        "repositories": [],
        "branches": [],
        "commits": [],
        "index_versions": [],
        "symbols": [],
        "relationships": [],
        "analysis_jobs": [],
        "findings": [],
    })
    monkeypatch.setattr(sqlalchemy, "inspect", lambda connection: inspector)

    connection = engine.connect()
    _add_missing_columns(connection)

    normalized = [" ".join(statement.split()) for statement in statements]
    assert any(
        "ADD COLUMN sync_status branchsyncstatus" in statement
        for statement in normalized
    )
    assert any(
        "ADD COLUMN review_state reviewstate" in statement
        for statement in normalized
    )
    assert any(
        "ADD COLUMN analysis_status indexstatus" in statement
        for statement in normalized
    )
    assert any(
        "ADD COLUMN deleted_at TIMESTAMP WITHOUT TIME ZONE" in statement
        for statement in normalized
    )
    assert any(
        "ADD COLUMN analyzed_commit_sha VARCHAR(64)" in statement
        for statement in normalized
    )
    assert any(
        "ADD COLUMN mirror_size_bytes BIGINT" in statement
        for statement in normalized
    )
    assert any(
        "ADD COLUMN source_size_bytes BIGINT" in statement
        for statement in normalized
    )
    assert not any(" DATETIME" in statement for statement in normalized)


def test_postgresql_sha_widening_changes_only_legacy_lengths(monkeypatch):
    engine, statements = _postgresql_statement_recorder()
    columns = {
        "branches": [
            {"name": "head_commit_sha", "type": String(40)},
            {"name": "analyzed_commit_sha", "type": String(64)},
        ],
        "commits": [{"name": "sha", "type": String(64)}],
    }
    inspector = _Inspector(columns)
    monkeypatch.setattr(sqlalchemy, "inspect", lambda connection: inspector)

    connection = engine.connect()
    _widen_git_sha_columns(connection)
    columns["branches"][0]["type"] = String(64)
    _widen_git_sha_columns(connection)

    assert len(statements) == 1
    assert " ".join(statements[0].split()) == (
        "ALTER TABLE branches ALTER COLUMN head_commit_sha TYPE VARCHAR(64)"
    )


@pytest.mark.asyncio
async def test_sqlite_connections_enable_wal_and_busy_timeout(db_session):
    connection = await db_session.connection()

    journal_mode = (await connection.exec_driver_sql("PRAGMA journal_mode")).scalar()
    busy_timeout = (await connection.exec_driver_sql("PRAGMA busy_timeout")).scalar()

    assert journal_mode.lower() == "wal"
    assert busy_timeout == SQLITE_BUSY_TIMEOUT_MS


@pytest.mark.asyncio
async def test_additive_columns_are_idempotent_on_existing_sqlite_schema(db_session):
    connection = await db_session.connection()
    await connection.exec_driver_sql("ALTER TABLE branches DROP COLUMN analyzed_commit_sha")
    await connection.exec_driver_sql("ALTER TABLE repositories DROP COLUMN mirror_size_bytes")
    await connection.exec_driver_sql("ALTER TABLE index_versions DROP COLUMN source_size_bytes")

    await connection.run_sync(_add_missing_columns)
    await connection.run_sync(_add_missing_columns)

    columns = await connection.run_sync(
        lambda sync_connection: {
            table: {
                column["name"]
                for column in sync_connection.dialect.get_columns(
                    sync_connection, table, info_cache={}
                )
            }
            for table in ("branches", "repositories", "index_versions")
        }
    )
    assert "analyzed_commit_sha" in columns["branches"]
    assert "mirror_size_bytes" in columns["repositories"]
    assert "source_size_bytes" in columns["index_versions"]


@pytest.mark.asyncio
async def test_snapshot_graph_indexes_are_idempotent_on_existing_sqlite_schema(db_session):
    connection = await db_session.connection()
    await connection.exec_driver_sql("DROP INDEX IF EXISTS ix_file_entries_snapshot_order")
    await connection.exec_driver_sql("DROP INDEX IF EXISTS ix_symbols_snapshot_order")
    await connection.exec_driver_sql("DROP INDEX IF EXISTS ix_relationships_snapshot_order")

    await connection.run_sync(_add_missing_columns)
    await connection.run_sync(_add_missing_columns)

    indexes = await connection.run_sync(
        lambda sync_connection: {
            table: {
                index["name"]
                for index in sync_connection.dialect.get_indexes(
                    sync_connection, table, info_cache={}
                )
            }
            for table in ("file_entries", "symbols", "relationships")
        }
    )
    assert "ix_file_entries_snapshot_order" in indexes["file_entries"]
    assert "ix_symbols_snapshot_order" in indexes["symbols"]
    assert "ix_relationships_snapshot_order" in indexes["relationships"]


@pytest.mark.asyncio
async def test_sha256_git_object_ids_round_trip(db_session):
    sha = "a" * 64
    base_sha = "b" * 64
    db_session.add(Repository(
        id="sha256-repo",
        url="https://public.example/team/repo.git",
        provider=RepoProvider.GITHUB,
        full_name="team/repo",
    ))
    db_session.add(Commit(
        id="sha256-commit",
        repository_id="sha256-repo",
        sha=sha,
        message="SHA-256 object",
    ))
    db_session.add(PullRequest(
        id="sha256-pr",
        repository_id="sha256-repo",
        pr_number=1,
        base_sha=base_sha,
        head_sha=sha,
    ))
    await db_session.commit()

    commit = await db_session.get(Commit, "sha256-commit")
    pull_request = await db_session.get(PullRequest, "sha256-pr")
    assert commit.sha == sha
    assert pull_request.base_sha == base_sha
    assert pull_request.head_sha == sha


def test_commit_security_review_model_scopes_uniqueness_to_branch():
    constraints = [
        constraint for constraint in CommitSecurityReview.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    ]
    assert len(constraints) == 1
    assert constraints[0].name == "uq_commit_security_reviews_context"
    assert {column.name for column in constraints[0].columns} == {
        "repository_id", "commit_sha", "branch_context", "analyzer_version",
    }


def test_postgresql_commit_review_uniqueness_migration_replaces_legacy_constraint(monkeypatch):
    engine, statements = _postgresql_statement_recorder()
    inspector = _Inspector(
        {"commit_security_reviews": [{"name": "branch_context", "type": String(256)}]},
        unique_constraints={
            "commit_security_reviews": [{
                "name": "commit_security_reviews_repository_id_commit_sha_analyzer_version_key",
                "column_names": ["repository_id", "commit_sha", "analyzer_version"],
            }],
        },
    )
    monkeypatch.setattr(sqlalchemy, "inspect", lambda connection: inspector)

    connection = engine.connect()
    _migrate_commit_security_review_uniqueness(connection)

    normalized = [" ".join(statement.split()) for statement in statements]
    assert any(
        "DROP CONSTRAINT commit_security_reviews_repository_id_commit_sha_analyzer_version_key"
        in statement
        for statement in normalized
    )
    assert any(
        "ADD CONSTRAINT uq_commit_security_reviews_context UNIQUE "
        "(repository_id, commit_sha, branch_context, analyzer_version)"
        in statement
        for statement in normalized
    )
    assert not any("DELETE" in statement.upper() or "DROP TABLE" in statement.upper() for statement in normalized)


@pytest.mark.asyncio
async def test_sqlite_commit_review_migration_preserves_rows_and_allows_branch_contexts(
    db_session,
):
    db_session.add(Repository(
        id="migration-repo",
        url="https://example.com/migration.git",
        provider=RepoProvider.GITHUB,
        full_name="example/migration",
    ))
    await db_session.commit()

    metadata = MetaData()
    Repository.__table__.to_metadata(metadata)
    legacy = CommitSecurityReview.__table__.to_metadata(metadata)
    for constraint in list(legacy.constraints):
        if isinstance(constraint, UniqueConstraint):
            legacy.constraints.remove(constraint)
    legacy.append_constraint(UniqueConstraint(
        "repository_id", "commit_sha", "analyzer_version",
    ))
    # Exercise the additive column path as well as the uniqueness rebuild.
    legacy._columns.remove(legacy.c.branch_context)

    connection = await db_session.connection()

    def create_legacy(sync_connection):
        sync_connection.exec_driver_sql("DROP TABLE commit_security_reviews")
        legacy.create(sync_connection)
        sync_connection.exec_driver_sql(
            "INSERT INTO commit_security_reviews "
            "(id, repository_id, commit_sha, analyzer_version, status, summary, "
            "changed_components, questions, controls, limitations, created_at) "
            "VALUES ('legacy-review', 'migration-repo', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', "
            "'legacy@1', 'context_only', 'Legacy summary', '[]', '[]', '[]', '[]', "
            "'2026-01-01 00:00:00')"
        )
        sync_connection.exec_driver_sql(
            "INSERT INTO findings "
            "(id, commit_review_id, title, description, severity, confidence, "
            "line_range, scanner_source, is_blocking, created_at) "
            "VALUES ('legacy-finding', 'legacy-review', 'Legacy finding', 'Preserved', "
            "'LOW', 'HYPOTHESIS', '[]', 'prism', 0, '2026-01-01 00:00:00')"
        )

    await connection.run_sync(create_legacy)
    await connection.run_sync(_migrate_commit_security_review_uniqueness)
    await connection.run_sync(_migrate_commit_security_review_uniqueness)

    db_session.add_all([
        CommitSecurityReview(
            id="branch-one",
            repository_id="migration-repo",
            commit_sha="a" * 40,
            branch_context="feature/one",
            analyzer_version="legacy@1",
        ),
        CommitSecurityReview(
            id="branch-two",
            repository_id="migration-repo",
            commit_sha="a" * 40,
            branch_context="feature/two",
            analyzer_version="legacy@1",
        ),
    ])
    await db_session.commit()

    legacy_review = await db_session.get(CommitSecurityReview, "legacy-review")
    legacy_finding = await db_session.get(Finding, "legacy-finding")
    assert legacy_review.summary == "Legacy summary"
    assert legacy_review.branch_context is None
    assert legacy_finding.commit_review_id == "legacy-review"
    assert (await db_session.execute(
        sqlalchemy.select(func.count(CommitSecurityReview.id))
    )).scalar_one() == 3
