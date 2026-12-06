"""Documentation builder and health reporting (PHASE 14)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from prism.logging_config import get_logger

logger = get_logger("prism.docs")


@dataclass
class ComponentMetadata:
    """Metadata about a system component."""

    name: str
    version: str
    description: str
    dependencies: list[str] = field(default_factory=list)
    health_checks: list[str] = field(default_factory=list)
    metrics_exported: list[str] = field(default_factory=list)


class DocumentationBuilder:
    """Builds architecture and operational documentation."""

    def __init__(self):
        self.components: dict[str, ComponentMetadata] = {}
        self.health_status: dict[str, dict[str, Any]] = {}

    def register_component(self, metadata: ComponentMetadata) -> bool:
        """Register a component with its metadata."""
        self.components[metadata.name] = metadata
        logger.info("component_registered", name=metadata.name, version=metadata.version)
        return True

    async def generate_architecture_docs(self) -> str:
        """Generate architecture documentation."""
        lines = ["# PRISM Architecture\n"]
        lines.append(f"## Components ({len(self.components)} total)\n")

        for name, meta in self.components.items():
            lines.append(f"### {name} (v{meta.version})\n")
            lines.append(f"{meta.description}\n")

            if meta.dependencies:
                lines.append(f"**Dependencies**: {', '.join(meta.dependencies)}\n")

            if meta.health_checks:
                lines.append(f"**Health Checks**: {', '.join(meta.health_checks)}\n")

            if meta.metrics_exported:
                lines.append(f"**Metrics**: {', '.join(meta.metrics_exported)}\n")

        logger.info("architecture_docs_generated", components=len(self.components))
        return "".join(lines)

    async def generate_operations_guide(self) -> str:
        """Generate operations guide for running PRISM."""
        lines = [
            "# PRISM Operations Guide\n",
            "## Quick Start\n",
            "1. Start the backend service\n",
            "2. Configure git mirrors\n",
            "3. Submit analysis jobs\n",
            "\n",
            "## Troubleshooting\n",
            "- Check metrics in monitoring dashboard\n",
            "- Review error logs for permanent failures\n",
            "- Run health checks on all components\n",
            "\n",
            "## Performance Tuning\n",
            "- Adjust parallel worker count (default: 4)\n",
            "- Monitor storage with deduplication engine\n",
            "- Review incremental indexing thresholds\n",
        ]

        logger.info("operations_guide_generated")
        return "".join(lines)

    async def report_health(self) -> dict[str, Any]:
        """Report system health status."""
        health = {
            "timestamp": None,
            "components": {},
            "overall_status": "healthy",
        }

        for name in self.components:
            health["components"][name] = {"status": "ready", "version": self.components[name].version}

        self.health_status = health
        logger.info("health_report_generated", status=health["overall_status"])
        return health


class APIDocumentation:
    """Generates OpenAPI documentation for PRISM endpoints."""

    def __init__(self):
        self.endpoints: dict[str, dict[str, Any]] = {}

    def register_endpoint(self, path: str, method: str, description: str) -> bool:
        """Register an API endpoint."""
        key = f"{method} {path}"
        self.endpoints[key] = {"path": path, "method": method, "description": description}
        logger.info("endpoint_registered", key=key)
        return True

    async def generate_openapi_spec(self) -> dict[str, Any]:
        """Generate OpenAPI 3.0 specification."""
        spec = {
            "openapi": "3.0.0",
            "info": {
                "title": "PRISM Backend API",
                "version": "1.0.0",
                "description": "Persistent Repository Indexing with Snapshots and Mirrors",
            },
            "paths": {},
        }

        for key, endpoint in self.endpoints.items():
            path = endpoint["path"]
            if path not in spec["paths"]:
                spec["paths"][path] = {}

            spec["paths"][path][endpoint["method"].lower()] = {
                "summary": endpoint["description"],
                "responses": {"200": {"description": "Success"}},
            }

        logger.info("openapi_spec_generated", endpoints=len(self.endpoints))
        return spec
