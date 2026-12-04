# PRISM

## Persistent Repository Intelligence & Security Mapping

**Understand the change. Explain the risk. Prove the review.**

PRISM creates a persistent, version-aware understanding of a software repository and explains new code changes in clear English for security reviewers — including reviewers who are not deeply technical. Every claim links to real source evidence.

---

## Table of Contents

1. [What PRISM does](#what-prism-does)
2. [Technology stack](#technology-stack)
3. [How PRISM mirrors a repository](#how-prism-mirrors-a-repository)
4. [How auto-sync keeps it up to date](#how-auto-sync-keeps-it-up-to-date)
5. [How everything connects](#how-everything-connects)
6. [Architecture overview](#architecture-overview)
7. [Quick start](#quick-start)
8. [Environment variables](#environment-variables)
9. [API endpoints](#api-endpoints)
10. [What is implemented vs. not yet supported](#what-is-implemented-vs-not-yet-supported)
11. [Limitations and honesty](#limitations-and-honesty)
12. [Production deployment](#production-deployment)
13. [Performance tuning](#performance-tuning)
14. [Security posture](#security-posture)

---

## What PRISM does

When you connect a repository, PRISM:

1. Creates a **persistent on-disk Git mirror** — one clone, reused forever.
2. **Indexes every source file** with Tree-sitter, extracting functions, classes, methods, imports, and call relationships.
3. Stores everything in a **structured database** with commit SHA and index version tracking.
4. **Discovers every remote branch**, identifies the repository's actual default branch, and keeps the selected branch visible across the product.
5. **Auto-syncs every 5 minutes** (configurable) by running a lightweight `git fetch` and checking branch heads.
6. When new commits arrive, runs an **incremental re-index** — only changed files are re-parsed; unchanged files reuse existing index entries by content hash.
7. Links canonical commits to every branch that contains them and compares branches from their merge base, including multi-parent merges.
8. Generates **versioned plain-English and technical explanations** with local Ollama when available and a deterministic evidence-backed fallback otherwise.
9. Builds an **interactive architecture graph** at module, file, and symbol levels — with snapshot identity, evidence classes, impact highlighting, and security-sensitive flags.
10. For pull requests, runs a **full security review** using deterministic policy rules (not AI guesses) to compute one of six review states.

---

## Technology stack

### Frontend

| Technology | Version | Purpose |
|------------|---------|---------|
| **Next.js** | 14.2.35 | React framework with App Router, server-rendered pages |
| **TypeScript** | 5.4 | Type-safe frontend code |
| **Tailwind CSS** | 3.4 | Utility-first styling |
| **shadcn/ui primitives** | custom | Accessible UI components (Button, Badge, Card, Tabs…) |
| **React Flow** | 11.11 | Interactive node-graph canvas for the architecture graph |
| **ELK** | 0.12 | Layered compound graph layout with clustered modules |
| **React Three Fiber** | 8.17 | Three.js wrapper for the animated prism scene |
| **Three.js** | 0.166 | WebGL rendering of the signature water-grid background |
| **Lucide React** | 0.395 | Icon library |
| **SWR** | 2.2 | Data fetching and cache |

### Backend

| Technology | Version | Purpose |
|------------|---------|---------|
| **Python** | 3.11+ | Core runtime |
| **FastAPI** | 0.115 | Async REST API framework |
| **Pydantic v2** | 2.14 | Request/response validation and schema enforcement |
| **Pydantic Settings** | 2.16 | Environment-variable configuration |
| **SQLAlchemy** | 2.1 | Async ORM with SQLite (dev) / PostgreSQL (prod) |
| **aiosqlite** | 0.22 | Async SQLite driver |
| **GitPython** | 3.2 | Git repository operations (clone, fetch, diff, log) |
| **Tree-sitter** | 0.26 | Incremental parser for multi-language symbol extraction |
| tree-sitter-python/js/ts/java/go/rust/… | — | Grammar packages for each supported language |
| **httpx** | 0.28 | Async HTTP client for Ollama API + GitHub API |
| **structlog** | 24.4 | Structured JSON logging with secret redaction |

### LLM

| Technology | Purpose |
|------------|---------|
| **Ollama** | Local LLM runtime — no code sent to external services |
| **Qwen2.5-Coder 7B** | Default model — best quality that fits 16 GB RAM (~4.7 GB, 4-bit quantized) |
| Provider abstraction | Swap models via `OLLAMA_MODEL` env var. Falls back to deterministic analysis if Ollama is unavailable. |

### Storage

| Store | Technology | What it holds |
|-------|-----------|--------------|
| Application database | SQLite / PostgreSQL | Repositories, commits, index versions, symbols, relationships, findings, review reports, audit events |
| Git mirrors | On-disk bare Git clones | Full repository objects — never stored in the database |
| Symbol index | Database tables | FileEntry, Symbol, Relationship records keyed by index version |
| Commit explanations | Commit summary plus append-only ExplanationVersion records | Versioned plain-English and technical explanations with evidence and branch context |

---

## How PRISM mirrors a repository

When you connect a repository URL, this happens step by step:

```
User → POST /api/repositories { url: "https://github.com/owner/repo" }
         │
         ├─ URL validated (SSRF protection: blocks 169.254.x, 10.x, private IPs)
         ├─ Repository record created in DB
         ├─ Initial ingestion job enqueued
         └─ Returns repository record immediately
                 │
                 ▼
         Background Worker picks up job
                 │
         ┌──────┴────────────────────────────────┐
         │       handle_initial_ingestion()       │
         │                                        │
         │ 1. GitMirror.fetch()                   │
         │    → git clone https://... (first run) │
         │    → git fetch (if mirror exists)      │
         │                                        │
         │ 2. mirror.analyze_structure()          │
         │    → Walk repo tree: languages,         │
         │      build files, CI files, test files  │
         │                                        │
         │ 3. CodeIndexer.index_repository()      │
         │    → Per file: Tree-sitter parse       │
         │    → Extract symbols + relationships   │
         │    → Content-hash check (reuse if      │
         │      unchanged since last run)         │
         │                                        │
         │ 4. Persist to DB:                      │
         │    FileEntry, Symbol, Relationship,    │
         │    IndexVersion, Commit records        │
         │                                        │
         │ 5. Branch.last_synced_at = now         │
         │    Branch.head_commit_sha = HEAD SHA   │
         └────────────────────────────────────────┘
```

The on-disk mirror lives at `GIT_MIRROR_DIR/{repo_id}/`. It is a real Git repository. Every subsequent operation reuses it — there is no re-clone per PR or per commit.

---

## How auto-sync keeps it up to date

**The problem:** Without webhooks, PRISM would never know about new commits. GitHub webhooks require a public URL and setup on the repository. PRISM solves this with a **background polling loop** that runs inside the FastAPI process.

```
App startup
   │
   └─ AutoSyncScheduler.start()
         │
         ├─ waits 30 seconds (grace period for app init)
         │
         └─ every SYNC_INTERVAL_SECONDS (default: 300s = 5 min)
               │
               ├─ Load up to SYNC_BATCH_SIZE active repositories
               │   (sorted by oldest-synced-first)
               │
               ├─ For each repo (with 2-second stagger):
               │   │
               │   ├─ GitMirror.fetch()
               │   │   → git fetch +refs/heads/*:refs/remotes/origin/*
               │   │   → Downloads any new objects from GitHub/GitLab
               │   │
               │   ├─ mirror.get_head_sha()
               │   │   → What is the remote's current HEAD?
               │   │
               │   ├─ Compare with DB: Branch.head_commit_sha
               │   │   and latest IndexVersion.commit_sha
               │   │
               │   ├─ If SHA unchanged → update last_synced_at, skip
               │   │
               │   └─ If SHA changed → new commits detected!
               │       │
               │       ├─ Update Branch.head_commit_sha
               │       ├─ Check: is a job already running for this repo?
               │       │   (idempotency guard — never double-enqueues)
               │       │
               │       └─ Enqueue incremental_index job
               │             │
               │             ▼
               │   handle_incremental_index()
               │       → fetch again (ensure objects present)
               │       → diff prev_indexed_sha → new_sha
               │       → re-parse only changed files
               │       → reuse unchanged file index entries
               │       → persist new IndexVersion
               │       → store new Commit records with stats
```

**Also available:** `POST /api/repositories/{id}/sync` — triggers an immediate check without waiting for the next poll cycle. The "Sync" button on the dashboard calls this.

**Three sources of updates (layered):**

| Source | Setup required | Latency |
|--------|----------------|---------|
| Background poller | None | ≤ SYNC_INTERVAL (5 min default) |
| Sync button | None | On demand |
| GitHub webhook | GitHub App or webhook config | Near real-time |

All three are idempotent — calling any of them twice for the same SHA produces no duplicate work.

---

## How everything connects

```
┌─────────────────────────────────────────────────────────────────────┐
│                     Next.js Frontend (port 3000)                    │
│                                                                      │
│  Landing page → connects repo → onboarding → dashboard             │
│  Dashboard → Architecture Graph (React Flow + ELK)                  │
│  Timeline → commits + PRs + LLM explanations + approve button       │
│  PR Review → executive summary + technical evidence view            │
└───────────────────────────┬─────────────────────────────────────────┘
                            │ REST API (CORS-allowed)
┌───────────────────────────┴─────────────────────────────────────────┐
│                    FastAPI Backend (port 8000)                       │
│                                                                      │
│  /api/repositories  — connect, list, overview, graph                │
│  /api/repositories/{id}/sync — manual sync trigger                  │
│  /api/repositories/{id}/commits — list + merge detection            │
│  /api/repositories/{id}/commits/{sha}/explain — LLM explanation     │
│  /api/repositories/{id}/architecture-graph — module/file/symbol     │
│  /api/repositories/{id}/pull-requests — list + GitHub sync          │
│  /api/repositories/{id}/pull-requests/{id}/approve — GitHub API     │
│  /api/repositories/{id}/pull-requests/{id}/merge — GitHub API       │
│  /api/repositories/{id}/reviews — start/get PR analysis             │
│  /api/webhooks/github — receive push/PR events                      │
│  /api/mcp/tools — 11 read-only code intelligence tools              │
│  /health, /ready — health checks                                    │
│                                                                      │
│  ┌─────────────────┐  ┌───────────────────┐  ┌──────────────────┐  │
│  │  JobQueue        │  │ AutoSyncScheduler │  │  LLM Provider    │  │
│  │  (asyncio)       │  │ polls every 5 min │  │  Ollama adapter  │  │
│  │  2 workers       │  │ staggered fetch   │  │  constrained JSON│  │
│  └────────┬─────────┘  └────────┬──────────┘  └──────────────────┘  │
│           │                     │                                     │
│  ┌────────┴─────────────────────┴──────────────────────────────────┐ │
│  │                  Core Services                                   │ │
│  │  GitMirror — persistent git fetch, diff, file content           │ │
│  │  CodeIndexer — Tree-sitter multi-language symbol extraction     │ │
│  │  ReviewEngine — evidence gathering + LLM explanation            │ │
│  │  PolicyEngine — deterministic review state (6 states, no AI)    │ │
│  │  GitHub API Client — PR metadata, approve, merge (PAT auth)     │ │
│  └──────────────────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────────────┘
                                    │
          ┌─────────────────────────┼──────────────────────────┐
          │                         │                           │
   ┌──────┴───────┐      ┌──────────┴─────────┐     ┌─────────┴──────┐
   │ SQLite / PG  │      │  On-disk Git mirror │     │  Ollama        │
   │  (database)  │      │  data/git-mirrors/  │     │  port 11434    │
   │              │      │  {repo_id}/         │     │  qwen2.5-coder │
   └──────────────┘      └─────────────────────┘     └────────────────┘
```

---

## Architecture overview

PRISM uses a **layered architecture**:

```
1. Transport layer
   FastAPI routes → parse HTTP, validate with Pydantic, return JSON

2. Orchestration layer
   JobQueue (asyncio) + AutoSyncScheduler → coordinate background work

3. Intelligence layer
   GitMirror → git operations       CodeIndexer → symbol extraction
   ReviewEngine → evidence assembly  PolicyEngine → deterministic rules
   GitHub API Client → outbound PR operations

4. Storage layer
   SQLAlchemy ORM → 14 tables       GitPython → on-disk mirrors

5. LLM layer
   OllamaProvider → targeted explanations only (not safety verdicts)
   StubProvider → deterministic fallback when Ollama unavailable
```

**Key design decisions:**

- **Persistent mirror, not clone-per-PR.** The Git mirror is created once and updated with `git fetch`. No re-clone, no full download per commit.
- **Content-hash keyed incremental indexing.** Unchanged files are never re-parsed. The system detects changes by SHA diff, not by time.
- **Deterministic review states, not AI verdicts.** Six review states (READY, REVIEW_REQUIRED, BLOCKED, INCOMPLETE, FAILED, HUMAN_REQUIRED) are computed by explicit policy rules. The LLM writes explanations; it never decides safety.
- **Evidence-first.** Every claim in a review report links to a file path, line number, and commit SHA.
- **No arbitrary code execution.** Repository content is untrusted input. The LLM cannot execute shell commands or access unrelated files.

---

## Quick start

### Prerequisites

- Python 3.11+
- Node.js 18+
- Git
- [Ollama](https://ollama.ai) (optional but recommended)

### Backend

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate      # macOS/Linux

pip install -e ".[dev]"

# Copy and configure environment
cp ../.env.example ../.env
# Edit .env with your settings

.venv\Scripts\python.exe -m uvicorn prism.main:app --reload --host 127.0.0.1 --port 8000
```

On macOS/Linux, use `.venv/bin/python -m uvicorn ...` instead.

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Open either `http://localhost:3000` or `http://127.0.0.1:3000`. By default, Next.js proxies `/api` and `/health` to the backend on port 8000, so both local hostnames work without CORS configuration.

For a production frontend:

```bash
npm run build
npm run start -- --hostname 127.0.0.1 --port 3000
```

### Verification

```bash
# Backend
cd backend
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m prism.core.explanation_benchmark

# Frontend
cd frontend
npm test
npx tsc --noEmit
npm run build
```

The benchmark creates temporary local Git repositories and does not modify connected repositories or the application database.

### Production Dependencies

PRISM provides separate requirements files for production and development:

- **`requirements.txt`** — Production dependencies (82 packages, locked versions)
- **`requirements-dev.txt`** — Development dependencies (extends requirements.txt with test/lint tools)

```bash
# Production install
pip install -r requirements.txt

# Development install
pip install -r requirements-dev.txt
# or during local setup: pip install -e ".[dev]"
```

### Ollama (optional)

```bash
# Install from https://ollama.ai
ollama pull qwen2.5-coder:7b
```

Without Ollama, PRISM uses deterministic, evidence-backed explanations and labels the model as unavailable; repository analysis continues normally.

---

## Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE_URL` | `sqlite:///./prism.db` | SQLite (dev) or `postgresql://...` (prod) |
| `GIT_MIRROR_DIR` | `./data/git-mirrors` | Where persistent Git mirrors are stored |
| `LLM_PROVIDER` | `ollama` | LLM provider (currently only `ollama`) |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama API endpoint |
| `OLLAMA_MODEL` | `qwen2.5-coder:7b` | Model name — configurable, never hardcoded |
| `BACKEND_HOST` | `127.0.0.1` | Backend bind address |
| `BACKEND_PORT` | `8000` | Backend port |
| `FRONTEND_URL` | `http://localhost:3000` | Primary allowed CORS origin; loopback aliases are also accepted |
| `BACKEND_INTERNAL_URL` | `http://127.0.0.1:8000` | Backend destination for Next.js same-origin rewrites |
| `NEXT_PUBLIC_API_URL` | *(empty)* | Optional direct browser API origin for split deployments; empty uses the Next.js proxy |
| `WEBHOOK_SECRET` | `change-me` | HMAC secret for webhook verification |
| `GITHUB_TOKEN` | *(empty)* | PAT with `pull_requests:write` + `contents:write` for approval/merge |
| `GITHUB_WEBHOOK_SECRET` | *(empty)* | GitHub-specific webhook HMAC secret |
| `SYNC_INTERVAL_SECONDS` | `300` | How often auto-sync polls each repo. Set to `0` to disable. |
| `SYNC_BATCH_SIZE` | `10` | Max repos checked per sync pass |
| `WORKER_CONCURRENCY` | `2` | Background worker parallelism |
| `JOB_TIMEOUT_SECONDS` | `600` | Max time per indexing job |
| `COVERITY_API_URL` | *(empty)* | Coverity REST API endpoint (adapter interface) |
| `COVERITY_API_TOKEN` | *(empty)* | Coverity auth token |
| `BLACKDUCK_URL` | *(empty)* | Black Duck server URL (adapter interface) |
| `BLACKDUCK_API_TOKEN` | *(empty)* | Black Duck API token |
| `LOG_LEVEL` | `INFO` | Logging level |

To enable GitHub PR approval:
1. Create a PAT at https://github.com/settings/tokens
2. Required scopes: `repo` (or `pull_requests:write` + `contents:write`)
3. Add `GITHUB_TOKEN=ghp_...` to your `.env`

### Schema upgrades

Backend startup creates missing tables, applies additive columns and indexes, widens legacy Git SHA columns, and backfills explanation versions. Existing repositories, mirrors, branches, commits, explanations, and jobs are retained; there is no separate migration command. Back up `prism.db` and the Git mirror directory before upgrading a populated installation.

---

## API endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Health check with LLM status |
| `GET` | `/ready` | Readiness check |
| `POST` | `/api/repositories` | Connect a repository |
| `GET` | `/api/repositories` | List all connected repositories |
| `GET` | `/api/repositories/{id}` | Get repository details |
| `POST` | `/api/repositories/{id}/sync` | **Immediately check for new commits** |
| `GET` | `/api/repositories/{id}/overview` | Branch-scoped repository overview (languages, stats, commits) |
| `GET` | `/api/repositories/{id}/ingestion-status` | Current indexing job status |
| `GET` | `/api/repositories/{id}/branches` | All discovered branches with default/current roles and analysis state |
| `POST` | `/api/repositories/{id}/branches/select` | Select the current, production, or security-review branch |
| `GET` | `/api/repositories/{id}/branches/compare` | Merge-base comparison between two branches |
| `GET` | `/api/repositories/{id}/commits` | Branch-scoped commits with merge flags and PR linkage |
| `GET` | `/api/repositories/{id}/commits/{sha}` | Canonical commit detail and exact changed-file evidence |
| `GET` | `/api/repositories/{id}/commits/{sha}/explain` | Generate or retrieve a commit explanation |
| `GET` | `/api/repositories/{id}/commits/{sha}/explanations` | Append-only explanation version history |
| `GET` | `/api/repositories/{id}/commits/{sha}/source` | Read source evidence at a specific commit |
| `GET` | `/api/repositories/{id}/commits/digest` | Plain-English activity digest |
| `GET` | `/api/repositories/{id}/graph` | Legacy code graph |
| `GET` | `/api/repositories/{id}/architecture-graph` | Snapshot-aware graph (module/file/symbol) |
| `GET` | `/api/repositories/{id}/architecture-graph/impact` | Commit impact graph for a selected snapshot |
| `GET` | `/api/repositories/{id}/architecture-graph/node` | Node details with evidence |
| `GET` | `/api/repositories/{id}/architecture-graph/search` | Search graph nodes |
| `GET` | `/api/repositories/{id}/architecture-graph/path` | Trace path between two nodes |
| `POST` | `/api/repositories/{id}/reviews` | Start a PR review analysis |
| `GET` | `/api/repositories/{id}/reviews/{prId}` | Get review report |
| `GET` | `/api/repositories/{id}/pull-requests` | List PRs (syncs from GitHub if token set) |
| `POST` | `/api/repositories/{id}/pull-requests/{id}/approve` | Approve PR on GitHub |
| `POST` | `/api/repositories/{id}/pull-requests/{id}/merge` | Merge PR on GitHub |
| `POST` | `/api/webhooks/github` | Receive GitHub push/PR webhooks |
| `GET` | `/api/mcp/tools` | List MCP tool contracts |
| `POST` | `/api/mcp/tools/execute` | Execute a read-only MCP tool |
| `GET` | `/api/settings` | Current settings and integration status |

---

## What is implemented vs. not yet supported

### Implemented

- Repository connection with SSRF-protected URL validation and credential redaction
- Persistent Git mirror with incremental `git fetch`
- **Auto-sync background poller** (every 5 min, configurable)
- **Manual sync endpoint** (`POST /sync` + Sync button in dashboard)
- Tree-sitter code indexing (Python, JS/TS, Java, Go, Rust, Ruby, C/C++, Bash)
- Content-hash keyed incremental re-indexing (only changed files re-parsed)
- Symbol extraction: functions, classes, methods, interfaces, endpoints
- Import and call relationship extraction with evidence classification
- Complete branch discovery with authoritative default/current/production/security roles
- Canonical commit history linked to every containing branch
- Merge-base branch comparison, including multi-parent merges
- Exact parent-diff evidence for incremental analysis
- Append-only, branch-scoped explanation versions with plain-English and technical views
- Background explanation pass and activity digest
- Repeatable offline explanation benchmark with evidence and hallucination guards
- Snapshot-aware architecture graph (module / file / symbol) with ELK layout
- Commit impact graph and bounded-coverage indicators
- Possible-dead-code and security-sensitive indicators with explicit evidence limits
- Node selection with neighborhood highlighting and dimming
- Node details panel (Explain / Technical / Evidence tabs)
- Graph search with debounced lookup
- Scrollable legend with all node types, edge types, evidence classes
- PR review with executive summary + technical evidence view
- Deterministic policy engine (6 review states — never AI-decided)
- GitHub PR approval and merge guarded by the exact reviewed head and persisted findings
- Coverity and Black Duck adapter interfaces (documented contracts)
- Webhook signature verification (HMAC-SHA256)
- Secret redaction in structured logs
- Audit events for all approval/merge actions
- Durable job queue with atomic claims, leases, retries, and restart recovery
- Serialized, off-loop Git operations and SQLite concurrency hardening
- Same-origin frontend API proxy for `localhost` and `127.0.0.1`
- 255 backend tests and 46 frontend tests passing as of 2026-11-27

### Not yet supported

- Multi-user authorization and tenant-level repository isolation
- GitLab / Bitbucket webhook support
- pgvector semantic search (PostgreSQL deployment)
- Full taint/data-flow analysis
- Test execution in isolated sandboxes
- Runtime telemetry integration ("last used" data)
- Retention and data purge policies

---

## Limitations and honesty

- **"No references detected" ≠ dead code.** Dynamic dispatch, reflection, framework registration, and external callers can hide usage. Dead code indicators are labeled "possibly dead" — never "definitely dead."
- **LLM explanations are supplementary.** They describe what changed in plain English but never determine whether a change is safe. Review states are always computed by deterministic policy rules.
- **Scanner integration requires credentials.** Coverity and Black Duck adapters define the contract but need actual API credentials to fetch findings.
- **Static analysis limitations.** Call graphs are limited to statically detectable calls. Runtime behavior cannot be confirmed without execution or telemetry.
- **Auto-sync is polling, not real-time.** The default 5-minute interval means there's up to a 5-minute lag between a push and PRISM indexing it. Use GitHub webhooks for near-real-time updates.
- **Large branch sets take time to analyze.** Every discovered branch remains visible, while selected/default/production/security work is prioritized. A pending label means analysis is queued or incomplete, not that the branch is hidden.
- **Partial snapshots are labeled.** Parser failures can leave a usable `PARTIAL` snapshot; coverage, unsupported files, and truncation are reported instead of being presented as complete.
- **Local LLM is optional.** When Ollama is unavailable, deterministic explanations remain available but are less nuanced. No repository content is sent to an external LLM.
- **SQLite is single-host storage.** The included configuration is intended for local or single-node use; use PostgreSQL and an authenticating reverse proxy for multi-user deployment.

---

## Security posture

- Repository URLs validated against SSRF block-list (metadata endpoints, private IP ranges)
- Webhook signatures verified with HMAC-SHA256
- No arbitrary shell execution from LLM output
- All MCP tools are read-only and enforce repository/commit scope
- Git transport and ref names are validated; inherited command-scope Git configuration is stripped
- Secrets redacted from all log output
- `GITHUB_TOKEN` stored in environment, never in prompts or responses
- Audit events logged for all PR approval and merge actions

---

*PRISM is open-source. Built to complement your existing security tools, not replace them.*

---

## Production Deployment

For comprehensive pre-deployment setup, monitoring configuration, and scaling guidance, see **[DEPLOYMENT.md](./DEPLOYMENT.md)**.

**Quick reference:**
- Pre-deployment checklist
- PostgreSQL configuration
- Monitoring and alerting setup
- Scaling considerations (horizontal, database, caching)
- Incident response playbook

---

## Performance Tuning

For detailed optimization techniques, monitoring metrics, and troubleshooting, see **[PERFORMANCE_GUIDE.md](./PERFORMANCE_GUIDE.md)**.

**Key optimizations implemented:**
- Batch git discovery (20-50x faster branch enumeration)
- Lazy-load commits (40-50x faster commit fetching)
- Eager joins (50% latency reduction on symbol lookups)
- Bulk insert operations (50-100x faster indexing)
- LLM context budgeting (bounded token usage, file prioritization)
- Async git operations (10-20x concurrent wall-time speedup)
- Content-hash incremental indexing (10-30x faster re-index)
- LLM multi-call chunking (2-5x fewer OOM errors)

**New production modules:**
- `prism.core.async_git` — Concurrent git operations
- `prism.core.context_budget` — Token-aware LLM batching
- `prism.core.incremental_index` — Smart file re-indexing
- `prism.core.llm_chunking` — Diff chunking respecting token limits
- `prism.services.batch_git_discovery` — Optimized branch enumeration
- `prism.services.lazy_commit_loader` — Paginated commit fetching

---

## Security Posture

For detailed vulnerability analysis, remediation steps, and compliance guidance, see **[SECURITY_GUIDE.md](./SECURITY_GUIDE.md)**.

**Production fixes implemented:**
- Path traversal (CWE-22): Canonical path resolution on all file operations
- Prompt injection (CWE-94): JSON encoding for all LLM I/O
- Hardcoded credentials (CWE-798): Environment-only credential loading with validation
- Webhook signature validation (CWE-521): HMAC-SHA256 verification on all webhook events

**Security modules:**
- `prism.core.prompt_safety` — JSON injection prevention
- `prism.core.secrets` — Credential validation and rotation helpers
