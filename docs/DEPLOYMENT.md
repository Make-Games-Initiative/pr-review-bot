# Deployment Guide

This guide describes an example two-machine deployment: a **storage host** that runs the
reviewer container (any Linux box or NAS with Docker), and an optional **GPU worker host**
that indexes repositories. Both can be the same machine.

## What happens once deployed

1. **PR opened** → webhook fires → full review posted as GitHub review with inline comments
2. **New commit pushed to PR** → webhook fires (`synchronize`) → fresh review posted automatically
3. **PR merged** → webhook fires → tech debt tracker notified → reconciliation runs → resolved items auto-closed
4. **After every review** → markdown file saved at `/data/pr-review/reviews/{owner}/{repo}/pr-{N}.md` ready to paste into a Claude session

## Prerequisites

- Storage host with Docker
- Optional: GPU worker host with Ollama + qwen3-embedding model
- A dedicated SSH deploy key on the worker host that can write to the storage host's `srclight-dbs` directory
- A private network between the two hosts (LAN or VPN) and a way to expose the webhook over HTTPS
- GitHub App created (App ID, private key .pem, installation ID, webhook secret)

---

## Step 1: Storage Host Setup

On the storage host, create the directory structure:

```bash
# Replace with your actual storage path
POOL=/srv

mkdir -p $POOL/pr-review/srclight-dbs
mkdir -p $POOL/pr-review/repos
mkdir -p $POOL/pr-review/reviews
mkdir -p $POOL/pr-review/tmp
mkdir -p $POOL/pr-review/logs
mkdir -p $POOL/pr-review/secrets

# Copy your GitHub App private key to the storage host:
# scp pr-review-bot-*.pem user@storage-host:/srv/pr-review/secrets/github-app.pem
```

---

## Step 2: GPU Worker (optional)

Runs on a machine with a GPU. Receives authenticated indexing requests, runs srclight + embeddings, and rsyncs the DBs to the storage host. Without it, reviews still run.

### Install srclight

```bash
# Install into the pr-review venv
source /opt/pull-request-review/.venv/bin/activate
pip install srclight

# Verify
srclight --version
```

### Verify Ollama

```bash
ollama list  # should show qwen3-embedding
# If not: ollama pull qwen3-embedding
```

### Run as systemd service

```bash
mkdir -p ~/.config/systemd/user

cat > ~/.config/systemd/user/pr-review-worker.service << 'EOF'
[Unit]
Description=PR Review GPU Worker
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/pull-request-review
Environment=WORKER_RSYNC_TARGET=user@storage-host:/srv/pr-review/srclight-dbs
Environment=WORKER_EMBED_MODEL=qwen3-embedding
# Shared secret; the reviewer sends it as a bearer token. /index refuses requests without it.
Environment=WORKER_TOKEN=REPLACE_WITH_A_RANDOM_TOKEN
# Bind to the private-network interface only (default is 127.0.0.1).
Environment=WORKER_HOST=192.0.2.10
ExecStart=/opt/pull-request-review/.venv/bin/pr-review-worker
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable pr-review-worker
systemctl --user start pr-review-worker

# Check it:
curl http://192.0.2.10:8800/health
```

Generate the token with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

---

## Step 3: Reviewer Container

### Copy the project to the storage host

```bash
rsync -az --exclude='.venv' --exclude='__pycache__' --exclude='.git' --exclude='tech-debt' \
  ./ \
  user@storage-host:/srv/pr-review/app/
```

### Create .env on the storage host

```bash
cat > /srv/pr-review/app/.env << 'EOF'
# GitHub App
GITHUB_APP_ID=123456
GITHUB_APP_PRIVATE_KEY_PATH=/data/pr-review/secrets/github-app.pem
GITHUB_APP_INSTALLATION_ID=12345678
# Required: the listener refuses to start with an empty or placeholder secret
GITHUB_WEBHOOK_SECRET=REPLACE_WITH_THE_APP_WEBHOOK_SECRET

# GPU worker address and shared token (omit both if you run without a worker)
WORKER_URL=http://192.0.2.10:8800
WORKER_TOKEN=REPLACE_WITH_THE_SAME_TOKEN_AS_THE_WORKER

# Storage (inside container — maps to host via volume mount)
STORAGE_ROOT=/data/pr-review

# Claude Code auth (required in Docker — get key at console.anthropic.com)
ANTHROPIC_API_KEY=sk-ant-...

# Tech debt tracker (set once deployed, empty = disabled)
TECH_DEBT_TRACKER_URL=
EOF
```

### Build and run

```bash
cd /srv/pr-review/app

docker build -f Dockerfile.reviewer -t pr-review .

docker run -d \
  --name pr-review \
  --restart unless-stopped \
  -p 8080:8080 \
  -v /srv/pr-review:/data/pr-review \
  --env-file .env \
  pr-review

# Verify
docker logs -f pr-review
curl http://localhost:8080/health
```

---

## Step 4: Expose the Webhook

GitHub must reach `POST /webhook` over HTTPS. Put port 8080 behind any HTTPS reverse
proxy or tunnel (for example nginx or Caddy with a certificate, Cloudflare Tunnel, or
Tailscale Funnel). Only the reviewer's port is exposed; the GPU worker stays on the
private network.

```bash
# Example with Tailscale Funnel, on the storage host:
tailscale funnel 8080
# This gives you a URL like: https://your-host.your-tailnet.ts.net/
```

### Update GitHub App webhook URL

1. Go to https://github.com/settings/apps/YOUR_APP → General
2. Set Webhook URL to: `https://your-host.your-tailnet.ts.net/webhook`
3. Save

---

## Step 5: Verify

1. Open or push to a PR on a repo where the app is installed
2. Watch logs: `docker logs -f pr-review`
3. Watch the worker: `journalctl --user -u pr-review-worker -f`

Expected flow:
```
GitHub → webhook → storage-host:8080
  → indexes repo via worker-host:8800 (optional)
  → runs Language Masters + cross-cutting agents (parallel Claude Code subprocesses)
  → posts formal GitHub review with inline comments
  → saves markdown to /data/pr-review/reviews/{owner}/{repo}/pr-{N}.md
```

### Auto re-review on new commits

Already handled — GitHub sends `pull_request.synchronize` on every push. The webhook triggers a full re-review automatically. Each review overwrites the previous markdown file for that PR.

### Using the markdown export

After any review, grab the findings file:

```bash
# On the storage host or a machine with the volume mounted:
cat /srv/pr-review/reviews/owner/repo/pr-7.md
```

Paste it into a Claude session:
```
Here are the review findings for my PR. Help me address each issue,
starting with critical/high. Show me the fix as a code diff.

[paste the markdown file contents]
```

---

## File Layout (storage host)

```
/srv/pr-review/
├── app/                          # pr-review source code + Dockerfile
├── srclight-dbs/                 # Indexed by GPU worker
│   └── owner/repo/.srclight/
├── repos/                        # Git clones used during review
│   └── owner/repo/
├── reviews/                      # Markdown exports (one per PR)
│   └── owner/repo/
│       ├── pr-7.md
│       └── pr-12.md
├── secrets/
│   └── github-app.pem
├── tmp/                          # Ephemeral per-review files
└── logs/
```

---

## Troubleshooting

**Worker not reachable**: `curl http://192.0.2.10:8800/health`. A 401 or 503 from `/index` means `WORKER_TOKEN` is missing on the worker or differs from the reviewer's

**Webhook not arriving**: GitHub App → Advanced → Recent Deliveries

**srclight MCP failing**: Check that srclight is installed in the Docker image and the DB path exists

**Claude Code auth in Docker**: Must set `ANTHROPIC_API_KEY` in .env — can't use interactive login in a container
