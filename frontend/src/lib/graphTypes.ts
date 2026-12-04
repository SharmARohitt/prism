/**
 * Graph data contract for the PRISM architecture graph.
 *
 * Every node explains what a component is, its type, its module grouping,
 * and relationship counts. Every edge explains the relationship type,
 * direction, and evidence confidence.
 */

// ── Node types ─────────────────────────────────────────────

/** Backend SymbolType values, plus the file aggregate used by graph views. */
export type GraphNodeType =
  | "file"
  | "module"
  | "class"
  | "function"
  | "method"
  | "interface"
  | "variable"
  | "import"
  | "endpoint"
  | "database_model"
  | "config"
  | "test"
  | "service";

export type EvidenceClass =
  | "statically_verified"
  | "inferred"
  | "unknown";

export type RelationType =
  | "contains"
  | "imports"
  | "calls"
  | "references"
  | "implements"
  | "depends_on"
  | "exposes_api"
  | "exposes"
  | "tested_by"
  | "tests"
  | "affected_by"
  | "protected_by"
  | "reads_from"
  | "writes_to"
  | "handles"
  | "modifies"
  | "introduces"
  | "removes";

export type GraphLevel = "module" | "file" | "symbol";

// ── Graph node ─────────────────────────────────────────────

export interface ArchGraphNode {
  id: string;
  label: string;
  type: GraphNodeType;
  file_path: string | null;
  language: string | null;
  module: string | null;
  symbol_count: number;
  file_count?: number;
  incoming_count: number;
  outgoing_count: number;
  change_count: number;
  last_modified: string | null;
  is_security_sensitive: boolean;
  evidence_class: EvidenceClass;
  qualified_name: string | null;
  start_line: number | null;
  end_line: number | null;
  signature: string | null;
  /** One-sentence plain-English description shown on hover. */
  summary?: string | null;
  is_possibly_dead?: boolean;
  is_changed?: boolean;
  change_status?: string | null;
  impact_depth?: number;
  present_in_snapshot?: boolean;
}

// ── Graph edge ─────────────────────────────────────────────

export interface ArchGraphEdge {
  id: string;
  source: string;
  target: string;
  relation_type: RelationType;
  evidence_class: EvidenceClass;
  line_number: number | null;
  source_file: string | null;
  target_file: string | null;
  source_symbol: string | null;
  target_symbol: string | null;
  evidence: string | null;
  relationship_count: number;
  impact_kind?: "changed" | "indirect";
  dependency_hop?: number;
}

// ── Snapshot context ───────────────────────────────────────

export interface GraphSnapshot {
  id: string;
  repository_id: string;
  commit_sha: string;
  analyzer_version: string;
  analyzer_current: boolean;
  status: string;
  created_at: string | null;
  completed_at: string | null;
}

export interface GraphBranchContext {
  name: string;
  head_commit_sha: string | null;
  analyzed_commit_sha: string | null;
  analysis_current: boolean;
}

export interface GraphContext {
  snapshot: GraphSnapshot | null;
  branch: GraphBranchContext | null;
  requested_commit_sha: string | null;
}

// ── Full graph response ────────────────────────────────────

export interface ArchGraphData extends GraphContext {
  nodes: ArchGraphNode[];
  edges: ArchGraphEdge[];
  level: GraphLevel;
  total_symbols: number;
  total_files: number;
  symbols_truncated?: boolean;
  relationships_truncated?: boolean;
  nodes_truncated?: boolean;
  coverage: {
    languages_analyzed: string[];
    relationship_types: string[];
    unsupported_files: number;
    limitations: string[];
  };
}

export interface CommitImpactGraph extends ArchGraphData {
  commit_snapshot_sha: string;
  impact_snapshot_sha: string;
  changed_components: Array<{
    path: string;
    status: string;
    additions: number;
    deletions: number;
  }>;
  affected_symbols: Array<{
    id: string;
    name: string;
    qualified_name: string | null;
    file_path: string;
    signature: string | null;
  }>;
  security_controls: ArchGraphEdge[];
}

export function isCommitImpactGraph(data: ArchGraphData): data is CommitImpactGraph {
  return "impact_snapshot_sha" in data;
}

// ── Node details ───────────────────────────────────────────

export interface NodeRelationship {
  node_id: string;
  label: string;
  type: GraphNodeType;
  file_path: string | null;
  relation_type: RelationType;
  evidence_class: EvidenceClass;
  direction: "incoming" | "outgoing";
  line_number: number | null;
  evidence: string | null;
}

export interface NodeDetails extends GraphContext {
  node_id: string;
  label: string;
  type: GraphNodeType;
  file_path: string | null;
  language: string | null;
  module: string | null;
  qualified_name: string | null;
  signature: string | null;
  start_line: number | null;
  end_line: number | null;
  incoming: NodeRelationship[];
  outgoing: NodeRelationship[];
  incoming_count: number;
  outgoing_count: number;
  change_count: number;
  last_modified: string | null;
  is_security_sensitive: boolean;
  plain_english: string;
  what_uses_it: string[];
  what_it_uses: string[];
  evidence: string[];
  impact: string;
}

// ── Search ─────────────────────────────────────────────────

export interface SearchResult {
  node_id: string;
  label: string;
  type: GraphNodeType;
  file_path: string | null;
  module: string | null;
  language: string | null;
}

export interface SearchResponse extends GraphContext {
  results: SearchResult[];
  total: number;
}

// ── Path tracing ───────────────────────────────────────────

export interface PathStep {
  node_id: string;
  label: string;
  type: GraphNodeType;
  file_path: string | null;
  relation_type: RelationType | null;
  evidence_class: EvidenceClass | null;
  plain_english: string;
}

export interface PathTraceResponse extends GraphContext {
  found: boolean;
  steps: PathStep[];
  message: string | null;
  max_depth?: number;
  symbols_truncated?: boolean;
  files_truncated?: boolean;
  relationships_truncated?: boolean;
  truncated?: boolean;
}

// ── Unused & orphaned components ───────────────────────────

export type UsageConfidence = "high" | "medium" | "low";

export type UsageCategory =
  | "unused_file"
  | "orphaned_module"
  | "unused_symbol"
  | "test_only_symbol"
  | "unused_dependency"
  | "unreachable_component";

export type UsageComponentType =
  | "file"
  | "module"
  | "function"
  | "method"
  | "class"
  | "interface"
  | "variable"
  | "dependency";

export interface UnusedFinding {
  component: string;
  component_type: UsageComponentType;
  name: string;
  file_path: string | null;
  start_line: number | null;
  end_line: number | null;
  category: UsageCategory;
  reason: string;
  incoming_references: number;
  outgoing_relationships: number;
  reachable_from_entry: boolean;
  commit_sha: string | null;
  evidence: string[];
  analyzer: string;
  confidence: UsageConfidence;
  limitations: string[];
  node_id: string | null;
}

export interface UnusedComponentsResponse extends GraphContext {
  status?: "no_snapshot";
  message?: string;
  summary: {
    files_scanned: number;
    supported_files: number;
    symbols_indexed: number;
    relationships_indexed: number;
    entry_points_found: number;
    unused_files: number;
    unused_symbols: number;
    test_only_symbols: number;
    orphaned_modules: number;
    high_confidence: number;
    findings_total: number;
    unused_dependencies?: number;
  };
  entry_points: Array<{ path: string; reason: string }>;
  findings: UnusedFinding[];
  reachable_files?: number;
  analysis_status: "complete" | "incomplete";
  limitations: string[];
  sym_truncated?: boolean;
  rel_truncated?: boolean;
  cached?: boolean;
}

// ── Visual constants ───────────────────────────────────────

export const NODE_TYPE_META: Record<
  GraphNodeType,
  { color: string; shape: string; icon: string; label: string }
> = {
  file: { color: "#60a5fa", shape: "rect", icon: "📄", label: "File" },
  module: { color: "#34d399", shape: "hexagon", icon: "📁", label: "Area" },
  class: { color: "#c084fc", shape: "rect", icon: "C", label: "Class" },
  function: { color: "#5eead4", shape: "rect", icon: "ƒ", label: "Function" },
  method: { color: "#67e8f9", shape: "rect", icon: "m", label: "Method" },
  interface: { color: "#fbbf24", shape: "rect", icon: "I", label: "Interface" },
  variable: { color: "#94a3b8", shape: "circle", icon: "v", label: "Variable" },
  endpoint: { color: "#f87171", shape: "rect", icon: "→", label: "API Endpoint" },
  import: { color: "#94a3b8", shape: "circle", icon: "↑", label: "Import" },
  database_model: { color: "#fb923c", shape: "rect", icon: "DB", label: "Database Model" },
  test: { color: "#84cc16", shape: "rect", icon: "✓", label: "Test" },
  config: { color: "#a78bfa", shape: "rect", icon: "⚙", label: "Configuration" },
  service: { color: "#22d3ee", shape: "hexagon", icon: "S", label: "Service" },
};

export const EDGE_TYPE_META: Record<
  RelationType,
  { label: string; color: string; dashed: boolean }
> = {
  contains: { label: "contains", color: "#475569", dashed: false },
  imports: { label: "imports", color: "#60a5fa", dashed: false },
  calls: { label: "calls", color: "#5eead4", dashed: false },
  references: { label: "references", color: "#94a3b8", dashed: false },
  implements: { label: "implements", color: "#c084fc", dashed: false },
  depends_on: { label: "depends on", color: "#fbbf24", dashed: false },
  exposes_api: { label: "exposes API", color: "#f87171", dashed: false },
  exposes: { label: "exposes", color: "#fb7185", dashed: false },
  tested_by: { label: "tested by", color: "#84cc16", dashed: false },
  tests: { label: "tests", color: "#84cc16", dashed: false },
  affected_by: { label: "affected by", color: "#fb7185", dashed: true },
  protected_by: { label: "protected by", color: "#22d3ee", dashed: false },
  reads_from: { label: "reads from", color: "#a78bfa", dashed: false },
  writes_to: { label: "writes to", color: "#fb923c", dashed: false },
  handles: { label: "handles", color: "#f472b6", dashed: false },
  modifies: { label: "modifies", color: "#fbbf24", dashed: false },
  introduces: { label: "introduces", color: "#34d399", dashed: false },
  removes: { label: "removes", color: "#f87171", dashed: false },
};

export const EVIDENCE_META: Record<EvidenceClass, { label: string; color: string }> = {
  statically_verified: { label: "Statically Verified", color: "#34d399" },
  inferred: { label: "Inferred", color: "#fbbf24" },
  unknown: { label: "Unknown", color: "#64748b" },
};
