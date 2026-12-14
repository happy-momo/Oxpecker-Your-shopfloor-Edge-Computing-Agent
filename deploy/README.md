# Oxpecker Deployment Guide

[简体中文](README.zh-CN.md)

## 0. One-command deployment

Linux (Docker/Compose or bare-metal systemd):

```bash
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
bash deploy/install.sh
```

Windows industrial PCs:

```powershell
git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git
cd Oxpecker-Your-shopfloor-Edge-Computing-Agent
powershell -ExecutionPolicy Bypass -File deploy\install.ps1
```

The script auto-detects the deployment shape (Docker available → Compose;
otherwise Linux systemd / Windows native venv) and does everything in one
pass: generates `config.json` (simulator demo source — you see the full
analysis flow immediately), generates a random `hmi_pin` and
credential-encryption key, builds/installs and starts the service,
health-checks it, and prints the URL and PIN. The Windows native path also
registers a logon scheduled task for autostart (disable: `-NoAutostart`).

```bash
bash deploy/install.sh --docker    # force the Docker/Compose path
bash deploy/install.sh --systemd   # force the bare-metal systemd path
bash deploy/install.sh --demo      # no PIN generated (loopback or behind a proxy only)
bash deploy/install.sh --port 8080
bash deploy/install.sh --with-llm  # also deploy local inference (Ollama + model pull)
```

```powershell
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -Native      # force the native venv path
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -Docker      # force the Docker Desktop path
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -WithLLM     # also install Ollama + models
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -Port 8080 -NoAutostart
```

`--with-llm` / `-WithLLM`: the Docker path enables the compose `llm` profile
(an Ollama container plus an init job that pulls the models referenced by
`nanobot.runtime.json`; weights persist in `deploy/ollama/`). The bare-metal
path installs host Ollama and pulls models in the background. First pull
downloads GBs — until it finishes, analysis degrades gracefully while
ingestion keeps running. Standalone: `docker compose --profile llm up -d`.

Generated artifacts are never versioned: `deploy/config.json` (contains the
PIN), `deploy/.env` / `deploy/credential.key` (contain
`OXPECKER_CREDENTIAL_KEY`), `deploy/data/` (runtime workspace) and
`deploy/ollama/` (model weights) are all in `.gitignore`. Re-running the
script never overwrites existing configuration.

Connecting real devices: edit the `sources` section of `deploy/config.json`
(or use the HMI's configuration editor at runtime), then
`docker compose restart` / `systemctl restart oxpecker`.

---

Below are the manual deployment paths (for troubleshooting a failed
one-command run, or for customization).

## 1. Manual deployment: prepare the configuration

| Shape | Fits | Entry point |
|---|---|---|
| Docker / Compose | Industrial PCs/gateways with a container runtime | [`docker-compose.yml`](docker-compose.yml) |
| Bare-metal systemd | Older industrial PCs without Docker (common) | [`oxpecker.service`](oxpecker.service) |

```bash
cp ../config.sample.json config.json
# edit: assets / metrics / sources / providers (online model or offline Ollama)
```

Key settings:
- `workspace` — directory where all state lands (snapshots/reports/knowledge/
  audit ledger); in deployments, override it to a mounted volume with the
  `OXPECKER_WORKSPACE` environment variable.
- `hmi_pin` — **required** when exposing the service on a LAN (off by default).
- `data_freshness_s` / `max_empty_windows` — data-trust gate thresholds.

## 2. Docker / Compose

```bash
cd deploy
cp ../config.sample.json config.json && vi config.json
docker compose up -d            # pulls the published image (recommended; no build on the edge host)
# docker compose up -d --build  # build locally from the checkout (development / patched builds)
```

- Compose defaults to the published image
  `ghcr.io/happy-momo/oxpecker:<version>` (multi-arch amd64/arm64, built and
  published by the workflow triggered on every `v*` tag); `latest` tracks the
  newest stable release.
- Local builds are multi-stage: Node compiles the HMI frontend → slim Python
  runtime; no Node in the runtime layer.
- The health check hits the real `/api/health` (includes the scheduler
  heartbeat).
- Data volume: `./data` ↔ container `/data`; upgrading the image never loses
  data.
- Memory limit defaults to 1 GB; adjust per device.

Single-container path without Compose (no repository checkout needed):

```bash
docker run -d --name oxpecker --restart unless-stopped \
  -p 8000:8000 \
  -v ./config.json:/app/config.json \
  -v ./data:/data \
  ghcr.io/happy-momo/oxpecker:0.8.9
```

## 3. Bare-metal systemd

```bash
# Install the repository at /opt/oxpecker (matches oxpecker.service's WorkingDirectory)
sudo git clone https://github.com/happy-momo/Oxpecker-Your-shopfloor-Edge-Computing-Agent.git /opt/oxpecker
sudo chown -R "$USER":"$USER" /opt/oxpecker

# One-time install (dedicated venv recommended)
python3.11 -m venv /opt/oxpecker/.venv
/opt/oxpecker/.venv/bin/pip install -e /opt/oxpecker

# Build the HMI static files on the deployment or a build machine; no Node.js at runtime
cd /opt/oxpecker/hmi
npm ci && npm run build
cd /opt/oxpecker

# Directory conventions
sudo mkdir -p /etc/oxpecker /var/lib/oxpecker
sudo cp /opt/oxpecker/config.sample.json /etc/oxpecker/config.json
# Edit /etc/oxpecker/config.json: assets, sources, providers, and hmi_pin
sudo useradd -r -s /usr/sbin/nologin oxpecker
sudo chown -R oxpecker /var/lib/oxpecker

sudo cp /opt/oxpecker/deploy/oxpecker.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now oxpecker
journalctl -u oxpecker -f          # follow the logs
```

## 4. Upgrade / rollback

- Docker: change the `image:` tag in `docker-compose.yml` to the target
  version, then `docker compose pull && docker compose up -d`. Data lives on
  the volume; rolling back means pointing the tag back to the old version and
  `up -d` again. For local builds use
  `docker compose build && docker compose up -d`.
- systemd: `git pull && pip install -e . && systemctl restart oxpecker`.
- Configuration rollback: online threshold edits (PATCH) write back to
  config.json and leave a runlog audit line; if something goes wrong, restore
  manually following the runlog's `threshold_edit` records.

## 5. Verification checklist (5 minutes before go-live)

1. `curl http://<host>:8000/api/health` → `status` is not `error`, the
   scheduler heartbeat is ticking.
2. Open the HMI in a browser → the overview shows cards, live charts are
   moving (SSE connection indicator green).
3. Force a data outage (stop the source) → after consecutive empty windows
   the asset turns OFFLINE and raises an alert → acknowledge the alert with a
   handling note → the feedback ledger shows the record.
4. Ask one question → the gate refuses or answers normally; the audit page
   shows a `qa` row.
5. Settings page → the runtime-observability card shows model success rate /
   MTTA / disk usage.

## 6. Real-source commissioning (per protocol used in the deployment)

- REST: verify start/end time parameters, response path, timestamp and metric
  field mapping against a read-only test endpoint; after the connection test
  passes, wait at least one collection cycle and confirm the new snapshot's
  values and time range match the device-side response.
- MQTT: publish one JSON message with a valid timestamp and the configured
  metric fields to the target broker; confirm the live connection test
  receives it, and after saving the configuration confirm the scheduler
  produces new snapshots; after a service restart confirm re-subscription.
  Message backfill during disconnects is currently not guaranteed.
- OPC UA: verify security mode, server trust chain, client certificate/private
  key, NodeIds, node status codes, and source timestamps with the deployment
  certificate and real account; after saving, confirm periodic reads, and
  re-verify the connection after a restart.
- Modbus TCP: on the target isolated network verify Unit ID, function area,
  zero-based addressing, data type, word order, scaling, and offset; compare
  readings against the device's engineering values, and confirm continuous
  collection plus state transitions after timeouts/disconnects.
- For every connector with credentials enabled, verify credentials still work
  after a service restart, and confirm configuration API responses, logs, and
  deletion backups contain no credential values; confirm the deployment key
  is available and backed up through your operational key-management process.

## 7. TLS termination (required in production)

The oxpecker service speaks plain HTTP; the security model defaults to
"trusted LAN + PIN bearer". Across network segments or over any uncontrolled
link, put TLS termination in front. Minimal Caddy example (automatic
certificates):

```caddyfile
adviser.plant.local {
    reverse_proxy 127.0.0.1:8000
}
```

nginx equivalent:

```nginx
server {
    listen 443 ssl;
    server_name adviser.plant.local;
    ssl_certificate     /etc/nginx/certs/adviser.crt;
    ssl_certificate_key /etc/nginx/certs/adviser.key;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_read_timeout 3600s;   # SSE long connections: /stream/* must not be cut at the 60s default
        proxy_buffering off;        # SSE delivers event by event; buffering batches them up
    }
}
```

Two must-haves: `proxy_read_timeout` (the SSE heartbeat fires every 25 s, but
the read timeout before an EventSource reconnect should exceed the 600 s task
ceiling to be meaningful) and `proxy_buffering off` (otherwise alert/task
events arrive in one big batch and the HMI's "live" view becomes "delayed
replay"). To narrow the access surface by hostname, set `trusted_hosts` in
the configuration (bare hostname match, e.g. `"plant.local"`, no port).

## Access-token logging trade-off

In PIN mode, EventSource cannot carry an Authorization header, so `/stream/*`
subscriptions use a `?token=<hmac>` query parameter. Query parameters end up
in reverse-proxy access logs — a known trade-off: tokens expire after 12 h,
the HMAC signature is unforgeable, and they should only appear in controlled
operational logs. If logs are shipped to third-party aggregation, strip the
query at the proxy layer (nginx: use `$request_method $uri` instead of
`$request` in `log_format`).