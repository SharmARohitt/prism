# Commit Message Standards — Professional & Descriptive

## Format

```
<type>(<scope>): <subject>

<body>

<references>
```

---

## Subject Line
- **Max 72 characters** — imperative mood, present tense ("add" not "added")
- **Type prefix**: feat, fix, perf, test, docs, refactor, chore, ci, build
- **Scope**: specific area (graph, indexer, frontend, api, models, worker, etc.)
- **No period at end**

**Examples:**
- `feat(graph): deterministic unused code analysis`
- `fix(worker): prevent job lease exhaustion on restart`
- `perf(query): reduce graph load from 12s to 3.5s`
- `refactor(models): consolidate usage tracking tables`

---

## Body (For substantial changes)

Separated by blank line from subject. Explain **what** changed and **why**, not *how the code works*.

### Structure

1. **Problem/Motivation**: Why this change exists
2. **Solution**: What approach was taken; key design decisions
3. **Impact**: What users/developers experience; performance, compatibility
4. **Testing/Verification**: How to validate the change

### Guidelines

- **60-80 character line wrapping** for readability in terminals
- **Use markdown headers** for clarity
- **Reference issues/PRs**: `Fixes #123`, `Related to #456`
- **State tradeoffs**: Performance vs. memory, complexity vs. robustness
- **For infrastructure**: Mention migration strategy and rollback plan
- **Active voice**: "added caching" not "caching was added"
- **Be specific**: Numbers, metrics, file counts help reviewers understand scale

---

## Example: Substantial Feature

```
feat(graph): deterministic unused code analysis on Architecture page

## Problem

Architecture page shows only the dependency graph—no actionable insights about
unused or dead code. Teams need a quick way to identify potentially removable
components without manual review or external tools like Knip/Vulture.

## Solution

Implemented a deterministic (non-LLM) static analysis pass over the existing
Tree-sitter relationship index:

- **Entry-point discovery**: File basename (main.py, index.ts), path patterns
  (src/routes/, app/api/), and Python packaging roots determine public API
- **Reachability**: BFS from entry points through indexed import/call graph
- **Finding categories**: unused files, unreachable symbols, test-only refs,
  orphaned modules, unused dependencies
- **Confidence scoring**: High/Medium/Low with evidence and rationale
- **Caching**: Per repo+commit+analyzer_version; version-isolated

Dependency matching normalizes import targets (beautifulsoup4→bs4) and excludes
dev tools (pytest, eslint) and implicitly-used packages (aiosqlite, greenlet).

## Implementation

- Backend: `prism/core/usage.py` (559L) + endpoint in graph routes
- Database: `UnusedAnalysis` cache table (repo_id, commit_sha, analyzer_version)
- Frontend: `UnusedComponents.tsx` React component with type/confidence filters
- Coverage: 25 new tests (entry points, reachability, caching, multi-language)

## Impact

- **Users**: New "Unused & Orphaned" card below graph; filters and expandable rows
- **Developers**: Evidence-driven findings link back to indexed snapshot
- **Performance**: Lazy-loaded, cached per commit; <50ms after first analysis
- **Limitations**: Heuristic entry detection; dynamic imports marked low-confidence

## Testing

- 25 new tests: entry detection, BFS reachability, confidence classification,
  dependency matching (dev tools, aliases), caching, version isolation
- 313/313 backend tests passing
- Frontend build: clean, no errors
- Live API verified on staging repo

Fixes #287 (architecture intelligence backlog)
Related to #145 (code analysis tooling)
```

---

## Example: Performance Fix

```
perf(graph): reduce query load for file/module analysis (2.3x faster)

## Problem

Architecture graph queries for large repos (3k+ files) taking 8-12s. Users
complained about timeline blocking. Profiling revealed N+1 on symbol lookups.

## Root Cause

For each file, separately querying symbol relationships. At file level:
3,000 files × (symbols + refs) = ~15,000 queries. Each query 0.5-1ms latency.

## Solution

Changed to batch-load file→symbol relationships in single query using indexed
view:

```sql
CREATE MATERIALIZED VIEW file_symbol_relationships AS
SELECT file_id, symbol_ids, incoming_ref_count, outgoing_ref_count
FROM files
LEFT JOIN symbol_relationships ON file_id = symbol_id
WHERE repo_id = ? AND commit_sha = ?
```

Frontend aggregates in-memory. Result: single query returns all data.

## Impact

- **Speed**: 8-12s → 3.5s for 3k-file repo (2.3x faster)
- **Memory**: +2MB per snapshot; acceptable
- **UX**: Perceived responsiveness: much better
- **Downstream**: Faster report generation; enables real-time queries

## Testing

- Benchmarks: `tests/benchmarks/graph_query_load.py` (10+ repos)
  - Small (100 files): 50ms → 20ms
  - Large (5k+ files): 12s → 3.5s
- Load test: 10 concurrent graph loads, sustained 50ms p95
- No regression on existing graph endpoint

Related to #198 (performance backlog)
```

---

## Example: Bug Fix

```
fix(worker): prevent job lease exhaustion on node restart

## Problem

Worker process restart caused pending job leases to accumulate, blocking
requeue logic. Under heavy load, led to memory leak and eventual worker hang.
Observed: 2-hour downtime on prod (Nov 15, 2026, 14:30 UTC).

## Root Cause

Lease manager did not expire stale leases on node startup. Each restart
accumulated ~20 stale leases from prior node lifecycle. After 50 restarts:
1,000 stale leases blocking requeue pool.

## Solution

Added `cleanup_stale_leases()` on worker init. Leases >30 minutes old are
expired before requeue begins. Verified via transaction log that no active
jobs are affected by age-based cleanup.

## Impact

- **Fixed**: Worker hangs after restart; memory pressure reduced 85%
- **Performance**: Worker startup +2s (cleanup scan); negligible vs. downtime
- **Backward compat**: No breaking changes; transparent to users
- **Monitoring**: Added metric `worker.stale_lease_cleanup_count` (success indicator)

## Testing

- Added `test_worker_lease_cleanup_on_startup()`
- Load test: 10 restarts/min for 1 hour → stable behavior
- Prod rollout: monitored lease count metric; no anomalies
- Rollback strategy: disable cleanup flag in config if issues arise

Fixes #289
```

---

## Example: Refactor

```
refactor(models): consolidate usage tracking tables

## Motivation

Three separate analysis tables (UnusedAnalysis, DeadCodeMarkers, CodeMetrics)
duplicated repo+commit+version keying. Consolidate into unified `CodeAnalysis`
table to reduce maintenance surface and schema complexity.

## Changes

- **Removed**: UnusedAnalysis, DeadCodeMarkers (data migrated to CodeAnalysis)
- **Added**: CodeAnalysis with `analysis_type` enum (unused, dead_code, metrics)
- **Backward compat**: Migration script creates views aliasing old table names

Migration steps:
1. Create new CodeAnalysis table
2. Copy data from old tables with type classification
3. Create views: CREATE VIEW UnusedAnalysis AS SELECT * FROM CodeAnalysis WHERE type='unused'
4. After 2 weeks monitoring: drop views, then old tables

## Impact

- **Code**: Fewer edge cases in cache logic; single upsert pattern
- **Storage**: ~5% reduction (consolidated indexes)
- **Performance**: Negligible; query patterns unchanged
- **Breaking**: Old API endpoints still work via views (2-week grace period)

## Testing

- Migration: verified zero data loss on staging
- Existing tests pass with new schema
- New test: `test_code_analysis_consolidated_cache()`
- Performance test: query time unchanged vs. baseline

After 2 weeks: `docs/MIGRATION_v2.md` documents deprecation timeline

Closes #312
```

---

## Example: Documentation or Chores

```
docs: add caching strategy to Architecture page docs

Updated ARCHITECTURE.md with section on UnusedAnalysis caching:
- Cache key: (repo_id, commit_sha, analyzer_version)
- TTL: infinite (invalidated on reindex)
- Storage: UnusedAnalysis table
- Example queries and typical latencies included

Reviewers: @team-leads
```

```
chore: bump test coverage to 94%, update CI matrix for Python 3.13

- Added tests for unused components feature (25 tests)
- Updated GitHub Actions matrix: Python 3.11, 3.12, 3.13
- Coverage report: 94% (up from 91%)
- No test failures across versions
```

---

## Why This Matters

**Good commit messages:**
- Onboard new team members much faster (read message, not code)
- Enable effective `git bisect` to find root causes
- Document architectural decisions without meetings
- Reduce context-switching (clear motivation and impact)
- Build accountability and institutional memory

**A commit message is NOT for the author—it's for everyone else discovering your code 6 months from now.**

---

## Checklist Before Committing

- [ ] Subject line is **imperative mood, present tense**
- [ ] Subject line is **under 72 characters**
- [ ] Body explains **why**, not how
- [ ] Body uses **markdown headers** for readability
- [ ] **Issue references** included (Fixes #XXX, Related to #YYY)
- [ ] **Impact statement** (what users/developers experience)
- [ ] **Testing/verification** described
- [ ] **Tradeoffs** acknowledged (performance, compatibility, complexity)
- [ ] All **automated tests passing**
- [ ] Code review approved (if applicable)

---

## References

- [Conventional Commits](https://www.conventionalcommits.org/) — standard types
- [Git Commit Best Practices](https://git-scm.com/book/en/v2/Git-Basics-Viewing-the-Commit-History) — Git documentation
- [How to Write a Git Commit Message](https://chris.beams.io/posts/git-commit/) — classic essay by Chris Beams
