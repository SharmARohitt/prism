"""SQLAlchemy ORM models for the PRISM data model.

All entities are associated with a repository and commit/index version so
that stale context is never presented as current state.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    BigInteger,
    Column,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from prism.database import Base, GIT_SHA_LENGTH


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> str:
    return uuid.uuid4().hex


branch_commits = Table(
    "branch_commits",
    Base.metadata,
    Column("branch_id", ForeignKey("branches.id"), primary_key=True),
    Column("commit_id", ForeignKey("commits.id"), primary_key=True),
    Column("first_seen_at", DateTime, default=_utcnow),
    Index("ix_branch_commits_commit", "commit_id"),
)


# ── Enums ──────────────────────────────────────────────────────


class RepoProvider(str, enum.Enum):
    GITHUB = "github"
    GITLAB = "gitlab"
    BITBUCKET = "bitbucket"
    LOCAL = "local"
    OTHER = "other"


class IndexStatus(str, enum.Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    PARTIAL = "partial"


class BranchSyncStatus(str, enum.Enum):
    UNKNOWN = "unknown"
    PENDING = "pending"
    SYNCING = "syncing"
    SYNCED = "synced"
    FAILED = "failed"
    DELETED = "deleted"


class JobType(str, enum.Enum):
    INITIAL_INGESTION = "initial_ingestion"
    INCREMENTAL_INDEX = "incremental_index"
    PR_ANALYSIS = "pr_analysis"
    EXPLAIN_COMMITS = "explain_commits"


class JobStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SymbolType(str, enum.Enum):
    MODULE = "module"
    CLASS = "class"
    FUNCTION = "function"
    METHOD = "method"
    INTERFACE = "interface"
    VARIABLE = "variable"
    IMPORT = "import"
    ENDPOINT = "endpoint"
    DATABASE_MODEL = "database_model"
    CONFIG = "config"
    TEST = "test"
    SERVICE = "service"


class RelationType(str, enum.Enum):
    CONTAINS = "contains"
    IMPORTS = "imports"
    CALLS = "calls"
    REFERENCES = "references"
    IMPLEMENTS = "implements"
    DEPENDS_ON = "depends_on"
    EXPOSES_API = "exposes_api"
    EXPOSES = "exposes"
    TESTED_BY = "tested_by"
    TESTS = "tests"
    AFFECTED_BY = "affected_by"
    PROTECTED_BY = "protected_by"
    READS_FROM = "reads_from"
    WRITES_TO = "writes_to"
    HANDLES = "handles"
    MODIFIES = "modifies"
    INTRODUCES = "introduces"
    REMOVES = "removes"


class RelationCertainty(str, enum.Enum):
    STATICALLY_VERIFIED = "statically_verified"
    INFERRED = "inferred"
    UNKNOWN = "unknown"


class FindingSeverity(str, enum.Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class FindingConfidence(str, enum.Enum):
    CONFIRMED = "confirmed"
    LIKELY = "likely"
    HYPOTHESIS = "hypothesis"


class ReviewState(str, enum.Enum):
    READY_FOR_POLICY_REVIEW = "ready_for_policy_review"
    REVIEW_REQUIRED = "review_required"
    BLOCKED_BY_FINDING = "blocked_by_finding"
    ANALYSIS_INCOMPLETE = "analysis_incomplete"
    FAILED_CHECKS = "failed_checks"
    HUMAN_SECURITY_REVIEW_REQUIRED = "human_security_review_required"


class ScannerType(str, enum.Enum):
    COVERITY = "coverity"
    BLACKDUCK = "blackduck"
    PRISM = "prism"
    CI_CHECK = "ci_check"
    TEST = "test"


# ── Models ─────────────────────────────────────────────────────


class Repository(Base):
    __tablename__ = "repositories"
    __table_args__ = (
        Index(
            "uq_repository_provider_external",
            "provider_connection_id",
            "external_id",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    provider: Mapped[RepoProvider] = mapped_column(Enum(RepoProvider), nullable=False)
    full_name: Mapped[str] = mapped_column(String(512), nullable=False)
    provider_connection_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    default_branch: Mapped[str] = mapped_column(String(256), default="main")
    mirror_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    mirror_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    mirror_size_measured_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    selected_branch: Mapped[str | None] = mapped_column(String(256), nullable=True)
    production_branch: Mapped[str | None] = mapped_column(String(256), nullable=True)
    security_review_branch: Mapped[str | None] = mapped_column(String(256), nullable=True)
    active_index_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    sync_state: Mapped[str] = mapped_column(String(32), default="pending")
    sync_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)

    branches: Mapped[list[Branch]] = relationship(back_populates="repository", cascade="all, delete-orphan")
    commits: Mapped[list[Commit]] = relationship(back_populates="repository", cascade="all, delete-orphan")
    index_versions: Mapped[list[IndexVersion]] = relationship(back_populates="repository", cascade="all, delete-orphan")
    jobs: Mapped[list[AnalysisJob]] = relationship(back_populates="repository", cascade="all, delete-orphan")
    pull_requests: Mapped[list[PullRequest]] = relationship(back_populates="repository", cascade="all, delete-orphan")
    scanner_results: Mapped[list[ScannerResult]] = relationship(back_populates="repository", cascade="all, delete-orphan")
    audit_events: Mapped[list[AuditEvent]] = relationship(back_populates="repository", cascade="all, delete-orphan")
    snapshots: Mapped[list[RepositorySnapshot]] = relationship(back_populates="repository", cascade="all, delete-orphan")


class Branch(Base):
    __tablename__ = "branches"
    __table_args__ = (UniqueConstraint("repository_id", "name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    head_commit_sha: Mapped[str | None] = mapped_column(String(GIT_SHA_LENGTH), nullable=True)
    analyzed_commit_sha: Mapped[str | None] = mapped_column(String(GIT_SHA_LENGTH), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    is_production: Mapped[bool] = mapped_column(Boolean, default=False)
    is_security_review: Mapped[bool] = mapped_column(Boolean, default=False)
    is_accessible: Mapped[bool] = mapped_column(Boolean, default=True)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sync_status: Mapped[BranchSyncStatus] = mapped_column(
        Enum(BranchSyncStatus), default=BranchSyncStatus.UNKNOWN
    )
    review_state: Mapped[ReviewState] = mapped_column(
        Enum(ReviewState), default=ReviewState.ANALYSIS_INCOMPLETE
    )
    commit_count: Mapped[int] = mapped_column(Integer, default=0)
    last_successful_analysis_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    analysis_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    repository: Mapped[Repository] = relationship(back_populates="branches")
    commits: Mapped[list[Commit]] = relationship(
        secondary=branch_commits, back_populates="branches"
    )


class Commit(Base):
    __tablename__ = "commits"
    __table_args__ = (UniqueConstraint("repository_id", "sha"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    author_name: Mapped[str] = mapped_column(String(256), default="")
    author_email: Mapped[str | None] = mapped_column(String(256), nullable=True)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    parent_shas: Mapped[list] = mapped_column(JSON, default=list)
    is_merge: Mapped[bool] = mapped_column(Boolean, default=False)
    stats_additions: Mapped[int] = mapped_column(Integer, default=0)
    stats_deletions: Mapped[int] = mapped_column(Integer, default=0)
    files_changed: Mapped[list] = mapped_column(JSON, default=list)
    changed_files_detail: Mapped[list] = mapped_column(JSON, default=list)
    analysis_status: Mapped[IndexStatus] = mapped_column(
        Enum(IndexStatus), default=IndexStatus.PENDING
    )
    analysis_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    analysis_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_analyzed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    explanation_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    explanation_detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    repository: Mapped[Repository] = relationship(back_populates="commits")
    branches: Mapped[list[Branch]] = relationship(
        secondary=branch_commits, back_populates="commits"
    )


class ProviderMetrics(Base):
    """Track LLM usage for rate limiting and cost control."""

    __tablename__ = "provider_metrics"
    __table_args__ = (
        UniqueConstraint("provider_name", "metric_date"),
        Index("ix_provider_metrics_month", "provider_name", "metric_date"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    metric_date: Mapped[date] = mapped_column(Date, nullable=False)  # For daily/monthly aggregation
    request_count: Mapped[int] = mapped_column(Integer, default=0)
    token_count_input: Mapped[int] = mapped_column(Integer, default=0)
    token_count_output: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    rate_limited_count: Mapped[int] = mapped_column(Integer, default=0)
    last_updated: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class ProviderCooldown(Base):
    """Track provider cooldowns after rate limits or errors."""

    __tablename__ = "provider_cooldowns"

    provider_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)  # rate_limited, timeout, error
    until_timestamp: Mapped[float] = mapped_column(Float, nullable=False)  # epoch seconds
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class ExplanationCache(Base):
    """Cache for identical diff contexts to avoid duplicate LLM calls."""

    __tablename__ = "explanation_cache"
    __table_args__ = (
        UniqueConstraint("context_hash", "repository_id"),
        Index("ix_explanation_cache_hash", "context_hash"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    context_hash: Mapped[str] = mapped_column(String(64), nullable=False)  # SHA256
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    explanation_id: Mapped[str] = mapped_column(ForeignKey("explanation_versions.id"), nullable=False)
    hit_count: Mapped[int] = mapped_column(Integer, default=0)  # How many commits reused this
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class ExplanationVersion(Base):
    """Append-only history of explanations for commits."""

    __tablename__ = "explanation_versions"
    __table_args__ = (
        UniqueConstraint("repository_id", "commit_sha", "generation"),
        Index("ix_explanation_current", "repository_id", "commit_sha", "is_current"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    supersedes_id: Mapped[str | None] = mapped_column(
        ForeignKey("explanation_versions.id"), nullable=True
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    analyzer_version: Mapped[str] = mapped_column(String(64), default="unknown")
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    requested_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    requested_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    actual_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actual_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    fallback_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation_status: Mapped[str] = mapped_column(String(32), default="deterministic_fallback")
    branch_context: Mapped[str | None] = mapped_column(String(256), nullable=True)
    context_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evidence: Mapped[list] = mapped_column(JSON, default=list)
    uncertainty: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class CommitFileChange(Base):
    __tablename__ = "commit_file_changes"
    __table_args__ = (
        UniqueConstraint("repository_id", "commit_sha", "path"),
        Index("ix_commit_file_changes_sha", "repository_id", "commit_sha"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    path: Mapped[str] = mapped_column(String(1024), nullable=False)
    old_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    additions: Mapped[int] = mapped_column(Integer, default=0)
    deletions: Mapped[int] = mapped_column(Integer, default=0)
    old_content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    patch: Mapped[str | None] = mapped_column(Text, nullable=True)
    hunks: Mapped[list] = mapped_column(JSON, default=list)


class BranchImpact(Base):
    __tablename__ = "branch_impacts"
    __table_args__ = (
        UniqueConstraint("repository_id", "branch_name", "commit_sha"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    branch_name: Mapped[str] = mapped_column(String(256), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    context_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    analyzer_version: Mapped[str] = mapped_column(String(64), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class UnusedAnalysis(Base):
    """Cached deterministic unused-components analysis for one snapshot.

    Keyed by repository + commit + analyzer version so a result can never
    surface against the wrong architecture snapshot. Mirrors the
    BranchImpact caching pattern.
    """

    __tablename__ = "unused_analyses"
    __table_args__ = (
        UniqueConstraint("repository_id", "commit_sha", "analyzer_version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    analyzer_version: Mapped[str] = mapped_column(String(64), default="unknown")
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class IndexVersion(Base):
    __tablename__ = "index_versions"
    __table_args__ = (UniqueConstraint("repository_id", "commit_sha"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    branch_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    parent_index_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("index_versions.id"), nullable=True
    )
    base_sha: Mapped[str | None] = mapped_column(String(GIT_SHA_LENGTH), nullable=True)
    analyzer_version: Mapped[str] = mapped_column(String(64), default="tree-sitter@1")
    context_manifest: Mapped[dict] = mapped_column(JSON, default=dict)
    reused_files: Mapped[int] = mapped_column(Integer, default=0)
    source_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_file_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_size_measured_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    git_tree_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    snapshot_version: Mapped[int] = mapped_column(Integer, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[IndexStatus] = mapped_column(Enum(IndexStatus), default=IndexStatus.PENDING)
    languages: Mapped[dict] = mapped_column(JSON, default=dict)
    files_indexed: Mapped[int] = mapped_column(Integer, default=0)
    symbols_indexed: Mapped[int] = mapped_column(Integer, default=0)
    relationships_indexed: Mapped[int] = mapped_column(Integer, default=0)
    files_unsupported: Mapped[list] = mapped_column(JSON, default=list)
    errors: Mapped[list] = mapped_column(JSON, default=list)
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    repository: Mapped[Repository] = relationship(back_populates="index_versions")


class FileEntry(Base):
    __tablename__ = "file_entries"
    __table_args__ = (
        UniqueConstraint("index_version_id", "path"),
        Index("ix_file_entries_hash", "content_hash"),
        Index("ix_file_entries_snapshot_order", "index_version_id", "path", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    index_version_id: Mapped[str] = mapped_column(ForeignKey("index_versions.id"), nullable=False)
    path: Mapped[str] = mapped_column(String(1024), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    blob_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    line_count: Mapped[int] = mapped_column(Integer, default=0)
    is_supported: Mapped[bool] = mapped_column(Boolean, default=True)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False)


class Symbol(Base):
    __tablename__ = "symbols"
    __table_args__ = (
        Index("ix_symbols_name", "name"),
        Index("ix_symbols_file", "file_entry_id"),
        Index("ix_symbols_snapshot_order", "index_version_id", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    file_entry_id: Mapped[str] = mapped_column(ForeignKey("file_entries.id"), nullable=False)
    index_version_id: Mapped[str] = mapped_column(ForeignKey("index_versions.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    qualified_name: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    parent_symbol: Mapped[str | None] = mapped_column(String(512), nullable=True)
    entity_key: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    previous_symbol_id: Mapped[str | None] = mapped_column(ForeignKey("symbols.id"), nullable=True)
    symbol_type: Mapped[SymbolType] = mapped_column(Enum(SymbolType), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    docstring: Mapped[str | None] = mapped_column(Text, nullable=True)


class Relationship(Base):
    __tablename__ = "relationships"
    __table_args__ = (
        Index("ix_relationships_snapshot_order", "index_version_id", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    index_version_id: Mapped[str] = mapped_column(ForeignKey("index_versions.id"), nullable=False)
    source_symbol_id: Mapped[str | None] = mapped_column(ForeignKey("symbols.id"), nullable=True)
    target_symbol_id: Mapped[str | None] = mapped_column(ForeignKey("symbols.id"), nullable=True)
    source_symbol_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    target_symbol_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    target_file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    relation_type: Mapped[RelationType] = mapped_column(Enum(RelationType), nullable=False)
    certainty: Mapped[RelationCertainty] = mapped_column(
        Enum(RelationCertainty), default=RelationCertainty.UNKNOWN
    )
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    line_number: Mapped[int | None] = mapped_column(Integer, nullable=True)


class PullRequest(Base):
    __tablename__ = "pull_requests"
    __table_args__ = (UniqueConstraint("repository_id", "pr_number"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(1024), default="")
    author: Mapped[str | None] = mapped_column(String(256), nullable=True)
    base_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    head_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    base_branch: Mapped[str] = mapped_column(String(256), default="")
    head_branch: Mapped[str] = mapped_column(String(256), default="")
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # ── Extended fields ──────────────────────────────────────────────
    state: Mapped[str] = mapped_column(String(32), default="open")       # open | closed | merged
    merged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    merge_commit_sha: Mapped[str | None] = mapped_column(String(GIT_SHA_LENGTH), nullable=True)
    additions: Mapped[int] = mapped_column(Integer, default=0)
    deletions: Mapped[int] = mapped_column(Integer, default=0)
    changed_files: Mapped[int] = mapped_column(Integer, default=0)
    # review_state mirrors the PRISM analysis result for quick display
    review_state: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    repository: Mapped[Repository] = relationship(back_populates="pull_requests")
    review_reports: Mapped[list[ReviewReport]] = relationship(back_populates="pull_request", cascade="all, delete-orphan")


class AnalysisJob(Base):
    __tablename__ = "analysis_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    job_type: Mapped[JobType] = mapped_column(Enum(JobType), nullable=False)
    status: Mapped[JobStatus] = mapped_column(Enum(JobStatus), default=JobStatus.QUEUED)
    commit_sha: Mapped[str | None] = mapped_column(String(GIT_SHA_LENGTH), nullable=True)
    pr_id: Mapped[str | None] = mapped_column(ForeignKey("pull_requests.id"), nullable=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[str | None] = mapped_column(String(256), nullable=True, unique=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_data: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    repository: Mapped[Repository] = relationship(back_populates="jobs")


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    __table_args__ = (
        UniqueConstraint("provider", "delivery_id"),
        Index("ix_webhook_repository", "repository_id", "received_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    delivery_id: Mapped[str] = mapped_column(String(256), nullable=False)
    event_type: Mapped[str] = mapped_column(String(128), default="")
    repository_id: Mapped[str | None] = mapped_column(ForeignKey("repositories.id"), nullable=True)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="received")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Finding(Base):
    __tablename__ = "findings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    review_report_id: Mapped[str | None] = mapped_column(ForeignKey("review_reports.id"), nullable=True)
    commit_review_id: Mapped[str | None] = mapped_column(ForeignKey("commit_security_reviews.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[FindingSeverity] = mapped_column(Enum(FindingSeverity), default=FindingSeverity.INFO)
    confidence: Mapped[FindingConfidence] = mapped_column(Enum(FindingConfidence), default=FindingConfidence.HYPOTHESIS)
    file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    line_range: Mapped[list] = mapped_column(JSON, default=list)
    category: Mapped[str | None] = mapped_column(String(256), nullable=True)
    rule_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    scanner_source: Mapped[str] = mapped_column(String(64), default="prism")
    is_blocking: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    review_report: Mapped[ReviewReport | None] = relationship(back_populates="findings")


class CommitSecurityReview(Base):
    __tablename__ = "commit_security_reviews"
    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "commit_sha",
            "branch_context",
            "analyzer_version",
            name="uq_commit_security_reviews_context",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    branch_context: Mapped[str | None] = mapped_column(String(256), nullable=True)
    analyzer_version: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(64), default="context_only")
    summary: Mapped[str] = mapped_column(Text, default="")
    changed_components: Mapped[list] = mapped_column(JSON, default=list)
    questions: Mapped[list] = mapped_column(JSON, default=list)
    controls: Mapped[list] = mapped_column(JSON, default=list)
    limitations: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class EvidenceRef(Base):
    __tablename__ = "evidence_refs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    finding_id: Mapped[str | None] = mapped_column(ForeignKey("findings.id"), nullable=True)
    review_report_id: Mapped[str | None] = mapped_column(ForeignKey("review_reports.id"), nullable=True)
    file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    line_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    commit_sha: Mapped[str | None] = mapped_column(String(GIT_SHA_LENGTH), nullable=True)
    code_snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_type: Mapped[str] = mapped_column(String(64), default="source")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    review_report: Mapped[ReviewReport | None] = relationship(back_populates="evidence")


class ReviewReport(Base):
    __tablename__ = "review_reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    pull_request_id: Mapped[str] = mapped_column(ForeignKey("pull_requests.id"), nullable=False)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    base_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    review_state: Mapped[ReviewState] = mapped_column(Enum(ReviewState), default=ReviewState.ANALYSIS_INCOMPLETE)
    change_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    functional_purpose: Mapped[str | None] = mapped_column(Text, nullable=True)
    affected_components: Mapped[list] = mapped_column(JSON, default=list)
    potential_security_impacts: Mapped[list] = mapped_column(JSON, default=list)
    executive_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    technical_evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    uncertainty: Mapped[str | None] = mapped_column(Text, nullable=True)
    analysis_coverage: Mapped[dict] = mapped_column(JSON, default=dict)
    recommended_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    required_checks: Mapped[list] = mapped_column(JSON, default=list)
    llm_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    index_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    is_stale: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    pull_request: Mapped[PullRequest] = relationship(back_populates="review_reports")
    findings: Mapped[list[Finding]] = relationship(back_populates="review_report", cascade="all, delete-orphan")
    evidence: Mapped[list[EvidenceRef]] = relationship(back_populates="review_report", cascade="all, delete-orphan")


class ScannerResult(Base):
    __tablename__ = "scanner_results"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    scanner_type: Mapped[ScannerType] = mapped_column(Enum(ScannerType), nullable=False)
    commit_sha: Mapped[str | None] = mapped_column(String(GIT_SHA_LENGTH), nullable=True)
    raw_data: Mapped[dict] = mapped_column(JSON, default=dict)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(64), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    repository: Mapped[Repository] = relationship(back_populates="scanner_results")


class Policy(Base):
    __tablename__ = "policies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str | None] = mapped_column(ForeignKey("repositories.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    required_checks: Mapped[list] = mapped_column(JSON, default=list)
    block_on_severity: Mapped[FindingSeverity] = mapped_column(
        Enum(FindingSeverity), default=FindingSeverity.HIGH
    )
    require_scanner_results: Mapped[bool] = mapped_column(Boolean, default=False)
    escalate_security_sensitive: Mapped[bool] = mapped_column(Boolean, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str | None] = mapped_column(ForeignKey("repositories.id"), nullable=True)
    actor: Mapped[str] = mapped_column(String(256), default="system")
    action: Mapped[str] = mapped_column(String(256), nullable=False)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    repository: Mapped[Repository] = relationship(back_populates="audit_events")


class RepositorySnapshot(Base):
    """Persistent snapshot of a repository at a specific commit.
    
    Snapshots capture the state of a repository tree at one commit, enabling:
    - Fast incremental analysis (compare snapshots, not full re-index)
    - Minimal storage (store diffs, not full trees)
    - Deterministic results (snapshots are immutable after publication)
    - Recovery (unpublished snapshots can be retried or discarded)
    """
    __tablename__ = "repository_snapshots"
    __table_args__ = (
        UniqueConstraint("repository_id", "commit_sha", name="uq_snapshot_commit"),
        Index("ix_snapshot_repository", "repository_id"),
        Index("ix_snapshot_published", "is_published"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repositories.id"), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    
    # Tree fingerprint for change detection
    tree_sha: Mapped[str] = mapped_column(String(GIT_SHA_LENGTH), nullable=False)
    
    # Snapshot content
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    byte_count: Mapped[int] = mapped_column(BigInteger, default=0)
    language_counts: Mapped[dict] = mapped_column(JSON, default=dict)  # e.g., {"python": 150, "javascript": 80}
    
    # Index results at this snapshot
    index_version_id: Mapped[str | None] = mapped_column(ForeignKey("index_versions.id"), nullable=True)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    
    # Visibility and retention
    is_published: Mapped[bool] = mapped_column(Boolean, default=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    
    # Automatic cleanup
    retain_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    
    # Tracking
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)

    repository: Mapped[Repository] = relationship(back_populates="snapshots")
    index_version: Mapped[IndexVersion | None] = relationship(foreign_keys=[index_version_id])
