# Production Deployment Guide

This playbook describes how to run Flamehaven FileSearch in a secured,
observable environment. Adjust to match your infrastructure.

---

## 1. Reference Architecture

```
[Client] -> [Reverse Proxy / WAF] -> [Flamehaven API (Uvicorn/Gunicorn)] -> [Document Storage]
                                                      |
                                                      +--> [Prometheus/Grafana]
```

- Reverse proxy terminates TLS (nginx, Traefik, Cloudflare).
- API runs as non-root user.
- Persistent storage mounted at `/app/data`.

---

## 2. Docker Deployment

```bash
docker build -t flamehaven-filesearch:1.12.1 .

docker run -d --name flamehaven \
  -p 8000:8000 \
  -e GEMINI_API_KEY=$GEMINI_API_KEY \
  -e FLAMEHAVEN_ADMIN_KEY=$FLAMEHAVEN_ADMIN_KEY \
  -e DEFAULT_MODEL=gemini-3.5-flash-lite \
  -e ENVIRONMENT=production \
  -v /srv/flamehaven/data:/app/data \
  flamehaven-filesearch:1.12.1
```

**Tips**

- Keep the volume: `/app/data` holds the documents (`PERSIST_PATH=/app/data/index`
  in the image), the API keys and the usage data.
- `FLAMEHAVEN_ADMIN_KEY` is needed to create API keys (`POST /api/admin/keys`).
- Use `--restart unless-stopped`.
- On Kubernetes, add readiness probe hitting `/health`.

---

## 3. Systemd Service (Bare Metal)

`/etc/systemd/system/flamehaven.service`

```ini
[Unit]
Description=Flamehaven FileSearch API
After=network.target

[Service]
# GEMINI_API_KEY=... and FLAMEHAVEN_ADMIN_KEY=..., readable for root only
EnvironmentFile=/etc/flamehaven.env
Environment="ENVIRONMENT=production"
Environment="PERSIST_PATH=/srv/flamehaven/data/index"
WorkingDirectory=/opt/flamehaven
ExecStart=/opt/flamehaven/.venv/bin/flamehaven-api
User=flamehaven
Group=flamehaven
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Enable with `systemctl enable --now flamehaven`.

---

## 4. Reverse Proxy & TLS

Example nginx snippet:

```nginx
server {
    listen 443 ssl;
    server_name search.example.com;

    ssl_certificate /etc/letsencrypt/live/search/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/search/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Host $host;
    }
}
```

nginx refuses uploads above 1 MB unless `client_max_body_size` is set (e.g. `51m`).

Wrong keys and rate limits are counted per address. If the proxy runs on another
computer or in another container, set `FORWARDED_ALLOW_IPS` to its address; otherwise the
server sees all visitors as one.

---

## 5. Scaling Strategy

| Scenario | Recommendation |
|----------|---------------|
| Default | One instance with one worker |
| More load | Separate instances with separate `PERSIST_PATH` folders, e.g. one per team |

The index lives in the memory of one process. Several workers or replicas do not
see each other's uploads, and with the same `PERSIST_PATH` they would overwrite each
other's files. So the first process locks the folder; another one waits 10 seconds
for it and then stops. `flamehaven-api` always starts one worker; do not run
the app with several workers through Uvicorn or Gunicorn. In a rolling update, stop
the old server first. The lock ends with its process, also after a crash. A network
file system without locks gives a warning in the log and no protection. Uploads and searches
run in threads, so the server keeps answering while a large file is read.

---

## 6. Observability

1. **Metrics** – Scrape `/prometheus` (requires `FLAMEHAVEN_METRICS_ENABLED=1` and an admin key). Example configuration for Prometheus:
   ```yaml
   - job_name: flamehaven
     scrape_interval: 15s
     metrics_path: /prometheus
     authorization:
       credentials_file: /etc/prometheus/flamehaven_admin_key
     static_configs:
       - targets: ['flamehaven:8000']
   ```
2. **Logging** – Send STDOUT to Loki/ELK. JSON logs contain
   `service`, `version`, `request_id`, `environment`.
   The [audit log](#audit-log) is part of it.
3. **Tracing** – Propagate `X-Request-ID` through reverse proxy to correlate    
   across services.

### Audit log

Lines of the logger `flamehaven_filesearch.audit` say who opened or deleted which document
or store, and who was refused. They go to STDOUT with the rest and are kept only if you
collect it. The message is `AUDIT` and a JSON object with:

| Field | Meaning |
|-------|---------|
| `action` | `document.read`, `document.delete`, `store.delete`, and `document.list` if refused |
| `outcome` | `done`, `failed` (such as no such document) or `refused` |
| `key_id`, `key_name`, `user_id` | Whose key it was |
| `store`, `uri` | Which document |
| `granted_by` | The permission that allowed it. `search` or `stores` for a document: only because of `FLAMEHAVEN_LEGACY_DOCUMENT_ACCESS` |
| `address`, `request_id` | Where the request came from, and its number in the rest of the log |

---

## 7. PostgreSQL Backend (Optional)

Use PostgreSQL to persist local fallback metadata across restarts and optionally
back the vector store with pgvector. Metadata persistence is only used in
offline/local fallback mode (no external LLM).

**Environment variables**

```
POSTGRES_ENABLED=1
POSTGRES_DSN=postgresql://user:pass@host:5432/flamehaven
POSTGRES_SCHEMA=public
VECTOR_BACKEND=postgres
VECTOR_POSTGRES_TABLE=flamehaven_vectors
VISION_ENABLED=0
VISION_PROVIDER=auto
```

**Notes**

- Tables are auto-created on startup.
- The vector backend requires the `pgvector` extension; it is created if the user may do so.
- Documents are loaded into memory at the start. Several servers may share a database.
- Set `VECTOR_BACKEND=memory` to keep vectors in-process.
- Use a dedicated schema to isolate Flamehaven metadata.
- Restrict network access to the database host only.

---

## 8. Backups & Disaster Recovery

- **Documents**: Back up the `PERSIST_PATH` folder (`/srv/flamehaven/data` above),
  best while nothing is uploaded: a file copied in the middle of a save can be damaged.
  A file there that cannot be read at startup is kept as
  `*.unreadable-<time>` and reported in the log as an error; the store starts
  empty. `vectors-*.bin` need not be in the backup: without it the first start
  takes longer.
- **Configuration**: Store `.env.production` in secure secret manager.
- **Rotation**: Regenerate Gemini API key every 90 days. Update secrets via
  CI/CD pipeline.

---

## 9. Security Hardening

- What the server does itself, and what it does not: [SECURITY.md](../../SECURITY.md).
- Give each person or program its own key, limited with `store:NAME`. Give
  `documents:read` only to those who may read every document of these stores.
- Run container as non-root (`docker run --user 1000`, with a data folder of that user).
- Enable `ufw`/`iptables` to allow ingress only on 80/443.
- Add WAF rules for `/api/upload/*`.
- Periodically run `gitleaks` and `trufflehog` (already configured in CI).
- Keep dependencies up to date (`pip install -U flamehaven-filesearch`).

---

## 10. Production Checklist

- [ ] TLS certificate valid and auto-renewed.
- [ ] Rate limits tuned for workload.
- [ ] Prometheus scrape working; alerts configured for `errors_total` and
  `rate_limit_exceeded`.
- [ ] Backups tested.
- [ ] Runbook stored with the operations team.

