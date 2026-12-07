import type {
  ArchGraphData,
  ArchGraphEdge,
  ArchGraphNode,
  GraphNodeType,
  RelationType,
} from "@/lib/graphTypes";
import type { RepositoryOverview } from "@/lib/api";

// ── File Extension & Category Visual Encoding ────────────────

export type FileCategory =
  | "python"
  | "typescript"
  | "component"
  | "javascript"
  | "test"
  | "config"
  | "data"
  | "style"
  | "docs"
  | "source"
  | "other";

export interface FileEncoding {
  category: FileCategory;
  label: string;
  badge: string;
  color: string;
}

export const FILE_CATEGORY_META: Record<FileCategory, FileEncoding> = {
  python: { category: "python", label: "Python", badge: "PY", color: "#397EED" },
  typescript: { category: "typescript", label: "TypeScript", badge: "TS", color: "#075EE8" },
  component: { category: "component", label: "React / UI", badge: "TSX", color: "#18BDA9" },
  javascript: { category: "javascript", label: "JavaScript", badge: "JS", color: "#FFAD16" },
  test: { category: "test", label: "Test", badge: "TEST", color: "#34B965" },
  config: { category: "config", label: "Config", badge: "CFG", color: "#9462FF" },
  data: { category: "data", label: "Data / Schema", badge: "DB", color: "#B22020" },
  style: { category: "style", label: "Styles", badge: "CSS", color: "#ED1B24" },
  docs: { category: "docs", label: "Docs", badge: "DOC", color: "#87888A" },
  source: { category: "source", label: "Source", badge: "SRC", color: "#18BDA9" },
  other: { category: "other", label: "Other", badge: "FILE", color: "#696B6F" },
};

const CONFIG_BASENAMES = new Set([
  "package.json",
  "package-lock.json",
  "tsconfig.json",
  "pyproject.toml",
  "requirements.txt",
  "requirements-dev.txt",
  "dockerfile",
  "makefile",
  ".gitignore",
  ".env.example",
]);

export function getFileExtension(path: string | null | undefined): string {
  if (!path) return "";
  const name = path.split("/").pop() ?? "";
  const idx = name.lastIndexOf(".");
  if (idx <= 0) return "";
  return name.slice(idx + 1).toLowerCase();
}

export function classifyFile(path: string | null | undefined, language?: string | null): FileEncoding {
  const safePath = (path ?? "").toLowerCase();
  const name = safePath.split("/").pop() ?? "";
  const ext = getFileExtension(safePath);

  // Tests take precedence so test files stand out immediately in module bubbles
  if (
    safePath.includes("/tests/") ||
    safePath.includes("/test/") ||
    safePath.includes("/__tests__/") ||
    name.startsWith("test_") ||
    name.includes(".test.") ||
    name.includes(".spec.") ||
    name.endsWith("_test.go") ||
    name.endsWith("_test.py")
  ) {
    return FILE_CATEGORY_META.test;
  }

  if (
    CONFIG_BASENAMES.has(name) ||
    name.startsWith("next.config.") ||
    name.startsWith("tailwind.config.") ||
    name.startsWith("postcss.config.") ||
    name.startsWith("vitest.config.") ||
    ["json", "yml", "yaml", "toml", "ini", "cfg", "env", "lock"].includes(ext)
  ) {
    return FILE_CATEGORY_META.config;
  }

  if (ext === "py" || ext === "pyi") return FILE_CATEGORY_META.python;
  if (ext === "tsx" || ext === "jsx") return FILE_CATEGORY_META.component;
  if (ext === "ts" || ext === "mts" || ext === "cts") return FILE_CATEGORY_META.typescript;
  if (ext === "js" || ext === "mjs" || ext === "cjs") return FILE_CATEGORY_META.javascript;
  if (["sql", "prisma", "graphql", "gql"].includes(ext)) return FILE_CATEGORY_META.data;
  if (["css", "scss", "sass", "less"].includes(ext)) return FILE_CATEGORY_META.style;
  if (["md", "mdx", "rst", "txt"].includes(ext)) return FILE_CATEGORY_META.docs;

  if (language) {
    const langLower = language.toLowerCase();
    if (langLower === "python") return FILE_CATEGORY_META.python;
    if (langLower === "typescript") return FILE_CATEGORY_META.typescript;
    if (langLower === "javascript") return FILE_CATEGORY_META.javascript;
    return {
      ...FILE_CATEGORY_META.source,
      label: language,
      badge: ext ? ext.toUpperCase().slice(0, 4) : language.slice(0, 3).toUpperCase(),
    };
  }

  if (ext) {
    return {
      ...FILE_CATEGORY_META.other,
      badge: ext.toUpperCase().slice(0, 4),
    };
  }

  return FILE_CATEGORY_META.other;
}

// ── Repository Universe Model ────────────────────────────────

export interface SymbolItem {
  node: ArchGraphNode;
  kind: GraphNodeType;
  parentClassId?: string;
}

export interface ModuleSummary {
  id: string; // mod:<path>
  name: string; // short directory name
  path: string; // full module path
  files: ArchGraphNode[];
  fileCount: number;
  symbolCount: number;
  classCount: number;
  functionCount: number;
  methodCount: number;
  incomingCount: number;
  outgoingCount: number;
  isSecuritySensitive: boolean;
  isChanged: boolean;
  dominantColor: string;
  dominantCategory: FileCategory;
  languages: string[];
}

export interface CategoryDistributionItem {
  category: FileCategory;
  label: string;
  color: string;
  count: number;
  percentage: number;
}

export interface RepoInsightsSummary {
  totalFiles: number;
  totalDirectories: number;
  totalSymbols: number;
  totalRelationships: number;
  sourceBytes: number | null;
  classCount: number;
  functionCount: number;
  methodCount: number;
  interfaceCount: number;
  endpointCount: number;
  symbolCountsPartial: boolean;
  symbolSampleSize: number;
  sourceFileCount: number;
  testFileCount: number;
  configDocsCount: number;
  categoryDistribution: CategoryDistributionItem[];
  largestModules: ModuleSummary[];
  mostConnectedFiles: ArchGraphNode[];
  mostSymbolDenseFiles: ArchGraphNode[];
  availableRelationTypes: RelationType[];
}

export interface RepoUniverseModel {
  modules: ModuleSummary[];
  moduleById: Map<string, ModuleSummary>;
  fileById: Map<string, ArchGraphNode>;
  fileByPath: Map<string, ArchGraphNode>;
  symbolsByFilePath: Map<string, ArchGraphNode[]>;
  symbolById: Map<string, ArchGraphNode>;
  fileEdges: ArchGraphEdge[];
  moduleEdges: ArchGraphEdge[];
  symbolEdges: ArchGraphEdge[];
  insights: RepoInsightsSummary;
}

export function buildRepoUniverseModel(params: {
  overview: RepositoryOverview | null;
  moduleGraph: ArchGraphData | null;
  fileGraph: ArchGraphData | null;
  symbolGraph: ArchGraphData | null;
}): RepoUniverseModel {
  const { overview, moduleGraph, fileGraph, symbolGraph } = params;

  const fileNodes = fileGraph?.nodes ?? [];
  const fileById = new Map<string, ArchGraphNode>();
  const fileByPath = new Map<string, ArchGraphNode>();
  for (const f of fileNodes) {
    fileById.set(f.id, f);
    if (f.file_path) fileByPath.set(f.file_path, f);
  }

  // Group indexed symbols by file path and count by symbol_type
  const symbolsByFilePath = new Map<string, ArchGraphNode[]>();
  const symbolById = new Map<string, ArchGraphNode>();
  let classCount = 0;
  let functionCount = 0;
  let methodCount = 0;
  let interfaceCount = 0;
  let endpointCount = 0;

  for (const sym of symbolGraph?.nodes ?? []) {
    symbolById.set(sym.id, sym);
    if (sym.type === "class") classCount += 1;
    else if (sym.type === "function") functionCount += 1;
    else if (sym.type === "method") methodCount += 1;
    else if (sym.type === "interface") interfaceCount += 1;
    else if (sym.type === "endpoint") endpointCount += 1;

    if (sym.file_path) {
      const list = symbolsByFilePath.get(sym.file_path) ?? [];
      list.push(sym);
      symbolsByFilePath.set(sym.file_path, list);
    }
  }

  for (const list of symbolsByFilePath.values()) {
    list.sort((a, b) => (a.start_line ?? 0) - (b.start_line ?? 0) || a.label.localeCompare(b.label));
  }

  // Group files into modules
  const filesByModule = new Map<string, ArchGraphNode[]>();
  for (const file of fileNodes) {
    const modPath = file.module || "(project root)";
    const list = filesByModule.get(modPath) ?? [];
    list.push(file);
    filesByModule.set(modPath, list);
  }

  // Merge module-level counts & edge counts from moduleGraph when available
  const modGraphByPath = new Map<string, ArchGraphNode>();
  for (const m of moduleGraph?.nodes ?? []) {
    if (m.module) modGraphByPath.set(m.module, m);
  }

  const modules: ModuleSummary[] = [];
  const moduleKeys = new Set<string>([
    ...filesByModule.keys(),
    ...modGraphByPath.keys(),
  ]);

  for (const modPath of moduleKeys) {
    const files = filesByModule.get(modPath) ?? [];
    const modNode = modGraphByPath.get(modPath);

    let modClasses = 0;
    let modFunctions = 0;
    let modMethods = 0;
    let symTotal = 0;
    let isSec = Boolean(modNode?.is_security_sensitive);
    let isChanged = false;
    const catCounts = new Map<FileCategory, number>();
    const langs = new Set<string>();

    for (const f of files) {
      symTotal += f.symbol_count ?? 0;
      if (f.is_security_sensitive) isSec = true;
      if (f.is_changed) isChanged = true;
      if (f.language) langs.add(f.language);

      const enc = classifyFile(f.file_path, f.language);
      catCounts.set(enc.category, (catCounts.get(enc.category) ?? 0) + 1);

      const syms = f.file_path ? symbolsByFilePath.get(f.file_path) ?? [] : [];
      for (const s of syms) {
        if (s.type === "class") modClasses += 1;
        else if (s.type === "function") modFunctions += 1;
        else if (s.type === "method") modMethods += 1;
      }
    }

    if (modNode?.language) {
      modNode.language.split(",").forEach((l) => {
        const trimmed = l.trim();
        if (trimmed) langs.add(trimmed);
      });
    }

    // Dominant category color for the module container
    let dominantCategory: FileCategory = "source";
    let maxCat = -1;
    for (const [cat, cnt] of catCounts.entries()) {
      // Prefer code categories over test/docs when close, unless module is primarily tests/config
      const weighted = cat === "docs" || cat === "other" ? cnt * 0.6 : cnt;
      if (weighted > maxCat) {
        maxCat = weighted;
        dominantCategory = cat;
      }
    }

    const shortName = modPath === "(project root)"
      ? "Project root"
      : modPath.split("/").filter(Boolean).pop() ?? modPath;

    modules.push({
      id: modNode?.id ?? `mod:${modPath}`,
      name: shortName,
      path: modPath,
      files: [...files].sort(
        (a, b) =>
          (b.symbol_count ?? 0) + (b.incoming_count + b.outgoing_count) -
            ((a.symbol_count ?? 0) + (a.incoming_count + a.outgoing_count)) ||
          a.label.localeCompare(b.label),
      ),
      fileCount: files.length || modNode?.file_count || 0,
      symbolCount: symTotal || modNode?.symbol_count || 0,
      classCount: modClasses,
      functionCount: modFunctions,
      methodCount: modMethods,
      incomingCount: modNode?.incoming_count ?? 0,
      outgoingCount: modNode?.outgoing_count ?? 0,
      isSecuritySensitive: isSec,
      isChanged,
      dominantColor: FILE_CATEGORY_META[dominantCategory].color,
      dominantCategory,
      languages: Array.from(langs).sort(),
    });
  }

  modules.sort(
    (a, b) =>
      b.fileCount - a.fileCount ||
      b.symbolCount - a.symbolCount ||
      a.path.localeCompare(b.path),
  );

  const moduleById = new Map<string, ModuleSummary>(modules.map((m) => [m.id, m]));

  // Category & test-vs-source distribution across all files
  const totalCatCounts = new Map<FileCategory, number>();
  let testFileCount = 0;
  let configDocsCount = 0;
  let sourceFileCount = 0;

  for (const f of fileNodes) {
    const enc = classifyFile(f.file_path, f.language);
    totalCatCounts.set(enc.category, (totalCatCounts.get(enc.category) ?? 0) + 1);
    if (enc.category === "test") testFileCount += 1;
    else if (enc.category === "config" || enc.category === "docs" || enc.category === "other") {
      configDocsCount += 1;
    } else {
      sourceFileCount += 1;
    }
  }

  const denom = Math.max(fileNodes.length, 1);
  const categoryDistribution: CategoryDistributionItem[] = Array.from(totalCatCounts.entries())
    .map(([category, count]) => ({
      category,
      label: FILE_CATEGORY_META[category].label,
      color: FILE_CATEGORY_META[category].color,
      count,
      percentage: Math.round((count / denom) * 1000) / 10,
    }))
    .sort((a, b) => b.count - a.count);

  const mostConnectedFiles = [...fileNodes]
    .filter((f) => f.incoming_count + f.outgoing_count > 0)
    .sort(
      (a, b) =>
        b.incoming_count + b.outgoing_count - (a.incoming_count + a.outgoing_count) ||
        b.symbol_count - a.symbol_count,
    )
    .slice(0, 8);

  const mostSymbolDenseFiles = [...fileNodes]
    .filter((f) => f.symbol_count > 0)
    .sort((a, b) => b.symbol_count - a.symbol_count)
    .slice(0, 8);

  const relTypes = new Set<RelationType>();
  for (const e of fileGraph?.edges ?? []) relTypes.add(e.relation_type);
  for (const e of moduleGraph?.edges ?? []) relTypes.add(e.relation_type);
  for (const e of symbolGraph?.edges ?? []) relTypes.add(e.relation_type);

  const totalFiles = overview?.total_files ?? fileGraph?.total_files ?? fileNodes.length;
  const totalSymbols = overview?.total_symbols ?? fileGraph?.total_symbols ?? symbolGraph?.total_symbols ?? 0;
  const totalRelationships =
    overview?.total_relationships ??
    Math.max((fileGraph?.edges ?? []).length, (symbolGraph?.edges ?? []).length);

  const symbolSampleSize = (symbolGraph?.nodes ?? []).length;
  const symbolCountsPartial = Boolean(
    symbolGraph?.nodes_truncated ||
      symbolGraph?.symbols_truncated ||
      (totalSymbols > 0 && symbolSampleSize < totalSymbols),
  );

  return {
    modules,
    moduleById,
    fileById,
    fileByPath,
    symbolsByFilePath,
    symbolById,
    fileEdges: fileGraph?.edges ?? [],
    moduleEdges: moduleGraph?.edges ?? [],
    symbolEdges: symbolGraph?.edges ?? [],
    insights: {
      totalFiles,
      totalDirectories: modules.length,
      totalSymbols,
      totalRelationships,
      sourceBytes: overview?.storage?.source_bytes ?? null,
      classCount,
      functionCount,
      methodCount,
      interfaceCount,
      endpointCount,
      symbolCountsPartial,
      symbolSampleSize,
      sourceFileCount,
      testFileCount,
      configDocsCount,
      categoryDistribution,
      largestModules: modules.slice(0, 8),
      mostConnectedFiles,
      mostSymbolDenseFiles,
      availableRelationTypes: Array.from(relTypes).sort(),
    },
  };
}

// ── Bubble Sizing & Circle Packing ───────────────────────────

export function computeFileBubbleDiameter(node: ArchGraphNode): number {
  const sym = Math.max(0, node.symbol_count ?? 0);
  const deg = (node.incoming_count ?? 0) + (node.outgoing_count ?? 0);
  const raw = 58 + Math.sqrt(sym) * 7.5 + Math.min(deg, 14) * 1.4;
  return Math.round(Math.min(108, Math.max(58, raw)));
}

export function computeCollapsedModuleDiameter(mod: ModuleSummary): number {
  const raw = 128 + Math.sqrt(Math.max(1, mod.fileCount)) * 18 + Math.sqrt(mod.symbolCount) * 2.2;
  return Math.round(Math.min(230, Math.max(128, raw)));
}

export interface PackedCircle {
  id: string;
  x: number; // top-left relative to bounding box
  y: number; // top-left relative to bounding box
  diameter: number;
}

export interface PackedBubbleGroup {
  items: PackedCircle[];
  width: number;
  height: number;
}

/**
 * Deterministic spiral circle packing.
 * Places larger bubbles near the center and spirals outward so there are zero
 * overlaps inside a compact circular/rounded module container.
 */
export function packFileBubbles(
  files: ArchGraphNode[],
  headerHeight = 46,
  padding = 22,
  gap = 12,
): PackedBubbleGroup {
  if (files.length === 0) {
    return { items: [], width: 170, height: 150 };
  }

  const sorted = [...files]
    .map((f) => ({ id: f.id, d: computeFileBubbleDiameter(f) }))
    .sort((a, b) => b.d - a.d || a.id.localeCompare(b.id));

  const placed: Array<{ id: string; cx: number; cy: number; r: number }> = [];

  for (let idx = 0; idx < sorted.length; idx++) {
    const item = sorted[idx];
    const r = item.d / 2;

    if (idx === 0) {
      placed.push({ id: item.id, cx: 0, cy: 0, r });
      continue;
    }

    // Golden-angle spiral outward until no collision
    let angle = idx * 2.399963229728653;
    let dist = r + placed[0].r + gap;
    let bestX = 0;
    let bestY = 0;

    for (let step = 0; step < 600; step++) {
      const candX = Math.cos(angle) * dist;
      const candY = Math.sin(angle) * dist;
      let collides = false;
      for (let j = 0; j < placed.length; j++) {
        const other = placed[j];
        const minDist = r + other.r + gap;
        const dx = candX - other.cx;
        const dy = candY - other.cy;
        if (dx * dx + dy * dy < minDist * minDist) {
          collides = true;
          break;
        }
      }
      if (!collides) {
        bestX = candX;
        bestY = candY;
        break;
      }
      angle += 0.36;
      dist += 1.65;
    }

    placed.push({ id: item.id, cx: bestX, cy: bestY, r });
  }

  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const p of placed) {
    minX = Math.min(minX, p.cx - p.r);
    minY = Math.min(minY, p.cy - p.r);
    maxX = Math.max(maxX, p.cx + p.r);
    maxY = Math.max(maxY, p.cy + p.r);
  }

  const contentW = maxX - minX;
  const contentH = maxY - minY;
  // Keep container gracefully balanced (near-square / slightly circular feel)
  const width = Math.max(210, Math.ceil(contentW + padding * 2));
  const height = Math.max(180, Math.ceil(contentH + headerHeight + padding * 2));
  const offsetX = (width - contentW) / 2 - minX;
  const offsetY = headerHeight + (height - headerHeight - contentH) / 2 - minY;

  return {
    items: placed.map((p) => ({
      id: p.id,
      x: Math.round(p.cx - p.r + offsetX),
      y: Math.round(p.cy - p.r + offsetY),
      diameter: Math.round(p.r * 2),
    })),
    width,
    height,
  };
}
