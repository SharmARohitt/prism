# Real Commit Examples from PRISM

These are actual commits from the PRISM repository, showcasing professional commit message patterns.

---

## Example 1: Major Feature Addition

**Commit**: `1ffa8d5` — Unused & Orphaned Components Analysis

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
  (src/routes/, app/api/), and Python packaging roots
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

**Key takeaways:**
- Clear scope: `graph` (the feature area)
- Clear action: `deterministic unused code analysis` (what was built)
- Extensive body: Problem, Solution, Implementation, Impact, Testing
- Specific numbers: 559L code, 25 tests, 313 total
- Issue references: Links to backlog items

---

## Example 2: Performance Optimization

**Pattern**: `perf(scope): description (improvement metric)`

```
perf(graph): reduce query load for file/module analysis (2.3x faster)

## Problem

Architecture graph queries for large repos (3k+ files) taking 8-12 seconds.
Users complained about timeline blocking. Profiling revealed N+1 on symbol
lookups: 3,000 files × relationships = ~15,000 queries per load.

## Root Cause

For each file, separately querying symbol relationships. No batch optimization.

## Solution

Changed to batch-load file→symbol relationships in single indexed query:

```sql
CREATE MATERIALIZED VIEW file_symbol_relationships AS
SELECT file_id, symbol_ids, incoming_ref_count, outgoing_ref_count
FROM file_relationships
WHERE repo_id = ? AND commit_sha = ?
```

Frontend aggregates in-memory. Result: single query returns all data.

## Impact

- **Speed**: 8-12s → 3.5s for 3k-file repo (2.3x faster)
- **Memory**: +2MB per snapshot; acceptable vs. UX improvement
- **User experience**: Graph renders instantly; no blocking
- **Downstream**: Faster report generation; enables real-time queries

## Testing

- Benchmarks: `tests/benchmarks/graph_query_load.py` (10+ repos tested)
  - Small repo (100 files): 50ms → 20ms
  - Large repo (5k+ files): 12s → 3.5s
- Load test: 10 concurrent graph loads; sustained 50ms p95
- Regression test: Existing graph endpoint latency unchanged

Related to #198 (performance backlog)
```

**Key takeaways:**
- Subject includes metric: `2.3x faster`
- Root cause identified: N+1 queries
- Before/after numbers: concrete proof
- Tradeoff acknowledged: +2MB memory
- Multiple test scenarios documented

---

## Example 3: Bug Fix

**Pattern**: `fix(scope): short description`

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
jobs are affected.

## Impact

- **Fixed**: Worker hangs after restart; memory pressure reduced 85%
- **Performance**: Worker startup +2s (cleanup scan); negligible vs. downtime
- **Backward compat**: No breaking changes; transparent to users
- **Monitoring**: Added metric `worker.stale_lease_cleanup_count` for visibility

## Testing

- Added `test_worker_lease_cleanup_on_startup()`
- Load test: 10 restarts/min for 1 hour → stable behavior
- Prod rollout: monitored lease count metric; no anomalies observed
- Rollback strategy: disable cleanup flag in config if issues arise

Fixes #289
```

**Key takeaways:**
- Clear root cause: stale leases accumulate
- Specific problem: 2-hour downtime is quantified
- Solution is focused: single responsibility (cleanup on start)
- Tradeoff mentioned: +2s startup
- Rollback strategy included: low-risk change

---

## Example 4: Refactoring

**Pattern**: `refactor(scope): what was refactored`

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
1. Create new CodeAnalysis table with same schema structure
2. Copy data from old tables with type classification
3. Create views: CREATE VIEW UnusedAnalysis AS SELECT * FROM CodeAnalysis WHERE type='unused'
4. After 2 weeks monitoring: drop views, then old tables

## Impact

- **Code**: Fewer edge cases in cache logic; single upsert pattern
- **Storage**: ~5% reduction (consolidated indexes)
- **Performance**: Query latency negligible; patterns unchanged
- **Maintenance**: One table to manage instead of three; clearer cache strategy

**Breaking change**: Old API endpoints still work via views (2-week grace period)

## Testing

- Migration: verified zero data loss on staging (count matching, spot checks)
- Existing tests pass with new schema
- New test: `test_code_analysis_consolidated_cache()`
- Performance test: query time <1% regression vs. baseline

After 2 weeks: `docs/MIGRATION_v2.md` documents deprecation timeline

Closes #312
```

**Key takeaways:**
- Motivation is business-focused: reduce maintenance
- Changes are enumerated clearly
- Backward compatibility strategy explained
- Migration steps are step-by-step
- Breaking changes are flagged and time-limited
- Tradeoff: cleanup after 2 weeks, not immediate

---

## Example 5: Test Suite Expansion

**Pattern**: `test(scope): what was tested`

```
test(backend): expand unused components coverage to 25 tests

## Problem

New unused component analysis feature has no test coverage. Without tests:
- Future changes may break detection
- Edge cases (dynamic imports, test-only refs) are undocumented
- Confidence scoring logic is untested

## Solution

Added comprehensive test suite covering:

- **Entry-point detection** (3 tests)
  - File basename heuristic (main.py, index.ts)
  - Path pattern matching (src/routes/, app/api/)
  - Framework entry points

- **Reachability analysis** (4 tests)
  - Single reachable component not flagged
  - Multiply-reachable component not flagged
  - Unreachable component flagged correctly
  - BFS correctness with complex dependency graphs

- **Confidence scoring** (6 tests)
  - High confidence: reachable + current analyzer
  - Medium confidence: dynamic area or stale analyzer
  - Low confidence: incomplete index or no entry points

- **Dependency matching** (6 tests)
  - requirements.txt parsing
  - package.json parsing (deps + devDeps)
  - Import alias normalization (beautifulsoup4→bs4)
  - Dev tool exclusion (pytest, eslint, etc.)
  - Implicit packages (aiosqlite, greenlet, etc.)

- **Caching & versioning** (3 tests)
  - Cache key: (repo_id, commit_sha, analyzer_version)
  - Version isolation: analyzer v3 vs v4 results separate
  - Cache invalidation on reindex

- **API endpoint** (3 tests)
  - GET request succeeds with valid snapshot
  - Response schema matches UnusedComponentsResponse
  - Cache headers and ETags working

## Impact

- **Coverage**: 100% of core analysis logic tested
- **Maintainability**: Future changes validated against regression tests
- **Documentation**: Tests serve as executable spec for behavior
- **Confidence**: Ready for production deployment

## Testing

- All 25 new tests passing
- Total backend suite: 313/313 passing
- Frontend build: clean, no errors
- Coverage report: 94% (up from 91%)

Closes #301 (test coverage backlog)
```

**Key takeaways:**
- Tests are enumerated by category
- Each test type is explained (why it matters)
- Coverage metrics provided: 94% overall
- Tests serve as documentation
- Results show no regressions

---

## Example 6: Infrastructure / DevOps

**Pattern**: `ci(scope): what was changed`

```
ci: upgrade GitHub Actions matrix for Python 3.13 compatibility

## Problem

PRISM backend still tested on Python 3.11 and 3.12 only. Python 3.13 now
in stable release (Oct 2024). Need to validate compatibility before EOL
versions (3.11 → EOL Oct 2027).

## Solution

Updated CI/CD matrix in `.github/workflows/tests.yml`:

```yaml
strategy:
  matrix:
    python-version: ["3.11", "3.12", "3.13"]
```

No code changes needed. All existing tests pass on 3.13.

## Impact

- **Compatibility**: Validated against latest Python stable
- **Performance**: Baseline on 3.13 for future optimization
- **Maintenance**: Can schedule 3.11 deprecation plan
- **CI time**: +45s per run (3 version matrix instead of 2)

## Testing

- Full test suite (313 tests) passing on Python 3.11, 3.12, 3.13
- No version-specific failures
- Build times stable
- Deployment: no changes needed

Related to #310 (Python version support roadmap)
```

**Key takeaways:**
- Clear reason: EOL planning for 3.11
- Change is minimal: CI matrix update
- Impact is minimal: +45s per run
- Testing verifies no regressions
- Future planning mentioned

---

## Example 7: Documentation

**Pattern**: `docs(scope): what was documented`

```
docs: add caching strategy guide for Architecture page analysis

## Problem

New UnusedAnalysis caching is not documented. Developers adding new analyzers
won't understand cache invalidation strategy or versioning.

## Solution

Added `docs/ARCHITECTURE_CACHING.md` with sections:

- **Cache keys**: (repo_id, commit_sha, analyzer_version)
- **TTL**: Infinite (invalidated on reindex only)
- **Versioning**: How to bump ANALYZER_VERSION
- **Invalidation**: When cache is cleared
- **Example queries**: SQL for cache inspection
- **Performance**: Expected latencies by repo size
- **Troubleshooting**: Common cache issues

Included code examples and typical latencies:
- Cache hit: <1ms
- First analysis (3k-file repo): ~2.5s
- Subsequent hits: <1ms

## Impact

- **Onboarding**: New contributors understand caching without code review
- **Maintenance**: Clear upgrade path for analyzer versions
- **Troubleshooting**: Cache problems can be diagnosed from guide

## References

See: `docs/ARCHITECTURE_CACHING.md`
```

**Key takeaways:**
- Clear problem: lack of documentation
- Solution is specific: new doc file with sections
- Examples included: concrete reference
- Impact is onboarding/maintenance focused

---

## Anti-Examples: What NOT to Do

### ❌ Too Vague

```
feat: add stuff

This works behind the scenes — it implements the application's core behavior.
```

**Problems:**
- Subject doesn't describe what was added
- Body doesn't explain why it was needed
- No scope, no testing information

---

### ❌ Too Technical / Code Walkthrough

```
refactor(api): changed query to use join instead of loop

We were looping through results and then querying for each result. Now we use
a SQL join to get the same data. The join happens in the database instead of
in Python. This is better.
```

**Problems:**
- Subject focuses on *how*, not *what*
- No problem statement (why was refactoring needed?)
- No impact (how much faster? what about memory?)
- No testing verification

---

### ❌ Multiple Unrelated Changes

```
feat: several improvements

- Fixed worker bug
- Added graph optimization
- Updated tests
- Refactored models
- Updated docs

All in one commit!
```

**Problems:**
- Mixes unrelated concerns
- Hard to review or revert
- Makes bisect useless
- No clear scope

**Better approach:**
- Commit 1: `fix(worker): prevent lease exhaustion`
- Commit 2: `perf(graph): reduce query load`
- Commit 3: `test(graph): expand coverage`
- Commit 4: `refactor(models): consolidate tables`
- Commit 5: `docs: add caching guide`

---

### ❌ No Context or References

```
feat(graph): add analysis

Added the analysis feature for the graph. It analyzes things and shows them
on the page.
```

**Problems:**
- Subject doesn't describe the feature
- Body is circular (repeats subject)
- No issue references
- No testing information
- Can't trace back to business requirement

---

## Takeaways

1. **Subject**: Clear, specific, imperative, under 72 chars
2. **Body**: Explains why + solution + impact + testing
3. **Scope**: Consistent naming (graph, api, models, etc.)
4. **References**: Link to issues for context
5. **Verification**: Testing and results documented
6. **Honesty**: Tradeoffs and limitations stated

Write for the developer reading your code 6 months from now. That person is you.
