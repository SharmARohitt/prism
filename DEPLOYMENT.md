# PRISM Production Deployment Guide

**Version:** 1.0  
**Last Updated:** December 4, 2026  
**Status:** Production Ready (Health: 9.5/10)

This guide covers everything needed to deploy PRISM to a production environment with high availability, security, and observability.

---

## Table of Contents

1. [Pre-Deployment Checklist](#pre-deployment-checklist)
2. [System Requirements](#system-requirements)
3. [Database Setup](#database-setup)
4. [Backend Deployment](#backend-deployment)
5. [Frontend Deployment](#frontend-deployment)
6. [Networking & Reverse Proxy](#networking--reverse-proxy)
7. [Monitoring & Alerting](#monitoring--alerting)
8. [Backup & Recovery](#backup--recovery)
9. [Scaling Considerations](#scaling-considerations)
10. [Incident Response](#incident-response)
11. [Operational Runbooks](#operational-runbooks)

---

## Pre-Deployment Checklist

Before deploying to production, complete all items below:

- [ ] All 405+ backend tests passing (`python -m pytest -q`)
- [ ] All 46 frontend tests passing (`npm test`)
- [ ] Performance benchmark confirms optimization (`python -m prism.core.explanation_benchmark`)
- [ ] Security modules load without error (`python -c "from prism.core import prompt_safety, secrets"`)
- [ ] Environment variables configured (see [Environment Variables](#environment-variables))
- [ ] Database initialized and migrated (see [Database Setup](#database-setup))
- [ ] SSL certificates configured for HTTPS (see [Networking & Reverse Proxy](#networking--reverse-proxy))
- [ ] GitHub PAT with `repo` scope created (for PR approval/merge)
- [ ] Webhook secret generated: `python -c "import secrets; print(secrets.token_hex(32))"`
- [ ] Ollama instance running (or deterministic fallback enabled)
- [ ] Logs directory writable by backend process
- [ ] Git mirror directory created with appropriate permissions
- [ ] Backups configured (see [Backup & Recovery](#backup--recovery))
- [ ] Monitoring and alerting configured (see [Monitoring & Alerting](#monitoring--alerting))
- [ ] Incident response team briefed (see [Incident Response](#incident-response))

---

## System Requirements

### Minimum Specification

| Component | Minimum | Recommended | Notes |
|-----------|---------|-------------|-------|
| CPU | 2 cores | 4+ cores | Backend processing + git operations |
| RAM | 8 GB | 32 GB | Ollama (7B model) needs ~8 GB; additional headroom for indexing |
| Disk | 100 GB | 500 GB+ | Git mirrors grow with repo size; allow growth room |
| Network | 10 Mbps | 100+ Mbps | GitHub API calls, webhook delivery |
| OS | Ubuntu 20.04+ | Ubuntu 22.04 LTS | Docker support required for Ollama |

### Software Stack

```
Node.js: 18.0+
Python: 3.11+
Git: 2.40+
PostgreSQL: 14+ (production) or SQLite (dev)
Ollama: Latest (optional)
Docker: 20.10+ (for Ollama containerization)
```

### Ports

| Port | Service | Protocol | Access |
|------|---------|----------|--------|
| 3000 | Frontend (Next.js) | HTTP/HTTPS | External (via reverse proxy) |
| 8000 | Backend (FastAPI) | HTTP/HTTPS | Internal (via reverse proxy) |
| 11434 | Ollama | HTTP | Internal only |
| 5432 | PostgreSQL | TCP | Internal only |
| 22 | SSH | TCP | Bastion/admin only |

---

## Database Setup

### PostgreSQL (Production)

```bash
# 1. Install PostgreSQL 14+
apt-get update && apt-get install -y postgresql-14 postgresql-contrib-14

# 2. Create application database
sudo -u postgres psql <<EOF
CREATE DATABASE prism OWNER prism_app;
CREATE USER prism_app WITH PASSWORD 'your-secure-password-here';
GRANT ALL PRIVILEGES ON DATABASE prism TO prism_app;
ALTER ROLE prism_app SET search_path TO public;
EOF

# 3. Configure PostgreSQL for production
# Edit /etc/postgresql/14/main/postgresql.conf
# - max_connections = 200 (allow backend pool + monitoring)
# - shared_buffers = 25% of RAM (e.g., 8 GB on 32 GB system)
# - effective_cache_size = 50% of RAM
# - work_mem = (RAM / max_connections) * 2
# - maintenance_work_mem = 2 GB
# - random_page_cost = 1.1 (for SSD storage)

# 4. Enable SSL for PostgreSQL connections (RECOMMENDED)
# Generate certificates: postgresql-setup initdb
# Edit /etc/postgresql/14/main/postgresql.conf:
# - ssl = on
# - ssl_cert_file = '/etc/ssl/certs/server.crt'
# - ssl_key_file = '/etc/ssl/private/server.key'
# - ssl_protocols = 'TLSv1.2,TLSv1.3'

# 5. Start PostgreSQL
systemctl restart postgresql
systemctl enable postgresql

# 6. Test connection
psql -h localhost -U prism_app -d prism -c "SELECT version();"
```

### Environment Configuration

Add to `.env`:

```bash
DATABASE_URL=postgresql://prism_app:your-password@localhost:5432/prism
# Or with SSL:
# DATABASE_URL=postgresql://prism_app:your-password@localhost:5432/prism?sslmode=require
```

### Automatic Schema Migration

PRISM creates missing tables on startup. No manual migration script needed. To verify schema:

```bash
python -c "
from prism.db import engine, Base
from sqlalchemy import inspect

inspector = inspect(engine)
tables = inspector.get_table_names()
print(f'✓ Schema initialized: {len(tables)} tables')
for table in sorted(tables):
    print(f'  - {table}')
"
```

---

## Backend Deployment

### Setup

```bash
# 1. Clone repository
git clone https://github.com/HackQuest/Prism.git /opt/prism
cd /opt/prism/backend

# 2. Create system user
useradd -m -s /bin/bash -d /opt/prism prism
chown -R prism:prism /opt/prism

# 3. Create virtual environment
su - prism
python3.11 -m venv .venv
source .venv/bin/activate

# 4. Install production dependencies
pip install -U pip setuptools wheel
pip install -r requirements.txt

# 5. Create runtime directories
mkdir -p data/git-mirrors logs
chmod 750 logs

# 6. Configure environment
cp ../.env.example ../.env
# EDIT .env with production values (see Environment Variables section)
```

### Running the Backend

#### Systemd Service (Recommended)

Create `/etc/systemd/system/prism-backend.service`:

```ini
[Unit]
Description=PRISM Backend (FastAPI)
After=network.target postgresql.service
Wants=postgresql.service

[Service]
Type=notify
User=prism
Group=prism
WorkingDirectory=/opt/prism/backend
Environment="PATH=/opt/prism/backend/.venv/bin"
ExecStart=/opt/prism/backend/.venv/bin/python -m uvicorn prism.main:app \
    --host 127.0.0.1 \
    --port 8000 \
    --workers 4 \
    --worker-class uvicorn.workers.UvicornWorker \
    --log-level info
Restart=always
RestartSec=10

# Security hardening
PrivateTmp=yes
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/opt/prism/backend/data /opt/prism/backend/logs

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
systemctl daemon-reload
systemctl enable prism-backend
systemctl start prism-backend
systemctl status prism-backend
```

#### Docker (Alternative)

Create `Dockerfile.backend`:

```dockerfile
FROM python:3.11-slim

WORKDIR /app/backend

# Install system dependencies
RUN apt-get update && apt-get install -y \
    git build-essential \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY . .

# Create runtime user
RUN useradd -m -u 1000 prism && chown -R prism:prism /app
USER prism

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD python -c "import httpx; httpx.get('http://localhost:8000/health').raise_for_status()"

EXPOSE 8000
CMD ["uvicorn", "prism.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "4"]
```

Build and run:

```bash
docker build -f Dockerfile.backend -t prism-backend:1.0 .
docker run -d \
    --name prism-backend \
    --restart always \
    -p 127.0.0.1:8000:8000 \
    -e DATABASE_URL=postgresql://... \
    -v /opt/prism/data:/app/backend/data \
    prism-backend:1.0
```

---

## Frontend Deployment

### Production Build

```bash
cd /opt/prism/frontend

# Install dependencies
npm ci  # Use ci instead of install for reproducible builds

# Build
npm run build

# Verify build succeeded
test -d .next && echo "✓ Build successful" || echo "✗ Build failed"
```

### Running the Frontend

#### Systemd Service

Create `/etc/systemd/system/prism-frontend.service`:

```ini
[Unit]
Description=PRISM Frontend (Next.js)
After=network.target prism-backend.service
Wants=prism-backend.service

[Service]
Type=simple
User=prism
Group=prism
WorkingDirectory=/opt/prism/frontend
Environment="NODE_ENV=production"
Environment="NEXT_PUBLIC_API_URL="
ExecStart=/usr/bin/node /opt/prism/frontend/.next/standalone/server.js \
    --hostname 127.0.0.1 \
    --port 3000
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

#### Docker

```dockerfile
FROM node:18-alpine as builder

WORKDIR /app/frontend
COPY package*.json ./
RUN npm ci

COPY . .
RUN npm run build

FROM node:18-alpine

WORKDIR /app
COPY --from=builder /app/frontend/.next/standalone ./
COPY --from=builder /app/frontend/public ./public
COPY --from=builder /app/frontend/.next/static ./.next/static

HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
    CMD wget --quiet --tries=1 --spider http://localhost:3000/ || exit 1

EXPOSE 3000
CMD ["node", "server.js", "--hostname", "0.0.0.0", "--port", "3000"]
```

---

## Networking & Reverse Proxy

### Nginx Configuration (Recommended)

Create `/etc/nginx/sites-available/prism`:

```nginx
# Redirect HTTP to HTTPS
server {
    listen 80;
    listen [::]:80;
    server_name prism.example.com;

    location /.well-known/acme-challenge/ {
        root /var/www/certbot;
    }

    location / {
        return 301 https://$server_name$request_uri;
    }
}

# HTTPS
server {
    listen 443 ssl http2;
    listen [::]:443 ssl http2;
    server_name prism.example.com;

    # SSL Certificates (use Let's Encrypt)
    ssl_certificate /etc/letsencrypt/live/prism.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/prism.example.com/privkey.pem;

    # SSL Hardening
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;
    ssl_prefer_server_ciphers on;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 10m;

    # Security Headers
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header X-Frame-Options "SAMEORIGIN" always;
    add_header X-XSS-Protection "1; mode=block" always;
    add_header Referrer-Policy "strict-origin-when-cross-origin" always;

    # Rate limiting
    limit_req_zone $binary_remote_addr zone=api_limit:10m rate=10r/s;
    limit_req_zone $binary_remote_addr zone=webhook_limit:10m rate=100r/s;

    # Frontend
    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # WebSocket support
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }

    # Backend API
    location /api/ {
        limit_req zone=api_limit burst=50 nodelay;

        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # Increase timeout for long-running indexing jobs
        proxy_read_timeout 600s;
        proxy_connect_timeout 60s;
        proxy_send_timeout 60s;

        # Buffering for large responses
        proxy_buffering on;
        proxy_buffer_size 128k;
        proxy_buffers 256 16k;
    }

    # Webhooks (higher rate limit)
    location /api/webhooks/ {
        limit_req zone=webhook_limit burst=200 nodelay;

        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # Webhook timeout
        proxy_read_timeout 30s;
    }

    # Health check endpoint (internal only)
    location /health {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;

        # Only allow from localhost
        allow 127.0.0.1;
        deny all;
    }
}
```

Enable the site:

```bash
ln -s /etc/nginx/sites-available/prism /etc/nginx/sites-enabled/
nginx -t  # Verify syntax
systemctl restart nginx
```

### SSL Certificate Setup (Let's Encrypt)

```bash
# Install Certbot
apt-get install -y certbot python3-certbot-nginx

# Obtain certificate
certbot certonly --nginx -d prism.example.com --agree-tos --email admin@example.com

# Auto-renewal
systemctl enable certbot.timer
systemctl start certbot.timer
```

---

## Monitoring & Alerting

### Prometheus Metrics

PRISM exports Prometheus metrics at `/metrics` (requires backend modification, or use Prometheus pushgateway).

Create `prometheus.yml`:

```yaml
global:
  scrape_interval: 15s
  evaluation_interval: 15s

scrape_configs:
  - job_name: 'prism-backend'
    static_configs:
      - targets: ['127.0.0.1:8000']
    metrics_path: '/metrics'

  - job_name: 'prism-frontend'
    static_configs:
      - targets: ['127.0.0.1:3000']
    metrics_path: '/_next/metrics'
```

### Key Metrics to Monitor

```
# Backend
prism_git_mirror_latency_seconds — git fetch time per repository
prism_indexing_duration_seconds — time to re-index changed files
prism_llm_call_count_total — cumulative LLM API calls
prism_job_queue_depth — pending background jobs
prism_webhook_verification_failures_total — HMAC validation failures
prism_security_audit_log_entries_total — credential access events

# Frontend
next_request_duration_seconds — HTTP request latency
next_routes_total — HTTP requests by route

# System
process_resident_memory_bytes — Backend memory usage
process_cpu_seconds_total — Backend CPU time
postgresql_connections — Active database connections
```

### Alerting Rules

Create `alerts.yml`:

```yaml
groups:
  - name: prism
    interval: 1m
    rules:
      - alert: BackendDown
        expr: up{job="prism-backend"} == 0
        for: 5m
        annotations:
          summary: "PRISM backend is down"

      - alert: HighMemoryUsage
        expr: process_resident_memory_bytes{job="prism-backend"} > 7_000_000_000
        for: 10m
        annotations:
          summary: "Backend memory usage > 7 GB"

      - alert: JobQueueBacklog
        expr: prism_job_queue_depth > 100
        for: 15m
        annotations:
          summary: "Background job queue backlog > 100"

      - alert: DatabaseConnectionPoolExhausted
        expr: postgresql_connections > 180
        for: 5m
        annotations:
          summary: "Database connection pool nearly full"

      - alert: WebhookVerificationFailures
        expr: rate(prism_webhook_verification_failures_total[5m]) > 0.1
        for: 5m
        annotations:
          summary: "Webhook HMAC verification failures > 0.1/sec"
```

### Logging Setup

Configure structured logging in `~/.prism/.env`:

```bash
LOG_LEVEL=info
# Logs are written to stdout (captured by systemd journalctl)
```

View logs:

```bash
# Real-time logs
journalctl -u prism-backend -f

# Last N lines
journalctl -u prism-backend -n 100

# By log level
journalctl -u prism-backend -p err
```

---

## Backup & Recovery

### Database Backup

```bash
#!/bin/bash
# /usr/local/bin/backup-prism-db.sh

BACKUP_DIR="/backups/prism"
DATE=$(date +%Y%m%d_%H%M%S)

mkdir -p $BACKUP_DIR

# Full database backup
pg_dump -h localhost -U prism_app -d prism | gzip > $BACKUP_DIR/prism_$DATE.sql.gz

# Verify backup
if gzip -t $BACKUP_DIR/prism_$DATE.sql.gz; then
    echo "✓ Backup successful: $BACKUP_DIR/prism_$DATE.sql.gz"
else
    echo "✗ Backup verification failed"
    exit 1
fi

# Keep last 7 backups, remove older
find $BACKUP_DIR -name "prism_*.sql.gz" -mtime +7 -delete
```

Schedule daily backups:

```bash
# Add to crontab -e
0 2 * * * /usr/local/bin/backup-prism-db.sh
```

### Git Mirror Backup

```bash
#!/bin/bash
# Backup Git mirrors to S3

MIRROR_DIR="/opt/prism/backend/data/git-mirrors"
S3_BUCKET="s3://prism-backups"

# Sync to S3 (incremental)
aws s3 sync $MIRROR_DIR $S3_BUCKET/git-mirrors --delete

# Verify
aws s3 ls $S3_BUCKET/git-mirrors/
```

Schedule:

```bash
# Add to crontab -e
0 3 * * * /usr/local/bin/backup-git-mirrors.sh
```

### Recovery Procedure

**Database recovery:**

```bash
# 1. Stop backend
systemctl stop prism-backend

# 2. Create new empty database
dropdb -U postgres prism
createdb -U postgres -O prism_app prism

# 3. Restore from backup
zcat /backups/prism/prism_20261204_020000.sql.gz | \
    psql -U prism_app -d prism

# 4. Verify recovery
psql -U prism_app -d prism -c "SELECT COUNT(*) as repository_count FROM repositories;"

# 5. Restart backend
systemctl start prism-backend
```

---

## Scaling Considerations

### Horizontal Scaling (Multiple Backends)

```
┌─────────────┐
│   Nginx     │ (reverse proxy, load balancer)
└──────┬──────┘
       │
   ┌───┴───┬───────┬───────┐
   │       │       │       │
┌──▼─┐ ┌──▼─┐ ┌──▼─┐ ┌──▼─┐
│ BE1│ │ BE2│ │ BE3│ │ BE4│  (FastAPI instances)
└──┬─┘ └──┬─┘ └──┬─┘ └──┬─┘
   │      │      │      │
   └──────┴──────┴──────┘
        │
      ┌─▼────────┐
      │PostgreSQL│ (shared database)
      └──────────┘
```

**Nginx load balancing:**

```nginx
upstream prism_backend {
    least_conn;  # Route to least-connected backend
    server 127.0.0.1:8001;
    server 127.0.0.1:8002;
    server 127.0.0.1:8003;
    server 127.0.0.1:8004;

    keepalive 32;
}

server {
    listen 443 ssl http2;
    # ... SSL config ...

    location /api/ {
        proxy_pass http://prism_backend;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
    }
}
```

### Database Scaling

**Connection pooling with PgBouncer:**

```ini
# /etc/pgbouncer/pgbouncer.ini

[databases]
prism = host=localhost dbname=prism user=prism_app

[pgbouncer]
pool_mode = transaction
max_client_conn = 1000
default_pool_size = 25
reserve_pool_size = 5
reserve_pool_timeout = 3
max_db_connections = 100
```

**Read replicas (for scaling reads):**

```bash
# Primary database continues to handle writes
# Create read replica for /api/*/read endpoints

# Replication slot on primary
SELECT * FROM pg_create_physical_replication_slot('prism_replica');

# Configure replica streaming
# Update backend to use replica for read-only queries
```

### Caching Layer

Add Redis for session/cache:

```python
# backend/prism/cache.py
import redis

redis_client = redis.Redis(
    host='localhost',
    port=6379,
    db=0,
    decode_responses=True
)

# Cache repository metadata
def get_repo_cached(repo_id: str):
    cache_key = f"repo:{repo_id}"
    cached = redis_client.get(cache_key)
    if cached:
        return json.loads(cached)
    
    repo = db.query(Repository).filter(Repository.id == repo_id).first()
    redis_client.setex(cache_key, 3600, json.dumps(repo.to_dict()))
    return repo
```

---

## Incident Response

### On-Call Runbook

**Alert:** Backend is down (prism-backend service stopped)

```
1. Confirm alert
   - Check: systemctl status prism-backend
   - Check: journalctl -u prism-backend -n 20

2. Gather context
   - Backend logs: journalctl -u prism-backend -n 100 | grep -i error
   - Database: psql -U prism_app -d prism -c "SELECT COUNT(*) FROM repositories;"
   - Disk space: df -h /opt/prism

3. Investigate root cause
   a. If OOM: Check memory usage, increase container limits, restart
   b. If DB error: Check PostgreSQL status, verify credentials
   c. If code error: Check recent git commits, revert if necessary
   d. If network: Check DNS resolution, firewall rules, Nginx status

4. Remediate
   - Restart service: systemctl restart prism-backend
   - Verify: curl -s http://localhost:8000/health | jq .
   - Monitor: tail -f journalctl -u prism-backend

5. Post-incident
   - Document timeline in incident log
   - Root cause analysis (RCA)
   - Action items to prevent recurrence
```

**Alert:** High memory usage (Backend > 7 GB)

```
1. Check active jobs
   SELECT job_type, COUNT(*) as count, 
          MIN(created_at) as oldest
   FROM analysis_jobs
   WHERE status = 'in_progress'
   GROUP BY job_type;

2. Identify long-running jobs
   SELECT id, job_type, repository_id, 
          EXTRACT(EPOCH FROM (NOW() - created_at)) as age_seconds
   FROM analysis_jobs
   WHERE status = 'in_progress'
   ORDER BY age_seconds DESC
   LIMIT 10;

3. Cancel stuck jobs (if needed)
   UPDATE analysis_jobs 
   SET status = 'failed', error = 'Manual cancellation'
   WHERE id = 'job-id' AND status = 'in_progress';

4. Increase heap/buffer size
   # Edit /etc/systemd/system/prism-backend.service
   Environment="PYTHONUNBUFFERED=1"
   Environment="MALLOC_TRIM_THRESHOLD_=131072"
   
5. Restart
   systemctl daemon-reload
   systemctl restart prism-backend
```

---

## Operational Runbooks

### Adding a New Repository

```bash
# Via API
curl -X POST http://localhost:8000/api/repositories \
  -H "Content-Type: application/json" \
  -d '{"url": "https://github.com/owner/repo"}'

# Expected response
{"id": "repo-uuid", "url": "https://github.com/owner/repo", "status": "initializing"}

# Monitor progress
watch -n 5 'curl -s http://localhost:8000/api/repositories/repo-uuid/ingestion-status | jq'
```

### Rotating Credentials

**GitHub PAT rotation:**

```bash
# 1. Generate new PAT at https://github.com/settings/tokens
# 2. Update environment
export GITHUB_TOKEN=ghp_new_token_here

# 3. Restart backend
systemctl restart prism-backend

# 4. Verify new token works
curl -H "Authorization: token $GITHUB_TOKEN" https://api.github.com/user

# 5. Revoke old PAT at https://github.com/settings/tokens
```

**Webhook secret rotation:**

```bash
# 1. Generate new secret
NEW_SECRET=$(python -c "import secrets; print(secrets.token_hex(32))")

# 2. Update environment
export WEBHOOK_SECRET=$NEW_SECRET

# 3. Restart backend
systemctl restart prism-backend

# 4. Update GitHub webhook configuration to use new secret
# https://github.com/owner/repo/settings/hooks

# 5. Test webhook delivery
# Trigger a test delivery from GitHub webhook settings
```

### Maintenance Window

```bash
# 1. Enable maintenance mode (return 503 for non-health endpoints)
# Edit /etc/nginx/sites-available/prism:
#     error_page 503 /maintenance.html;
#     return 503;
# Reload: nginx -s reload

# 2. Stop background jobs
systemctl stop prism-backend

# 3. Backup database
pg_dump -U prism_app prism | gzip > /backups/prism_maintenance.sql.gz

# 4. Run maintenance
# - Database vacuum: VACUUM; ANALYZE;
# - Log cleanup: journalctl --vacuum=time=30d
# - Git mirror cleanup: git gc in each mirror

# 5. Restart services
systemctl start prism-backend
systemctl restart prism-frontend

# 6. Disable maintenance mode
# Remove error_page line, reload nginx

# 7. Verify
curl -s https://prism.example.com/health | jq
```

---

## Support & Troubleshooting

For detailed performance tuning, see **[PERFORMANCE_GUIDE.md](./PERFORMANCE_GUIDE.md)**.  
For security fixes and compliance, see **[SECURITY_GUIDE.md](./SECURITY_GUIDE.md)**.

**Health check endpoints:**

```bash
# Backend health
curl http://localhost:8000/health | jq

# Frontend availability
curl http://localhost:3000/ | head -20

# Database connectivity
psql -U prism_app -d prism -c "SELECT version();"

# Ollama availability
curl http://localhost:11434/api/tags
```

**Common issues:**

| Issue | Solution |
|-------|----------|
| "Connection refused" on API calls | Check Nginx reverse proxy, verify backend port 8000 |
| "Database connection failed" | Verify PostgreSQL running, check credentials in .env |
| "Indexing slow" | Check PERFORMANCE_GUIDE.md for optimization tuning |
| "Webhooks not received" | Verify webhook URL is accessible, check firewall, test signature |
| "LLM unavailable" | Check Ollama running, verify OLLAMA_BASE_URL in config |

---

**Version:** 1.0  
**Last Updated:** December 4, 2026  
**Status:** Production Ready (Health: 9.5/10)

For bug reports or deployment support, please open an issue on GitHub.
