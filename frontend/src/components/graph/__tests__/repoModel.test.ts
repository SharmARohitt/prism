import { describe, expect, it } from "vitest";
import type { ArchGraphData } from "@/lib/graphTypes";
import {
  buildRepoUniverseModel,
  classifyFile,
  computeFileBubbleDiameter,
  packFileBubbles,
} from "../repoModel";

describe("classifyFile", () => {
  it("classifies tests, configs, and source extensions deterministically", () => {
    expect(classifyFile("backend/tests/test_api.py", "python").category).toBe("test");
    expect(classifyFile("frontend/src/app/page.test.tsx", "typescript").category).toBe("test");
    expect(classifyFile("frontend/package.json", "json").category).toBe("config");
    expect(classifyFile("backend/prism/core/indexer.py", "python").category).toBe("python");
    expect(classifyFile("frontend/src/components/Navbar.tsx", "typescript").category).toBe("component");
    expect(classifyFile("frontend/src/lib/api.ts", "typescript").category).toBe("typescript");
  });
});

describe("packFileBubbles", () => {
  it("packs file bubbles without circle overlaps inside module container", () => {
    const files = Array.from({ length: 12 }, (_, i) => ({
      id: `file:mod/f${i}.py`,
      label: `f${i}.py`,
      type: "file" as const,
      file_path: `mod/f${i}.py`,
      language: "python",
      module: "mod",
      symbol_count: i * 4,
      incoming_count: i % 3,
      outgoing_count: (i + 1) % 4,
      change_count: 0,
      last_modified: null,
      is_security_sensitive: false,
      evidence_class: "statically_verified" as const,
      qualified_name: `mod/f${i}.py`,
      start_line: null,
      end_line: null,
      signature: null,
    }));

    const packed = packFileBubbles(files);
    expect(packed.items).toHaveLength(12);
    expect(packed.width).toBeGreaterThan(200);
    expect(packed.height).toBeGreaterThan(180);

    // Verify no two bubbles overlap
    for (let i = 0; i < packed.items.length; i++) {
      for (let j = i + 1; j < packed.items.length; j++) {
        const a = packed.items[i];
        const b = packed.items[j];
        const ax = a.x + a.diameter / 2;
        const ay = a.y + a.diameter / 2;
        const bx = b.x + b.diameter / 2;
        const by = b.y + b.diameter / 2;
        const dist = Math.hypot(ax - bx, ay - by);
        expect(dist).toBeGreaterThanOrEqual((a.diameter + b.diameter) / 2 - 1);
      }
    }
  });
});

describe("buildRepoUniverseModel", () => {
  it("builds modules, symbol breakdowns, and composition accurately from real graph payloads", () => {
    const fileGraph: ArchGraphData = {
      snapshot: null,
      branch: null,
      requested_commit_sha: null,
      level: "file",
      total_symbols: 3,
      total_files: 2,
      coverage: {
        languages_analyzed: ["python"],
        relationship_types: ["imports"],
        unsupported_files: 0,
        limitations: [],
      },
      nodes: [
        {
          id: "file:app/main.py",
          label: "main.py",
          type: "file",
          file_path: "app/main.py",
          language: "python",
          module: "app",
          symbol_count: 2,
          incoming_count: 0,
          outgoing_count: 1,
          change_count: 0,
          last_modified: null,
          is_security_sensitive: false,
          evidence_class: "statically_verified",
          qualified_name: "app/main.py",
          start_line: null,
          end_line: null,
          signature: null,
        },
        {
          id: "file:tests/test_main.py",
          label: "test_main.py",
          type: "file",
          file_path: "tests/test_main.py",
          language: "python",
          module: "tests",
          symbol_count: 1,
          incoming_count: 0,
          outgoing_count: 1,
          change_count: 0,
          last_modified: null,
          is_security_sensitive: false,
          evidence_class: "statically_verified",
          qualified_name: "tests/test_main.py",
          start_line: null,
          end_line: null,
          signature: null,
        },
      ],
      edges: [
        {
          id: "e1",
          source: "file:tests/test_main.py",
          target: "file:app/main.py",
          relation_type: "imports",
          evidence_class: "statically_verified",
          line_number: 1,
          source_file: "tests/test_main.py",
          target_file: "app/main.py",
          source_symbol: null,
          target_symbol: null,
          evidence: null,
          relationship_count: 1,
        },
      ],
    };

    const symbolGraph: ArchGraphData = {
      ...fileGraph,
      level: "symbol",
      edges: [],
      nodes: [
        {
          id: "symbol:1:c1",
          label: "AppService",
          type: "class",
          file_path: "app/main.py",
          language: "python",
          module: "app",
          symbol_count: 1,
          incoming_count: 0,
          outgoing_count: 0,
          change_count: 0,
          last_modified: null,
          is_security_sensitive: false,
          evidence_class: "statically_verified",
          qualified_name: "AppService",
          start_line: 10,
          end_line: 30,
          signature: "class AppService",
        },
        {
          id: "symbol:1:m1",
          label: "run",
          type: "method",
          file_path: "app/main.py",
          language: "python",
          module: "app",
          symbol_count: 1,
          incoming_count: 0,
          outgoing_count: 0,
          change_count: 0,
          last_modified: null,
          is_security_sensitive: false,
          evidence_class: "statically_verified",
          qualified_name: "AppService.run",
          start_line: 12,
          end_line: 20,
          signature: "def run(self)",
        },
        {
          id: "symbol:1:f1",
          label: "test_run",
          type: "function",
          file_path: "tests/test_main.py",
          language: "python",
          module: "tests",
          symbol_count: 1,
          incoming_count: 0,
          outgoing_count: 0,
          change_count: 0,
          last_modified: null,
          is_security_sensitive: false,
          evidence_class: "statically_verified",
          qualified_name: "test_run",
          start_line: 1,
          end_line: 5,
          signature: "def test_run()",
        },
      ],
    };

    const model = buildRepoUniverseModel({
      overview: null,
      moduleGraph: null,
      fileGraph,
      symbolGraph,
    });

    expect(model.modules).toHaveLength(2);
    expect(model.insights.totalFiles).toBe(2);
    expect(model.insights.totalDirectories).toBe(2);
    expect(model.insights.classCount).toBe(1);
    expect(model.insights.methodCount).toBe(1);
    expect(model.insights.functionCount).toBe(1);
    expect(model.insights.sourceFileCount).toBe(1);
    expect(model.insights.testFileCount).toBe(1);
    expect(model.insights.sourceBytes).toBeNull();
    expect(computeFileBubbleDiameter(fileGraph.nodes[0])).toBeGreaterThan(
      computeFileBubbleDiameter(fileGraph.nodes[1]),
    );
  });
});
