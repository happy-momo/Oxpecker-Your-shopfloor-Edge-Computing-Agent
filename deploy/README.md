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
pass: generates `config.json` (press-line demo assets fed over OPC UA — you
see the full analysis flow immediately), generates a random `hmi_pin` and
credential-encryption key, builds/installs and starts the service,
health-checks it, and prints the URL and PIN. The Windows native path also
registers a logon scheduled task for autostart (disable: `-NoAutostart`).

```bash
bash deploy/install.sh --docker    # force the Docker/Compose path
bash deploy/install.sh --systemd   # force the bare-metal systemd path
bash deploy/install.sh --demo      # no PIN generated (loopback or behind a proxy only)
bash deploy/install.sh --port 8080
bash deploy/install.sh --with-llm  # also deploy local inference (Ollama + model pull)
bash deploy/install.sh --with-sim  # also run the press-line OPC UA simulator
```

```powershell
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -Native      # force the native venv path
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -Docker      # force the Docker Desktop path
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -WithLLM     # also install Ollama + models
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -WithSim     # also run the press-line simulator
powershell -ExecutionPolicy Bypass -File deploy\install.ps1 -Port 8080 -NoAutostart
```

`--with-llm` / `-WithLLM`: the Docker path enables the compose `llm` profile
(an Ollama container plus an init job that pulls the models referenced by
`nanobot.runtime.json`; weights persist in `deploy/ollama/`). The bare-metal
path installs host Ollama and pulls models in the background. First pull
downloads GBs — until it finishes, analysis degrades gracefully while
ingestion keeps running. Standalone: `docker compose --profile llm up -d`.

`--with-sim` / `-WithSim`: starts the standalone
[press-line simulator](../simulation/README.md) — see
[§2.2](#22-press-line-simulator-sim-profile). On the Docker path it enables
the compose `sim` profile and repoints a freshly generated sample config to
`opc.tcp://pressline-sim:4840`; on the bare-metal path it runs the simulator
in the background (systemd unit / Windows logon task + background process) on
`opc.tcp://127.0.0.1:4840`, which the sample config already targets.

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
- `providers.*.timeout_s` — budget for a **single agent iteration**, not the
  whole run; the total ceiling is `total_timeout_s` (0 = auto = `timeout_s` × 3,
  matching nanobot's continuation cap). Thinking models (qwen3.5 family) can
  spend 2 truncated turns on reasoning before the answer — field-tested
  minimums are `timeout_s` ≥ 600 and `max_tokens` ≥ 8192 for them (4096 burns
  all 3 continuations on reasoning and times out), or learn/report will fail
  out of the box. Non-thinking models can go lower (the sample's routine
  tier: 300 s / 4096).
- `providers.*.context_tokens` — total context gate (input + output). The
  sample sets 16384 for all three roles: oversized prompts are refused and
  audited *before* the provider call instead of silently overflowing the
  model's window. `0` disables the check (legacy behavior).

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
  newest stable release. The pinned tag in `docker-compose.yml` follows the
  newest release — to run unreleased commits from a checkout, use `--build`.
- Local builds are multi-stage: Node compiles the HMI frontend → slim Python
  runtime; no Node in the runtime layer.
- The health check hits the real `/api/health` (includes the scheduler
  heartbeat).
- Data volume: `./data` ↔ container `/data`; upgrading the image never loses
  data.
- The config mount is **read-write** on purpose: the HMI's threshold PATCH
  writes back to `config.json` (with a runlog audit line). Switch to `:ro` if
  you disable online threshold editing or prefer immutable configuration.
- Memory limit defaults to 1 GB; adjust per device.

Environment knobs (set in the shell or `deploy/.env` — never commit secrets):

| Variable | Default | Purpose |
|---|---|---|
| `OXPECKER_PORT` | `8000` | Host port published for the HMI/API |
| `OXPECKER_SIM_PORT` | `4840` | Host port published for the press-line simulator (`sim` profile) |
| `OXPECKER_CREDENTIAL_KEY` | empty | Fernet key encrypting connector credentials; required once the HMI stores credentials — **including alert notification channels** (the webhook URL is a vault secret, see the manual's 告警通知 section). Generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `OXPECKER_OLLAMA_API_BASE` | empty | Rewrites every loopback provider `apiBase` in a workspace copy of the runtime config (explicit remote gateways are left alone). With the `llm` profile use `http://ollama:11434/v1`; for host-run Ollama use a host-gateway address |
| `NANOBOT_STREAM_IDLE_TIMEOUT_S` | `900` | Must stay above the gateway's total deadline (`providers.timeout_s` × 3 by default) so the Oxpecker client timeout is the only deadline that fires |

`OXPECKER_WORKSPACE=/data` is already set inside the image — all state lands
on the mounted volume regardless of what `config.json` says.

Single-container path without Compose (no repository checkout needed):

```bash
docker run -d --name oxpecker --restart unless-stopped \
  -p 8000:8000 \
  -v ./config.json:/app/config.json \
  -v ./data:/data \
  ghcr.io/happy-momo/oxpecker:0.14.0
```

With no config bind-mount the image boots its built-in eight-asset press-line
demo: the entrypoint starts the press-line simulator inside the container and
the agent collects over real OPC UA (demo banner, **no PIN**) — fine for a
first evaluation on loopback, never for LAN exposure. Mount your own config
with `hmi_pin` set before opening the port to the plant network.

### 2.1 Optional local inference (`llm` profile)

```bash
# .env next to docker-compose.yml — the gateway rewrites loopback apiBase to
# the ollama service hostname in a workspace copy
echo 'OXPECKER_OLLAMA_API_BASE=http://ollama:11434/v1' >> .env
docker compose --profile llm up -d
```

The profile adds an Ollama container plus a one-shot init job that pulls the
models referenced by `nanobot.runtime.json` — by default `qwen3.5:4b`
(thinking: learn/reports) and `qwen3:4b-instruct` (fast: Q&A/routine). First
run downloads ~6 GB; watch progress with
`docker logs -f oxpecker-ollama-init`. Weights persist in `deploy/ollama/`;
until they are ready, analysis degrades gracefully while ingestion keeps
running. The one-command installer (`--with-llm`) writes the `.env` entry
for you. Keep `OXPECKER_LLM_MODELS` in sync with `nanobot.runtime.json` if
you change the model presets.

**GPU passthrough (NVIDIA hosts, recommended).** By default the ollama
container runs on **CPU** — usable, but a 4B thinking learn pass can take
many minutes and hit the timeout budget. With the
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/)
installed, add the checked-in GPU override:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml --profile llm up -d
```

Field reference: an 8 GB laptop GPU (RTX 2000 Ada) runs both 4B models
(one resident at a time, ~5.8 GB peak) — interactive Q&A in 6–20 s, learn
passes in 1–5 min. See [LLM setup](../docs/llm-setup.md) for the full
latency table.

### 2.2 Press-line simulator (`sim` profile)

The automotive press-line OPC UA simulator ships inside the same image and
plays the device side of a real deployment — the agent connects to it exactly
like a remote plant PLC. See [simulation/README.md](../simulation/README.md)
for the node address table, scenario timeline, and fault-injection nodes.

```bash
# agent container + standalone simulator container (distributed drill)
docker compose --profile sim up -d
```

- The `pressline-sim` service publishes `4840` to the host
  (`OXPECKER_SIM_PORT` to change it), so a bare-metal agent can use
  `opc.tcp://127.0.0.1:4840`. Agents INSIDE compose must use the service name:
  `opc.tcp://pressline-sim:4840` (their own loopback is not the host's).
- `config.sample.json` is a ready-made "connect to the simulator" example;
  the installer's `--with-sim` repoints a fresh copy automatically.
- In the HMI: Configuration manager → add asset → connector `OPC UA`,
  endpoint as above → **Scan** discovers the press-line nodes with engineering
  units → map metrics (node ids from
  [simulation/README.md](../simulation/README.md)) → connection test → save.
- Bare metal: `bash deploy/install.sh --with-sim` (systemd unit
  `oxpecker-sim`, loopback-only) or
  `powershell ... install.ps1 -WithSim` (background process + logon task), or
  manually: `python -m simulation.pressline --port 4840`.
- Fault drills: write the `LineControl` nodes with any OPC UA client (e.g.
  UaExpert) to inject bearing wear, die crash, or a line-wide e-stop and watch
  alerts and degraded paths fire in the HMI.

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
- Re-running the one-command installer against an existing machine is safe and
  expected: it updates the already-cloned repo to the installer's own source
  (install.sh) and ALWAYS rebuilds the HMI bundle when npm is available (both
  installers) — a previously built `hmi/dist` goes stale the moment `hmi/src`
  moves, so keeping it would ship an outdated UI.
- Configuration rollback: online threshold edits (PATCH) write back to
  config.json and leave a runlog audit line; if something goes wrong, restore
  manually following the runlog's `threshold_edit` records.

### 4.1 Rehearse it before you need it

The upgrade/rollback path is exercised by an automated rehearsal test on
every release (old-format workspace → upgrade normalization, idempotent →
knowledge export → mixed-version bundle restore → unified on-disk format).
Rehearse the same drill on YOUR box once, on the demo config, before the
first real upgrade:

1. **Export the knowledge bundle** — Settings → Knowledge backup & restore →
   Export (PIN required). This one JSON file carries every asset's learned
   MEMORY, claim ledgers, and operator feedback; snapshots and credentials
   are excluded by design. Keep it off-box.
2. **Snapshot the full state** — copy the workspace volume (`deploy/data/`
   or `/var/lib/oxpecker`), `config.json`, and the credential key. This is
   the full-fidelity rollback point; the bundle above is the portable one.
3. **Upgrade** — flip the image tag / `git pull` as above; the workspace is
   untouched and old-format files are normalized on first write.
4. **Roll back if needed** — point the tag back and `up -d`. If knowledge
   written by the newer version needs to go back too, restore the bundle in
   **replace** mode (operator signature + confirmation word, double
   confirmation). Restore validates the whole bundle before the first write
   (all-or-nothing); older bundles restore cleanly onto newer versions.

Details: [manual §7 Storage](../docs/manual.md#7-storage-and-retention-存储与保留).

### 4.2 Disk budget and self-monitoring (recommended on edge disks)

Two config keys turn the agent into its own watchdog (full reference in the
[manual](../docs/manual.md#2-configuration-reference-配置参考)):

```jsonc
"workspace_budget_mb": 2048,      // cap the whole workspace; 0 = off
"selfcheck_interval_s": 60        // self-check period (floor 30 s); 0 = off
```

- Over budget, the OLDEST snapshots are thinned round-robin (at least one
  per asset survives). Learned knowledge is **never** pruned — if knowledge
  alone exceeds the budget, a critical self alert asks a human instead.
- Self alerts (scheduler stall, LLM queue backlog, success-rate collapse,
  budget overrun) appear in the alert center as “Oxpecker itself”, survive
  fleet-wide acknowledge, and need their own signed ack. To push them to
  your ops chat, subscribe a notification channel to the `self` subject /
  `_system` asset explicitly — machine channels stay quiet about agent
  incidents by default.
- Sizing hint: set the budget to what the disk can actually spare and let
  the prune keep it there; the Settings budget gauge shows current usage,
  and the per-asset retention caps (manual §2) still apply underneath.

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
6. Settings → Knowledge backup & restore → export the bundle once and store
   it off-box — the rehearsal in §4.1 starts here.
7. If `selfcheck_interval_s` is enabled: Settings → runtime stats shows the
   self-check parameters and (with a budget set) the disk-budget gauge.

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

## 7. Secure access & TLS (required in production)

### 7.1 Security model — single-user B/S access

Oxpecker's HMI is a **single-user browser/server terminal**: one shared access
PIN (`hmi_pin`), one HMAC bearer session per browser. It deliberately has no
user accounts, roles, or per-person audit — the audit trail records actions,
not identities. Scope the deployment accordingly (one cell / one line, one
operator seat). What the model DOES guarantee:

- **Credential rotation in the UI**: Settings → Access security → change PIN.
  New PINs must be ≥ 8 characters (letters allowed). Legacy short PINs keep
  working after an upgrade but the UI and startup log flag them — rotate on
  day one. Rotation persists to `config.json` and takes effect immediately,
  no restart.
- **Session revocation**: changing the PIN or signing out revokes **every**
  issued token instantly for new requests; open SSE streams re-verify the
  credential generation at each event / 25 s heartbeat and close within one
  heartbeat. The rotating session alone is handed a fresh token and continues
  uninterrupted.
- **Brute-force lockout**: 5 wrong PINs in 5 minutes → 5-minute lockout;
  attempt counters are visible on `/api/version`.

### 7.2 HTTPS — three supported shapes

**(a) Built-in TLS (bare metal, no proxy).** Set both PEM paths in the config;
the web server then speaks HTTPS natively:

```jsonc
"hmi_ssl_certfile": "/etc/oxpecker/tls/oxpecker.crt",
"hmi_ssl_keyfile":  "/etc/oxpecker/tls/oxpecker.key"
```

Self-signed certificate for a plant host (10-year, IP + hostname SANs):

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
  -keyout oxpecker.key -out oxpecker.crt \
  -subj "/CN=oxpecker.plant.local" \
  -addext "subjectAltName=DNS:oxpecker.plant.local,IP:192.168.1.50"
```

Install the certificate (or its CA) into the operator browsers' trust store
to remove the warning. Missing/mismatched files refuse startup with a clear
error.

**(b) Compose TLS profile (docker).** `docker compose --profile tls up -d`
adds a Caddy front on `:8443` (`OXPECKER_TLS_PORT` to change) using the
checked-in [Caddyfile](Caddyfile) — automatic internal CA, SSE-safe. Bind the
plain-HTTP port to loopback so the LAN only reaches the TLS face:

```bash
# deploy/.env
OXPECKER_BIND=127.0.0.1
```

Export the CA root for browser trust:
`docker exec oxpecker-caddy cat /data/caddy/pki/authorities/local/root.crt`,
or mount a real plant certificate and switch the Caddyfile `tls` line.

**(c) Enterprise reverse proxy.** The oxpecker service speaks plain HTTP
behind your existing TLS terminator. Minimal Caddy example (automatic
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