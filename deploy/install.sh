#!/usr/bin/env bash
# Oxpecker — one-command deployment.
#
#   bash deploy/install.sh            # auto-detect: Docker if available, else bare-metal systemd
#   bash deploy/install.sh --docker   # force the Docker/Compose path
#   bash deploy/install.sh --systemd  # force the bare-metal systemd path
#   bash deploy/install.sh --demo     # keep hmi_pin out of the generated config (loopback-only bind)
#   bash deploy/install.sh --port 8080
#   bash deploy/install.sh --with-llm # also deploy local inference (Ollama + model pull)
#   bash deploy/install.sh --with-sim # also run the press-line OPC UA simulator
#
# What it does (both paths):
#   1. generates deploy/config.json from config.sample.json (OPC UA sources
#      pointing at the press-line simulator — swap the "sources" section for
#      real plant connectors later; the HMI's configuration editor can also
#      do that at runtime);
#   2. generates a random hmi_pin and a Fernet OXPECKER_CREDENTIAL_KEY
#      (connector credential vault), printing where they were saved;
#   3. starts the service and health-checks it, then prints the URL.
#
# Everything lands next to this script (Docker path) or in the standard
# system locations (systemd path). Re-running is idempotent: existing
# config/secret files are never overwritten.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

MODE="auto"       # auto | docker | systemd
DEMO_PIN="no"
PORT="8000"
WITH_LLM="no"
WITH_SIM="no"

for arg in "$@"; do
  case "$arg" in
    --docker)  MODE="docker" ;;
    --systemd) MODE="systemd" ;;
    --demo)    DEMO_PIN="yes" ;;
    --with-llm) WITH_LLM="yes" ;;
    --with-sim) WITH_SIM="yes" ;;
    --port)    shift; PORT="${1:-8000}" ;;
    --port=*)  PORT="${arg#*=}" ;;
    -h|--help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

say()  { printf '\033[1;32m[install]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[install]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[install]\033[0m %s\n' "$*" >&2; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }

rand_pin()   { head -c 64 /dev/urandom | tr -dc '0-9' | head -c 6; }
rand_fernet() { python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())' 2>/dev/null \
    || python3 -c 'import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())'; }

# models referenced by nanobot.runtime.json's modelPresets — pulled by
# --with-llm so the deployed agent can actually analyse, not just collect.
LLM_MODELS=("qwen3.5:4b" "qwen3:4b-instruct")

# ---------------------------------------------------------------- config --
gen_config() {
  local dest="$1"
  if [[ -s "$dest" ]]; then
    say "config exists, kept: $dest"
    return
  fi
  cp "$REPO_DIR/config.sample.json" "$dest"
  # defaults.config_path resolves relative to the config file's directory —
  # the runtime config must sit next to it (same rule as the Dockerfile).
  cp "$REPO_DIR/nanobot.runtime.json" "$(dirname "$dest")/nanobot.runtime.json"
  local pin="none"
  if [[ "$DEMO_PIN" == "yes" ]]; then
    warn "--demo: no PIN; the service must stay loopback-only or behind a proxy"
  else
    pin="$(rand_pin)"
    python3 - "$dest" "$pin" <<'PY'
import json, sys, pathlib
path, pin = pathlib.Path(sys.argv[1]), sys.argv[2]
cfg = json.loads(path.read_text(encoding="utf-8"))
cfg["hmi_pin"] = pin
path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
    say "hmi_pin generated: $pin  (also in the secrets file)"
  fi
  say "config written: $dest (OPC UA sources → press-line simulator; edit \"sources\" for real plant connectors)"
}

# ------------------------------------------------------------------ docker --
deploy_docker() {
  have docker || die "docker not found — install Docker, or run with --systemd"
  docker compose version >/dev/null 2>&1 || die "docker compose plugin missing — install docker-compose-v2"

  local cfg="$SCRIPT_DIR/config.json"
  local env="$SCRIPT_DIR/.env"
  gen_config "$cfg"

  if [[ -s "$env" ]]; then
    say "secrets file exists, kept: $env"
  else
    {
      echo "# Oxpecker deploy secrets — keep out of any backup that leaves the host"
      echo "OXPECKER_CREDENTIAL_KEY=$(rand_fernet)"
    } > "$env"
    chmod 600 "$env"
    say "Fernet credential key generated: $env"
  fi

  # compose reads config.json/.env from this directory; expose the chosen port
  if ! grep -q '"OXPECKER_PORT"' "$env" 2>/dev/null; then
    echo "OXPECKER_PORT=$PORT" >> "$env"
  fi
  local profile_args=()
  if [[ "$WITH_SIM" == "yes" ]]; then
    # standalone simulator container; the agent reaches it by compose service
    # name (its own loopback is NOT the host's), so rewrite the fresh sample
    # config's endpoint accordingly
    profile_args+=(--profile sim)
    python3 - "$cfg" <<'PY'
import json, sys, pathlib
path = pathlib.Path(sys.argv[1])
cfg = json.loads(path.read_text(encoding="utf-8"))
for src in cfg.get("sources", []):
    if src.get("url", "").startswith("opc.tcp://127.0.0.1:4840"):
        src["url"] = "opc.tcp://pressline-sim:4840"
path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
    say "config sources repointed to opc.tcp://pressline-sim:4840 (compose network)"
  fi
  if [[ "$WITH_LLM" == "yes" ]]; then
    # gateway rewrites the runtime config's loopback apiBase to the service
    # hostname (workspace copy); the llm profile adds ollama + model puller
    if ! grep -q '^OXPECKER_OLLAMA_API_BASE=' "$env" 2>/dev/null; then
      echo "OXPECKER_OLLAMA_API_BASE=http://ollama:11434/v1" >> "$env"
    fi
    profile_args+=(--profile llm)
  fi
  # patch the compose port mapping without touching the checked-in default
  sed -i.bak "s/\"8000:8000\"/\"\${OXPECKER_PORT:-8000}:8000\"/" "$SCRIPT_DIR/docker-compose.yml"

  # Pre-create the data volume: a bind mount auto-created by the docker
  # daemon lands root:root, but the container runs as uid 10001 — first boot
  # then dies with PermissionError: /data/assets. Give the dir to the
  # container user up front (chmod fallback where sudo is unavailable).
  mkdir -p "$SCRIPT_DIR/data"
  if ! chown 10001:10001 "$SCRIPT_DIR/data" 2>/dev/null; then
    if [[ "$(id -u)" -ne 0 ]] && have sudo; then
      sudo chown 10001:10001 "$SCRIPT_DIR/data" || true
    fi
  fi
  if [[ "$(stat -c '%u' "$SCRIPT_DIR/data")" != "10001" ]]; then
    warn "could not chown ./data to uid 10001 — if the container fails on boot, run:"
    warn "  sudo chown 10001:10001 $SCRIPT_DIR/data"
  fi

  say "building & starting (first build compiles the HMI — a few minutes)…"
  (cd "$SCRIPT_DIR" && docker compose "${profile_args[@]}" up -d --build)
  if [[ "$WITH_LLM" == "yes" ]]; then
    say "model pull runs in the background (GBs on first run): docker logs -f oxpecker-ollama-init"
  fi

  say "waiting for /api/health…"
  local i
  for i in $(seq 1 60); do
    if curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then break; fi
    sleep 2
  done
  curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1 \
    || die "health check failed — run: docker logs oxpecker"

  cat <<EOF

──────────────────────────────────────────────────────────────
  Oxpecker is up.
    URL:      http://<host-ip>:$PORT/
    PIN:      $(python3 -c "import json;print(json.load(open('$cfg'))['hmi_pin'])" 2>/dev/null)
    data:     $SCRIPT_DIR/data
    logs:     docker logs -f oxpecker
    stop:     (cd $SCRIPT_DIR && docker compose down)
──────────────────────────────────────────────────────────────
EOF
}

# ------------------------------------------------------------------ ollama --
# --with-llm on the bare-metal path: Ollama on the host (the runtime config's
# 127.0.0.1:11434 default then just works). Model pulls run in the background
# — GBs on first run; the service degrades gracefully until they land.
setup_ollama_baremetal() {
  local SUDO=""
  [[ "$(id -u)" -eq 0 ]] || SUDO="sudo"
  if ! have ollama; then
    have curl || die "--with-llm: curl needed to install Ollama (or install it manually: https://ollama.com/download)"
    say "installing Ollama (official install script)…"
    curl -fsSL https://ollama.com/install.sh | sh \
      || die "Ollama install failed — install manually, then re-run with --with-llm"
  else
    say "ollama already installed"
  fi
  if have systemctl && systemctl list-unit-files ollama.service >/dev/null 2>&1; then
    $SUDO systemctl enable --now ollama || true
  fi
  local i
  for i in $(seq 1 30); do
    if curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then break; fi
    sleep 2
  done
  curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1 \
    || die "ollama not answering on 127.0.0.1:11434 — start it (systemctl start ollama / ollama serve), then re-run"
  local pull_log="$SCRIPT_DIR/ollama-pull.log"
  say "pulling models in the background: ${LLM_MODELS[*]} (log: $pull_log)"
  nohup bash -c 'for m in "$@"; do ollama pull "$m"; done' _ "${LLM_MODELS[@]}" \
    >"$pull_log" 2>&1 &
}

# ------------------------------------------------------------- simulator --
# --with-sim on the bare-metal path: a hardened systemd unit running the
# press-line simulator from the installed checkout, loopback-only. The sample
# config's opc.tcp://127.0.0.1:4840 sources then just work.
setup_sim_baremetal() {
  local DEST="$1"
  local SUDO=""
  [[ "$(id -u)" -eq 0 ]] || SUDO="sudo"
  $SUDO tee /etc/systemd/system/oxpecker-sim.service >/dev/null <<EOF
[Unit]
Description=Oxpecker press-line OPC UA simulator (evaluation only)
After=network-online.target

[Service]
Type=simple
User=oxpecker
Group=oxpecker
WorkingDirectory=$DEST
ExecStart=$DEST/.venv/bin/python -m simulation.pressline --bind 127.0.0.1 --port 4840
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes

[Install]
WantedBy=multi-user.target
EOF
  $SUDO systemctl daemon-reload
  $SUDO systemctl enable --now oxpecker-sim
  say "press-line simulator running: opc.tcp://127.0.0.1:4840 (journalctl -u oxpecker-sim -f)"
}

# ---------------------------------------------------------------- systemd --
deploy_systemd() {
  [[ "$(id -u)" -eq 0 ]] || have sudo || die "root/sudo required for the systemd path"

  local SUDO=""
  [[ "$(id -u)" -eq 0 ]] || SUDO="sudo"

  have python3 || die "python3 not found"
  PYVER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
  [[ "$PYVER" == "3.11" || "$PYVER" == "3.12" ]] || die "python 3.11/3.12 required (found $PYVER)"

  local DEST="${OXPECKER_HOME:-/opt/oxpecker}"
  if [[ ! -d "$DEST/.git" ]]; then
    $SUDO mkdir -p "$(dirname "$DEST")"
    $SUDO git clone "$REPO_DIR" "$DEST"
  else
    # update the existing clone to THIS installer's source before rebuilding:
    # re-running the installer from a newer checkout must not leave an older
    # clone in /opt serving stale code
    say "repo already present: $DEST — updating to the installer's source"
    $SUDO git -C "$DEST" fetch "$REPO_DIR" HEAD
    $SUDO git -C "$DEST" reset --hard FETCH_HEAD
  fi

  # python deps
  $SUDO python3 -m venv "$DEST/.venv"
  $SUDO "$DEST/.venv/bin/pip" install -q -e "$DEST"
  say "python package installed: $DEST/.venv"

  # HMI bundle (runtime needs no node, but the build does)
  if have npm; then
    (cd "$DEST/hmi" && npm ci --no-audit --no-fund && npm run build)
    say "HMI bundle built: $DEST/hmi/dist"
  else
    warn "npm not found — HMI will serve the 'frontend not built' hint"
    warn "  install node 20, then: cd $DEST/hmi && npm ci && npm run build"
  fi

  # config + secrets
  $SUDO mkdir -p /etc/oxpecker /var/lib/oxpecker
  gen_config /etc/oxpecker/config.json
  if [[ -s /etc/oxpecker/credential.key ]]; then
    say "credential key exists, kept: /etc/oxpecker/credential.key"
  else
    rand_fernet | $SUDO tee /etc/oxpecker/credential.key >/dev/null
    $SUDO chmod 600 /etc/oxpecker/credential.key
    say "Fernet credential key generated: /etc/oxpecker/credential.key"
  fi

  # service user + unit
  id oxpecker >/dev/null 2>&1 || $SUDO useradd --system --no-create-home --home "$DEST" oxpecker
  $SUDO chown -R oxpecker:oxpecker "$DEST" /var/lib/oxpecker

  $SUDO tee /etc/systemd/system/oxpecker.service >/dev/null <<EOF
$(sed "s|--host 0.0.0.0 --port 8000|--host 0.0.0.0 --port $PORT|; s|^Environment=OXPECKER_WORKSPACE=.*|Environment=OXPECKER_WORKSPACE=/var/lib/oxpecker\nEnvironment=OXPECKER_CREDENTIAL_KEY=$(cat /etc/oxpecker/credential.key)|" "$DEST/deploy/oxpecker.service")
EOF
  $SUDO systemctl daemon-reload
  $SUDO systemctl enable --now oxpecker

  if [[ "$WITH_LLM" == "yes" ]]; then
    setup_ollama_baremetal
  fi
  if [[ "$WITH_SIM" == "yes" ]]; then
    setup_sim_baremetal "$DEST"
  fi

  say "waiting for /api/health…"
  local i
  for i in $(seq 1 60); do
    if curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then break; fi
    sleep 2
  done
  curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1 \
    || die "health check failed — run: journalctl -u oxpecker -n 50"

  cat <<EOF

──────────────────────────────────────────────────────────────
  Oxpecker is up.
    URL:      http://<host-ip>:$PORT/
    PIN:      $(python3 -c "import json;print(json.load(open('/etc/oxpecker/config.json'))['hmi_pin'])" 2>/dev/null)
    data:     /var/lib/oxpecker
    logs:     journalctl -u oxpecker -f
    stop:     sudo systemctl stop oxpecker
──────────────────────────────────────────────────────────────
EOF
}

# ------------------------------------------------------------------- main --
detect_mode() {
  if [[ "$MODE" != "auto" ]]; then return; fi
  if have docker && docker compose version >/dev/null 2>&1; then
    MODE="docker"; say "docker detected → compose path (force the other: --systemd)"
  else
    MODE="systemd"; say "no docker → bare-metal systemd path (force the other: --docker)"
  fi
}

detect_mode
case "$MODE" in
  docker)  deploy_docker ;;
  systemd) deploy_systemd ;;
esac
