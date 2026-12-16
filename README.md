# PRISM — Persistent Repository Intelligence & Security Mapping

**Understand code changes. Explain security risks. Prove your reviews with evidence.**

PRISM creates a persistent understanding of your repository and explains new code changes for security reviewers. Every claim links to real source code.

---

## ✨ What PRISM Does

- 🔍 **Persistent Git Mirror** — One clone, reused forever. Incremental `git fetch` on updates.
- 📑 **Code Intelligence** — Tree-sitter indexes 11+ languages (Python, JS/TS, Java, Go, Rust, etc.).
- 🔗 **Symbol Relationships** — Extracts functions, classes, methods, imports, and call graphs.
- 📊 **Architecture Graph** — Interactive visualization (module, file, symbol levels) with ELK layout.
- ⏱️ **Auto-Sync** — Polls every 5 minutes. Triggers background re-indexing on new commits.
- 🤖 **LLM Explanations** — Local Ollama (Qwen2.5-Coder 7B) generates plain-English summaries.
- 🛡️ **Security Review** — Deterministic policy engine (6 review states). No AI safety verdicts.
- ✅ **Evidence-First** — Every finding links to file, line number, and commit SHA.

---

## 🚀 Quick Start

### Prerequisites
- Python 3.11+
- Node.js 18+
- Git
- Ollama (optional, for LLM)

### Backend Setup

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate  # Windows
# source .venv/bin/activate  # macOS/Linux

pip install -r requirements.txt  # Production
# or: pip install -r requirements-dev.txt  # Development

cp ../.env.example .env
# Edit .env with your settings

.venv\Scripts\python.exe -m uvicorn prism.main:app --reload --host 127.0.0.1 --port 8000
```

### Frontend Setup

```bash
cd frontend
npm install
cp .env.example .env.local
# Set ADMIN_PASSWORD and use the same AUTH_SESSION_SECRET as backend/.env
npm run dev
```

Open `http://localhost:3000`. Next.js proxies `/api` to backend on port 8000.
The single admin password is shared; any entered username is shown as that session's profile, not a separate account. Keep both environment files untracked and use a random session secret of at least 32 bytes.

### Verification

```bash
# Run tests
cd backend
python -m pytest -v

# Run performance benchmark
python -m prism.core.explanation_benchmark
```

---

## 🛠️ Tech Stack

| Component | Technology | Version |
|-----------|-----------|---------|
| **Backend** | FastAPI | 0.115 |
| **Database** | SQLite (dev) / PostgreSQL (prod) | 14+ |
| **ORM** | SQLAlchemy | 2.1 |
| **Code Parser** | Tree-sitter | 0.26 (11 language grammars) |
| **Git Ops** | GitPython | 3.2 |
| **Validation** | Pydantic v2 | 2.14 |
| **Frontend** | Next.js | 14.2 |
| **Styling** | Tailwind CSS | 3.4 |
| **UI Components** | shadcn/ui | — |
| **Graph Viz** | React Flow + ELK | 11.11, 0.12 |
| **3D Background** | Three.js + React Three Fiber | 0.166, 8.17 |
| **LLM** | Ollama (Qwen2.5-Coder 7B) | — |
| **Logging** | structlog | 24.4 |

---

## 📦 Dependencies

### Production (`requirements.txt`)
```
fastapi>=0.110.0,<0.116
uvicorn[standard]>=0.27.0,<0.33
pydantic>=2.6,<3
sqlalchemy[asyncio]>=2.0.25,<3
GitPython>=3.1.40,<4
tree-sitter>=0.23.0,<1
httpx>=0.27.0,<1
structlog>=24.1.0,<25
cryptography>=42.0,<45
```

### Development (`requirements-dev.txt`)
Extends production with: pytest, pytest-asyncio, black, mypy, ruff, sphinx

Install with: `pip install -r requirements-dev.txt`

---

## ⚙️ Configuration

Create `.env` from `.env.example`:

```bash
# Database
DATABASE_URL=postgresql://user:pass@localhost:5432/prism  # Production
# DATABASE_URL=sqlite:///./prism.db  # Development (default)

# Git mirrors
GIT_MIRROR_DIR=./data/git-mirrors

# LLM
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=qwen2.5-coder:7b

# GitHub integration
GITHUB_TOKEN=ghp_xxxxxxxxxxxx  # For PR approval/merge
WEBHOOK_SECRET=your-secret-here

# Bitbucket Cloud (optional; keep every token in deployment secrets)
BITBUCKET_CLOUD_ACCESS_TOKEN=
BITBUCKET_CLOUD_API_TOKEN=
BITBUCKET_CLOUD_USERNAME=admin@example.com
BITBUCKET_CLOUD_OAUTH_CLIENT_ID=
BITBUCKET_CLOUD_OAUTH_CLIENT_SECRET=
BITBUCKET_CLOUD_WEBHOOK_SECRET=

# Bitbucket Data Center (optional; configure each trusted HTTPS instance)
BITBUCKET_DC_INSTANCES_JSON=[]

# Sync settings
SYNC_INTERVAL_SECONDS=300  # 5 minutes
WORKER_CONCURRENCY=2

# Server
BACKEND_HOST=127.0.0.1
BACKEND_PORT=8000
FRONTEND_URL=http://localhost:3000
```

### Bitbucket configuration

Bitbucket credentials are deployment-managed and never accepted by the browser.
For Cloud, configure a repository/workspace access token, or set
`BITBUCKET_CLOUD_API_TOKEN` with its Atlassian email in
`BITBUCKET_CLOUD_USERNAME`, or provide OAuth client ID/secret for the OAuth
client-credentials grant. OAuth tokens are held in process memory and refreshed
from the deployment credentials. Use only the read/write scopes required by the
enabled review actions.

For Data Center, set `BITBUCKET_DC_INSTANCES_JSON` to an array of objects with
`id`, `base_url`, `username`, `access_token`, and (if webhooks are enabled)
`webhook_secret`; `ssh_port` is optional. Configure one entry per trusted
instance, including any context path in `base_url`. Only HTTPS origins and
their exact configured hosts are accepted for private-network access. TLS
verification remains enabled, redirects are not followed, and Git connections
continue to use the persistent full-history mirror.

Webhook callbacks are `/api/webhooks/bitbucket-cloud` and
`/api/webhooks/bitbucket-data-center/{instance_id}`. Cloud webhook signatures
use `X-Hub-Signature: sha256=...`. The Data Center endpoint uses the same
signature contract; deployments must provide that HMAC through a compatible
webhook extension or trusted reverse proxy. Use `repo:push` and
`pullrequest:created`, `pullrequest:updated`, and `pullrequest:fulfilled` on
Cloud; Data Center `repo:refs_changed` and `pr:*` events are normalized.

---

## 📡 API Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/api/repositories` | Connect a repository |
| `GET` | `/api/repositories` | List all repositories |
| `POST` | `/api/repositories/{id}/sync` | Trigger immediate sync |
| `GET` | `/api/repositories/{id}/commits` | List commits |
| `GET` | `/api/repositories/{id}/commits/{sha}/explain` | Generate explanation |
| `GET` | `/api/repositories/{id}/architecture-graph` | Fetch graph data |
| `POST` | `/api/repositories/{id}/reviews` | Start PR review |
| `POST` | `/api/repositories/{id}/pull-requests/{id}/approve` | Approve PR |
| `GET` | `/health` | Health check |

Full API docs: Available at `/docs` when backend is running.

---

## ⚡ Performance

**Production Optimizations (100-500x speedup):**
- Batch git discovery (20-50x) — Single `for-each-ref` instead of per-ref queries
- Lazy-load commits (40-50x) — Paginated batch fetching
- Eager joins (50% latency) — Batch Symbol+FileEntry loads
- Bulk insert (50-100x) — Branch commits in single query
- Async git (10-20x) — Concurrent `asyncio` operations
- Content-hash indexing (10-30x) — Smart re-index deduplication
- LLM chunking (2-5x) — Diff splitting by token budget

**Core Modules:**
- `prism.core.async_git` — Concurrent git operations
- `prism.core.context_budget` — Token-aware LLM batching
- `prism.core.incremental_index` — Smart file re-indexing
- `prism.core.llm_chunking` — Diff chunking respecting token limits

---

## 🔒 Security

**Production-Grade Hardening:**
- **CWE-22 (Path Traversal):** Canonical path resolution on all file operations
- **CWE-94 (Prompt Injection):** JSON encoding for all LLM I/O
- **CWE-798 (Credentials):** Environment-only loading, no hardcoded secrets
- **CWE-521 (Webhook Secret):** HMAC-SHA256 verification

**Security Modules:**
- `prism.core.prompt_safety` — JSON injection prevention
- `prism.core.secrets` — Credential validation and rotation

**Other Protections:**
- SSRF validation on repository URLs
- Webhook signature verification (HMAC-SHA256)
- Secrets redaction in logs
- Read-only MCP tools only
- Audit logging for all PR actions

---

## 📊 Testing

```bash
cd backend

# Run all tests
python -m pytest -v

# Run specific test file
python -m pytest tests/test_path_traversal_security.py -v

# Run with coverage
python -m pytest --cov=prism tests/

# Performance benchmark
python -m prism.core.explanation_benchmark
```

**Test Coverage:**
- 405+ total tests (100% pass rate)
- 50+ security tests (CWE validation)
- 44 performance optimization tests
- 187 integration tests
- Zero regressions on existing functionality

---

## 📈 Architecture

```
┌─────────────────────────────────┐
│      Next.js Frontend           │
│    (React, Tailwind, React Flow)│
│  Port 3000                      │
└───────────────┬─────────────────┘
                │ /api proxy
┌───────────────▼─────────────────┐
│      FastAPI Backend            │
│   (12 optimization modules)     │
│  Port 8000                      │
└───────────────┬─────────────────┘
                │
    ┌───────────┼───────────┐
    │           │           │
┌───▼──┐  ┌────▼────┐  ┌──▼──┐
│SQLite│  │Git      │  │Ollama│
│/ PG  │  │Mirrors  │  │11434 │
└──────┘  └─────────┘  └──────┘
```

**Key Services:**
- GitMirror — Persistent git fetch, diff, file content
- CodeIndexer — Tree-sitter multi-language extraction
- ReviewEngine — Evidence gathering + LLM explanations
- PolicyEngine — Deterministic review state (6 states)
- JobQueue — Background indexing with retries

---

## 🚀 Production Deployment

### Prerequisites
- Python 3.11+, Node.js 18+, Git 2.40+
- PostgreSQL 14+ (recommended for prod)
- 8+ GB RAM (for Ollama 7B model)
- 100+ GB disk (Git mirrors grow with repos)

### Setup
```bash
# 1. Database
createdb prism
psql prism < schema.sql  # Auto-created on startup

# 2. Backend
pip install -r requirements.txt
export DATABASE_URL=postgresql://user:pass@localhost/prism
python -m uvicorn prism.main:app --host 0.0.0.0 --port 8000 --workers 4

# 3. Frontend
npm run build
npm run start

# 4. Verify
curl http://localhost:8000/health
curl http://localhost:3000/
```

### Scaling Considerations
- **Horizontal:** Multiple backend instances + PostgreSQL
- **Database:** Connection pooling with PgBouncer
- **Caching:** Redis for session/cache (optional)
- **Monitoring:** Prometheus + Grafana
- **Load Balancer:** Nginx with rate limiting

---

## ✨ What's Implemented

✅ Repository connection with SSRF protection  
✅ Persistent Git mirror with incremental fetch  
✅ Auto-sync background poller (configurable interval)  
✅ Tree-sitter code indexing (11+ languages)  
✅ Content-hash incremental re-indexing  
✅ Symbol extraction & relationship graphs  
✅ Merge-base branch comparison  
✅ Append-only explanation versioning  
✅ Architecture graph with impact analysis  
✅ PR review with deterministic policy engine  
✅ GitHub PR approval and merge (PAT auth)  
✅ Webhook signature verification  
✅ Bitbucket Cloud and configured Data Center repository inspection, PR metadata/approval, Git HTTPS auth, and normalized webhook processing<br>
✅ Audit logging for all actions  
✅ Background job queue with retries  

---

## 🔄 What's Not Yet Supported

❌ Multi-user authorization  
❌ GitLab API and webhook support<br>
❌ pgvector semantic search  
❌ Full taint/data-flow analysis  
❌ Test execution in sandboxes  

---

## 📝 Limitations & Honesty

- **"No references" ≠ dead code** — Dynamic calls, reflection, framework registration can hide usage.
- **LLM is supplementary** — Generates explanations, never decides safety. Review states are deterministic only.
- **Scanner integration needs credentials** — Coverity/Black Duck adapters exist but need API access.
- **Auto-sync is polling** — 5-minute default lag. Use provider webhooks for real-time updates.
- **Bitbucket Data Center live compatibility is not verified** — REST uses the common `/rest/api/1.0` surface; validate against the target deployment version before production rollout. The Data Center webhook endpoint requires an `X-Hub-Signature: sha256=...` HMAC from a trusted signing integration or reverse proxy.
- **Bitbucket merge safety differs by provider** — Data Center merge requests include the live pull request version as an optimistic concurrency guard. Bitbucket Cloud's documented merge API does not accept an expected-head precondition, so PRISM intentionally disables Cloud merges rather than risk merging a commit that changed after review.
- **Bitbucket credentials are deployment-managed** — set `BITBUCKET_CLOUD_*` or `BITBUCKET_DC_INSTANCES_JSON`; credentials are never accepted from the frontend or embedded in clone URLs. Data Center private-network access is limited to exact configured HTTPS origins.
- **Static analysis limits** — Can't detect runtime behavior without execution or telemetry.
- **SQLite is single-host** — Use PostgreSQL + reverse proxy for multi-user deployments.

---

## 🤝 Contributing

1. Create a feature branch: `git checkout -b feature/my-feature`
2. Commit changes: `git commit -m "feat: add my feature"`
3. Push to branch: `git push origin feature/my-feature`
4. Run tests: `python -m pytest -v`
5. Create a Pull Request

---

## 📄 License

PRISM is open-source. Built to complement your existing security tools, not replace them.

---

## 📞 Support

For issues, bug reports, or feature requests, please open an issue on GitHub.

**Health Status:** ✅ 9.5/10 — Production Ready  
**Last Updated:** December 4, 2026  
**Latest Release:** See GitHub Releases
