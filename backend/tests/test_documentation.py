"""Tests for documentation builder (PHASE 14)."""

import pytest

from prism.core.documentation import APIDocumentation, ComponentMetadata, DocumentationBuilder


@pytest.fixture
def builder():
    """Create a documentation builder."""
    return DocumentationBuilder()


@pytest.fixture
def api_docs():
    """Create an API documentation object."""
    return APIDocumentation()


@pytest.mark.asyncio
async def test_register_component(builder):
    """Test registering a component."""
    meta = ComponentMetadata(
        name="WorkspaceManager",
        version="1.0",
        description="Manages ephemeral workspaces",
        dependencies=["GitMirror", "Database"],
        health_checks=["workspace_creation", "cleanup"],
        metrics_exported=["active_workspaces", "cleanup_time"],
    )

    result = builder.register_component(meta)

    assert result is True
    assert "WorkspaceManager" in builder.components


@pytest.mark.asyncio
async def test_generate_architecture_docs(builder):
    """Test generating architecture documentation."""
    meta = ComponentMetadata(
        name="IncrementalAnalyzer",
        version="2.0",
        description="Analyzes repository changes incrementally",
        dependencies=["SnapshotBuilder"],
        health_checks=["change_detection"],
    )

    builder.register_component(meta)
    docs = await builder.generate_architecture_docs()

    assert "PRISM Architecture" in docs
    assert "IncrementalAnalyzer" in docs
    assert "v2.0" in docs


@pytest.mark.asyncio
async def test_generate_operations_guide(builder):
    """Test generating operations guide."""
    guide = await builder.generate_operations_guide()

    assert "Operations Guide" in guide
    assert "Quick Start" in guide
    assert "Troubleshooting" in guide
    assert "Performance Tuning" in guide


@pytest.mark.asyncio
async def test_report_health(builder):
    """Test health reporting."""
    meta = ComponentMetadata(
        name="TestComponent",
        version="1.0",
        description="Test component",
    )

    builder.register_component(meta)
    health = await builder.report_health()

    assert health["overall_status"] == "healthy"
    assert "TestComponent" in health["components"]
    assert health["components"]["TestComponent"]["status"] == "ready"


@pytest.mark.asyncio
async def test_register_api_endpoint(api_docs):
    """Test registering an API endpoint."""
    result = api_docs.register_endpoint(
        path="/api/repositories/{repo_id}/snapshots",
        method="GET",
        description="List snapshots for a repository",
    )

    assert result is True
    assert "GET /api/repositories/{repo_id}/snapshots" in api_docs.endpoints


@pytest.mark.asyncio
async def test_generate_openapi_spec(api_docs):
    """Test generating OpenAPI specification."""
    api_docs.register_endpoint(
        path="/api/jobs",
        method="POST",
        description="Submit an analysis job",
    )

    api_docs.register_endpoint(
        path="/api/jobs/{job_id}",
        method="GET",
        description="Get job status",
    )

    spec = await api_docs.generate_openapi_spec()

    assert spec["openapi"] == "3.0.0"
    assert "PRISM" in spec["info"]["title"]
    assert "/api/jobs" in spec["paths"]


@pytest.mark.asyncio
async def test_multiple_components(builder):
    """Test registering multiple components."""
    for i in range(5):
        meta = ComponentMetadata(
            name=f"Component{i}",
            version="1.0",
            description=f"Test component {i}",
        )
        builder.register_component(meta)

    health = await builder.report_health()

    assert len(health["components"]) == 5


@pytest.mark.asyncio
async def test_architecture_docs_dependencies(builder):
    """Test that dependencies are included in architecture docs."""
    meta = ComponentMetadata(
        name="Indexer",
        version="1.0",
        description="Indexes code",
        dependencies=["Parser", "Database", "Cache"],
    )

    builder.register_component(meta)
    docs = await builder.generate_architecture_docs()

    assert "Parser" in docs
    assert "Database" in docs
    assert "Cache" in docs


@pytest.mark.asyncio
async def test_empty_documentation(builder):
    """Test documentation with no components."""
    docs = await builder.generate_architecture_docs()

    assert "Components (0 total)" in docs


@pytest.mark.asyncio
async def test_api_docs_multiple_methods(api_docs):
    """Test API docs with multiple methods on same path."""
    api_docs.register_endpoint("/api/jobs", "POST", "Create job")
    api_docs.register_endpoint("/api/jobs", "GET", "List jobs")
    api_docs.register_endpoint("/api/jobs/{job_id}", "GET", "Get job")

    spec = await api_docs.generate_openapi_spec()

    assert len(spec["paths"]) == 2
    assert "post" in spec["paths"]["/api/jobs"]
    assert "get" in spec["paths"]["/api/jobs"]
