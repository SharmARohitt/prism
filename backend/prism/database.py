"""Database engine and session management."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from prism.config import get_settings


# Git object IDs are hexadecimal SHA-1 (40) or SHA-256 (64) values. Storage
# accepts both so repositories using either object format remain readable.
GIT_SHA_LENGTH = 64
GIT_SHA_COLUMNS: dict[str, tuple[str, ...]] = {
    "branches": ("head_commit_sha", "analyzed_commit_sha"),
    "commits": ("sha",),
    "explanation_versions": ("commit_sha",),
    "commit_file_changes": ("commit_sha",),
    "branch_impacts": ("commit_sha",),
    "index_versions": ("commit_sha", "base_sha"),
    "pull_requests": ("base_sha", "head_sha", "merge_commit_sha"),
    "analysis_jobs": ("commit_sha",),
    "commit_security_reviews": ("commit_sha",),
    "evidence_refs": ("commit_sha",),
    "review_reports": ("commit_sha", "base_sha"),
    "scanner_results": ("commit_sha",),
}


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""

    pass


# ── Engine / session factory (lazily created) ──────────────────

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
SQLITE_BUSY_TIMEOUT_MS = 30_000


def _get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            settings.async_database_url,
            echo=False,
            future=True,
            pool_pre_ping=True,
            # SQLite needs this for cross-thread usage and patient writer handoff.
            connect_args={
                "check_same_thread": False,
                "timeout": SQLITE_BUSY_TIMEOUT_MS / 1000,
            }
            if settings.is_sqlite
            else {},
        )
        if settings.is_sqlite:
            @event.listens_for(_engine.sync_engine, "connect")
            def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
                cursor = dbapi_connection.cursor()
                try:
                    cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
                    cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute("PRAGMA synchronous=NORMAL")
                    cursor.execute("PRAGMA temp_store=MEMORY")
                    cursor.execute("PRAGMA cache_size=-65536")
                    cursor.execute("PRAGMA query_only=FALSE")
                    # Disable FK constraints for development—relationships may reference non-existent symbols
                    cursor.execute("PRAGMA foreign_keys=OFF")
                finally:
                    cursor.close()
    return _engine


def _get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            _get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return _session_factory


@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Context manager that yields an async DB session."""
    factory = _get_session_factory()
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields an async DB session."""
    async with get_session() as session:
        yield session


_ADDITIVE_COLUMNS: dict[str, dict[str, str]] = {
    "repositories": {
        "provider_connection_id": "VARCHAR(128)",
        "external_id": "VARCHAR(255)",
        "selected_branch": "VARCHAR(256)",
        "production_branch": "VARCHAR(256)",
        "security_review_branch": "VARCHAR(256)",
        "mirror_size_bytes": "BIGINT",
        "mirror_size_measured_at": "DATETIME",
        "active_index_version_id": "VARCHAR(36)",
        "sync_state": "VARCHAR(32) NOT NULL DEFAULT 'pending'",
        "sync_error": "TEXT",
    },
    "branches": {
        "analyzed_commit_sha": f"VARCHAR({GIT_SHA_LENGTH})",
        "is_production": "BOOLEAN NOT NULL DEFAULT FALSE",
        "is_security_review": "BOOLEAN NOT NULL DEFAULT FALSE",
        "is_accessible": "BOOLEAN NOT NULL DEFAULT TRUE",
        "is_deleted": "BOOLEAN NOT NULL DEFAULT FALSE",
        "deleted_at": "DATETIME",
        "sync_status": "VARCHAR(16) NOT NULL DEFAULT 'UNKNOWN'",
        "review_state": "VARCHAR(64) NOT NULL DEFAULT 'ANALYSIS_INCOMPLETE'",
        "commit_count": "INTEGER NOT NULL DEFAULT 0",
        "last_successful_analysis_at": "DATETIME",
        "analysis_error": "TEXT",
    },
    "commits": {
        "explanation_detail": "JSON",
        "changed_files_detail": "JSON",
        "analysis_status": "VARCHAR(16) NOT NULL DEFAULT 'PENDING'",
        "analysis_version": "INTEGER",
        "analysis_error": "TEXT",
        "last_analyzed_at": "DATETIME",
    },
    "explanation_versions": {
        "requested_provider": "VARCHAR(64)",
        "requested_model": "VARCHAR(128)",
        "actual_provider": "VARCHAR(64)",
        "actual_model": "VARCHAR(128)",
        "fallback_reason": "TEXT",
        "generation_status": "VARCHAR(32) NOT NULL DEFAULT 'deterministic_fallback'",
    },
    "index_versions": {
        "branch_name": "VARCHAR(256)",
        "parent_index_version_id": "VARCHAR(36)",
        "base_sha": f"VARCHAR({GIT_SHA_LENGTH})",
        "analyzer_version": "VARCHAR(64) NOT NULL DEFAULT 'tree-sitter@1'",
        "context_manifest": "JSON",
        "reused_files": "INTEGER NOT NULL DEFAULT 0",
        "source_size_bytes": "BIGINT",
        "source_file_count": "INTEGER",
        "source_size_measured_at": "DATETIME",
        "git_tree_sha": "VARCHAR(64)",
        "snapshot_version": "INTEGER NOT NULL DEFAULT 1",
        "is_active": "BOOLEAN NOT NULL DEFAULT FALSE",
        "is_archived": "BOOLEAN NOT NULL DEFAULT FALSE",
    },
    "file_entries": {
        "blob_sha": "VARCHAR(64)",
    },
    "symbols": {
        "entity_key": "VARCHAR(1024)",
        "previous_symbol_id": "VARCHAR(36)",
        "parent_symbol": "VARCHAR(512)",
    },
    "relationships": {
        "source_symbol_name": "VARCHAR(512)",
        "target_symbol_name": "VARCHAR(512)",
        "evidence": "TEXT",
    },
    "analysis_jobs": {
        "payload": "JSON",
        "idempotency_key": "VARCHAR(256)",
        "attempt": "INTEGER NOT NULL DEFAULT 0",
        "max_attempts": "INTEGER NOT NULL DEFAULT 3",
        "lease_until": "DATETIME",
        "worker_id": "VARCHAR(128)",
        "next_retry_at": "DATETIME",
        "cancelled_at": "DATETIME",
        "updated_at": "DATETIME",
    },
    "findings": {
        "commit_review_id": "VARCHAR(36)",
    },
    "commit_security_reviews": {
        "branch_context": "VARCHAR(256)",
    },
}


_NATIVE_ENUM_COLUMNS: dict[str, dict[str, str]] = {
    "branches": {"sync_status": "branchsyncstatus", "review_state": "reviewstate"},
    "commits": {"analysis_status": "indexstatus"},
}


def _postgresql_enum_definitions() -> dict[str, tuple[str, ...]]:
    """Collect each native enum type once from the authoritative ORM metadata."""
    from sqlalchemy import Enum as SAEnum

    definitions: dict[str, tuple[str, ...]] = {}
    for table in Base.metadata.tables.values():
        for column in table.columns:
            enum_type = column.type
            if isinstance(enum_type, SAEnum) and enum_type.native_enum and enum_type.name:
                definitions.setdefault(enum_type.name, tuple(enum_type.enums))
    return definitions


def _sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _migrate_postgresql_enums(sync_conn) -> None:
    """Add new enum labels additively and idempotently on PostgreSQL.

    This runs in autocommit because PostgreSQL versions before 12 do not allow
    ALTER TYPE ... ADD VALUE in a transaction block. No labels or columns are
    removed, and existing rows are untouched.
    """
    if sync_conn.dialect.name != "postgresql":
        return

    from sqlalchemy import text

    quote = sync_conn.dialect.identifier_preparer.quote
    # Serialize concurrent application starts without holding a transaction
    # open across the individual autocommitted ALTER TYPE statements.
    sync_conn.execute(text(
        "SELECT pg_advisory_lock(hashtext('prism.postgresql.enum-migrations')::bigint)"
    ))
    try:
        for enum_name, values in _postgresql_enum_definitions().items():
            quoted_name = quote(enum_name)
            value_sql = ", ".join(_sql_string(value) for value in values)
            sync_conn.execute(text(f"""
                DO $prism_enum$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1
                        FROM pg_type AS t
                        JOIN pg_namespace AS n ON n.oid = t.typnamespace
                        WHERE t.typname = {_sql_string(enum_name)}
                          AND n.nspname = current_schema()
                          AND t.typtype = 'e'
                    ) THEN
                        CREATE TYPE {quoted_name} AS ENUM ({value_sql});
                    END IF;
                END
                $prism_enum$;
            """))
            for value in values:
                sync_conn.execute(text(
                    f"ALTER TYPE {quoted_name} ADD VALUE IF NOT EXISTS {_sql_string(value)}"
                ))
    finally:
        sync_conn.execute(text(
            "SELECT pg_advisory_unlock(hashtext('prism.postgresql.enum-migrations')::bigint)"
        ))


def _add_missing_columns(sync_conn) -> None:
    """Apply additive schema changes without discarding existing repository data."""
    from sqlalchemy import inspect, text

    inspector = inspect(sync_conn)
    quote = sync_conn.dialect.identifier_preparer.quote
    is_postgresql = sync_conn.dialect.name == "postgresql"
    tables = set(inspector.get_table_names())
    for table_name, columns in _ADDITIVE_COLUMNS.items():
        if table_name not in tables:
            continue
        existing = {column["name"] for column in inspector.get_columns(table_name)}
        for column_name, sql_type in columns.items():
            if column_name in existing:
                continue
            if is_postgresql:
                enum_name = _NATIVE_ENUM_COLUMNS.get(table_name, {}).get(column_name)
                if enum_name:
                    sql_type = quote(enum_name)
                elif sql_type == "DATETIME":
                    sql_type = "TIMESTAMP WITHOUT TIME ZONE"
            sync_conn.execute(text(
                f"ALTER TABLE {quote(table_name)} "
                f"ADD COLUMN {quote(column_name)} {sql_type}"
            ))

    sync_conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_analysis_jobs_idempotency "
        "ON analysis_jobs (idempotency_key) WHERE idempotency_key IS NOT NULL"
    ))
    sync_conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_commits_repo_date "
        "ON commits (repository_id, committed_at)"
    ))
    sync_conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_index_versions_repo_branch "
        "ON index_versions (repository_id, branch_name, created_at)"
    ))
    sync_conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_file_entries_snapshot_order "
        "ON file_entries (index_version_id, path, id)"
    ))
    sync_conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_symbols_snapshot_order "
        "ON symbols (index_version_id, id)"
    ))
    sync_conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_relationships_snapshot_order "
        "ON relationships (index_version_id, id)"
    ))
    sync_conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_repository_provider_external "
        "ON repositories (provider_connection_id, external_id)"
    ))


def _add_provider_management_indexes(sync_conn) -> None:
    """Add indexes for multi-provider LLM tables (Phase 2 of LLM architecture)."""
    from sqlalchemy import text

    # These indexes support provider metrics queries and cooldown lookups
    sync_conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_provider_metrics_date "
        "ON provider_metrics (provider_name, metric_date)"
    ))
    sync_conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_provider_metrics_month "
        "ON provider_metrics (provider_name, metric_date)"
    ))
    sync_conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_explanation_cache_context "
        "ON explanation_cache (context_hash, repository_id)"
    ))
    sync_conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_explanation_cache_hash "
        "ON explanation_cache (context_hash)"
    ))


def _widen_git_sha_columns(sync_conn) -> None:
    """Widen legacy SHA-1 columns so SHA-256 Git object IDs fit on PostgreSQL."""
    if sync_conn.dialect.name != "postgresql":
        # SQLite does not enforce VARCHAR lengths; legacy tables already accept
        # 64-character values. New SQLite tables use the updated ORM metadata.
        return

    from sqlalchemy import inspect, text

    inspector = inspect(sync_conn)
    quote = sync_conn.dialect.identifier_preparer.quote
    tables = set(inspector.get_table_names())
    for table_name, column_names in GIT_SHA_COLUMNS.items():
        if table_name not in tables:
            continue
        existing = {column["name"]: column for column in inspector.get_columns(table_name)}
        for column_name in column_names:
            column = existing.get(column_name)
            length = getattr(column["type"], "length", None) if column else None
            if length is not None and length < GIT_SHA_LENGTH:
                sync_conn.execute(text(
                    f"ALTER TABLE {quote(table_name)} "
                    f"ALTER COLUMN {quote(column_name)} "
                    f"TYPE VARCHAR({GIT_SHA_LENGTH})"
                ))


def _migrate_commit_security_review_uniqueness(sync_conn) -> None:
    """Scope commit-review uniqueness to a branch without discarding legacy rows.

    PostgreSQL can replace the table constraint directly. SQLite cannot drop a
    table-level UNIQUE constraint, so the table is rebuilt while
    ``legacy_alter_table`` keeps child foreign keys pointing at the public table
    name. Existing rows are copied verbatim; nullable branch contexts retain
    their historical meaning and branch-specific rows become independent.
    """
    from sqlalchemy import MetaData, inspect, text

    from prism.models import CommitSecurityReview, Repository

    table_name = CommitSecurityReview.__tablename__
    inspector = inspect(sync_conn)
    if table_name not in inspector.get_table_names():
        return

    quote = sync_conn.dialect.identifier_preparer.quote
    columns = {column["name"] for column in inspector.get_columns(table_name)}
    if "branch_context" not in columns:
        sync_conn.execute(text(
            f"ALTER TABLE {quote(table_name)} "
            f"ADD COLUMN {quote('branch_context')} VARCHAR(256)"
        ))
        inspector = inspect(sync_conn)

    desired_order = (
        "repository_id", "commit_sha", "branch_context", "analyzer_version",
    )
    desired_columns = set(desired_order)
    desired_name = "uq_commit_security_reviews_context"
    legacy_columns = {"repository_id", "commit_sha", "analyzer_version"}
    unique_constraints = inspector.get_unique_constraints(table_name)
    if any(set(item["column_names"]) == desired_columns for item in unique_constraints):
        return

    if sync_conn.dialect.name == "postgresql":
        for item in unique_constraints:
            if set(item["column_names"]) != legacy_columns:
                continue
            name = item.get("name")
            if name:
                sync_conn.execute(text(
                    f"ALTER TABLE {quote(table_name)} DROP CONSTRAINT {quote(name)}"
                ))
        for index in inspector.get_indexes(table_name):
            if index.get("unique") and set(index["column_names"]) == legacy_columns:
                name = index.get("name")
                if name:
                    sync_conn.execute(text(f"DROP INDEX IF EXISTS {quote(name)}"))
        sync_conn.execute(text(
            f"ALTER TABLE {quote(table_name)} ADD CONSTRAINT {quote(desired_name)} "
            f"UNIQUE ({', '.join(quote(column) for column in desired_order)})"
        ))
        return

    if sync_conn.dialect.name != "sqlite":
        return

    metadata = MetaData()
    Repository.__table__.to_metadata(metadata)
    replacement = CommitSecurityReview.__table__.to_metadata(metadata)
    legacy_table = "_prism_commit_security_reviews_legacy"
    copied_columns = [
        column.name for column in replacement.columns
        if column.name in columns
    ]
    previous_legacy_mode = sync_conn.exec_driver_sql(
        "PRAGMA legacy_alter_table"
    ).scalar()
    sync_conn.exec_driver_sql("PRAGMA legacy_alter_table=ON")
    try:
        sync_conn.exec_driver_sql(
            f"ALTER TABLE {quote(table_name)} RENAME TO {quote(legacy_table)}"
        )
        replacement.create(sync_conn, checkfirst=False)
        column_sql = ", ".join(quote(column) for column in copied_columns)
        sync_conn.exec_driver_sql(
            f"INSERT INTO {quote(table_name)} ({column_sql}) "
            f"SELECT {column_sql} FROM {quote(legacy_table)}"
        )
        sync_conn.exec_driver_sql(f"DROP TABLE {quote(legacy_table)}")
    finally:
        sync_conn.exec_driver_sql(
            f"PRAGMA legacy_alter_table={int(previous_legacy_mode or 0)}"
        )


def _backfill_explanation_versions(sync_conn) -> None:
    """Seed the append-only history from the legacy explanation cache once."""
    import json
    import uuid

    from sqlalchemy import text

    from prism.models import ExplanationVersion

    rows = sync_conn.execute(text(
        "SELECT c.id, c.repository_id, c.sha, c.explanation, c.explanation_detail, "
        "c.explanation_model FROM commits c "
        "WHERE c.explanation IS NOT NULL AND c.explanation != '' "
        "AND NOT EXISTS (SELECT 1 FROM explanation_versions e "
        "WHERE e.repository_id = c.repository_id AND e.commit_sha = c.sha)"
    )).mappings().all()
    if not rows:
        return

    values = []
    for row in rows:
        detail = row["explanation_detail"]
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except (TypeError, ValueError):
                detail = {}
        values.append({
            "id": uuid.uuid5(uuid.NAMESPACE_URL, f"prism:{row['repository_id']}:{row['sha']}:legacy").hex,
            "repository_id": row["repository_id"],
            "commit_sha": row["sha"],
            "generation": 1,
            "summary": row["explanation"],
            "detail": detail or {},
            "analyzer_version": "legacy-cache@1",
            "model": row["explanation_model"],
            "is_current": True,
        })
    sync_conn.execute(ExplanationVersion.__table__.insert(), values)


async def init_db() -> None:
    """Create tables, apply additive migrations, and preserve legacy history."""
    from prism import models as _models  # noqa: F401

    engine = _get_engine()
    async with engine.connect() as conn:
        if conn.dialect.name == "postgresql":
            await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.run_sync(_migrate_postgresql_enums)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_add_missing_columns)
        await conn.run_sync(_add_provider_management_indexes)
        await conn.run_sync(_widen_git_sha_columns)
        await conn.run_sync(_migrate_commit_security_review_uniqueness)
        await conn.run_sync(_backfill_explanation_versions)


async def close_db() -> None:
    """Dispose of the engine. Called on shutdown."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
