#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEFAULT_INSTALL_DIR="/opt/mechmind-nexus"
DEFAULT_SYSTEMD_DIR="/etc/systemd/system"
DEFAULT_ENV_DIR="/etc/mechmind"
ORT_VERSION="1.31.0"
TARGET="${CARGO_BUILD_TARGET:-x86_64-unknown-linux-gnu}"

LOCAL_MODE="debug"
LOCAL_BIN=""
RUN_DIR="$ROOT/.run"
PID_FILE="$RUN_DIR/mechmind-local.pid"
LOG_FILE="$RUN_DIR/mechmind-local.log"

log()  { printf '%s\n' "$*"; }
fail() { printf '%s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------------------
# Embedded production templates
# ---------------------------------------------------------------------------

unit_template() {
  cat <<'UNIT'
[Unit]
Description=MechMind Nexus backend (Rust Axum, single process)
Documentation=file:///opt/mechmind-nexus/README.md
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=mechmind
Group=mechmind
WorkingDirectory=/opt/mechmind-nexus
# Secrets (JWT key, LLM API keys, admin bootstrap) come from this root-only file.
EnvironmentFile=/etc/mechmind/mechmind.env
ExecStart=/opt/mechmind-nexus/bin/mechmind-backend serve
Restart=on-failure
RestartSec=5
# Graceful shutdown: stop accepting requests and flush SQLite WAL.
KillSignal=SIGTERM
TimeoutStopSec=30

# ---- Resource limits (adjust for the host) ----
# CPU + memory caps are enforced by systemd, not by the Rust process itself.
CPUQuota=200%
MemoryHigh=1200M
MemoryMax=1500M
MemorySwapMax=0
TasksMax=256
LimitNOFILE=4096

# ---- Logging: stdout/stderr go to journald ----
StandardOutput=journal
StandardError=journal
SyslogIdentifier=mechmind-backend

# ---- Hardening ----
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/opt/mechmind-nexus/data /opt/mechmind-nexus/models
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
LockPersonality=true
CapabilityBoundingSet=
AmbientCapabilities=
# All application configuration (including data/model paths and ONNX Runtime
# library path) is supplied through the environment file above.

[Install]
WantedBy=multi-user.target
UNIT
}

env_template() {
  # Production env file is the same variable set as root .env.example;
  # only the data/model paths are rewritten for the install directory.
  local dest="${1:-$DEFAULT_INSTALL_DIR}"
  sed \
    -e "s|^MECHMIND_DB_PATH=.*|MECHMIND_DB_PATH=${dest}/data/mechmind.db|" \
    -e "s|^MECHMIND_UPLOAD_DIR=.*|MECHMIND_UPLOAD_DIR=${dest}/data/uploads|" \
    -e "s|^MECHMIND_MODELS_DIR=.*|MECHMIND_MODELS_DIR=${dest}/models|" \
    -e "s|^MECHMIND_ASSETS_DIR=.*|MECHMIND_ASSETS_DIR=${dest}/assets3d|" \
    -e "s|^MECHMIND_WEB_DIR=.*|MECHMIND_WEB_DIR=${dest}/web/dist|" \
    -e "s|^MECHMIND_EMBEDDING_MODEL_DIR=.*|MECHMIND_EMBEDDING_MODEL_DIR=${dest}/models/granite-embedding-97m-multilingual-r2|" \
    -e "s|^MECHMIND_ORT_LIB=.*|MECHMIND_ORT_LIB=${dest}/lib/libonnxruntime.so.1|" \
    -e "s|^MECHMIND_RERANKER_MODEL_DIR=.*|MECHMIND_RERANKER_MODEL_DIR=${dest}/models/reranker-mmarco-mMiniLMv2-L12-H384|" \
    "${ENV_EXAMPLE_FILE:-$ROOT/.env.example}"
}

# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

build_all() {
  local release="${1:-0}"
  local skip_frontend="${2:-0}"
  command -v cargo >/dev/null || fail "cargo not found"
  if [[ "$skip_frontend" != "1" ]]; then
    command -v npm >/dev/null || fail "npm not found"
    log "building frontend (web/dist) ..."
    (cd "$ROOT/web" && { [[ -d node_modules ]] || npm ci; } && npm run build)
  else
    [[ -f "$ROOT/web/dist/index.html" ]] || fail "web/dist/index.html missing (cannot skip frontend)"
    log "reusing existing web/dist"
  fi
  if [[ "$release" == "1" ]]; then
    log "building Rust release binary ..."
    (cd "$ROOT" && cargo build --release --locked)
  else
    log "building Rust debug binary ..."
    (cd "$ROOT" && cargo build)
  fi
}

# ---------------------------------------------------------------------------
# Release package
# ---------------------------------------------------------------------------

build_release() {
  local onnx_dir="${ONNX_RUNTIME_DIR:-}"
  local version="${VERSION:-}"
  local skip_frontend="${SKIP_FRONTEND:-0}"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --onnxruntime-dir) onnx_dir="${2:-}"; shift 2 ;;
      --version) version="${2:-}"; shift 2 ;;
      --skip-frontend) skip_frontend=1; shift ;;
      *) fail "unknown argument: $1" ;;
    esac
  done
  [[ -n "$version" ]] || version="$(date -u +%Y%m%d%H%M%S)"

  local skip_arg="$skip_frontend"
  if [[ "$skip_arg" != "1" ]]; then
    command -v npm >/dev/null || fail "npm not found"
    command -v cargo >/dev/null || fail "cargo not found"
    log "building frontend (web/dist) ..."
    (cd "$ROOT/web" && { [[ -d node_modules ]] || npm ci; } && npm run build)
  else
    [[ -f "$ROOT/web/dist/index.html" ]] || fail "web/dist/index.html missing (cannot skip frontend)"
  fi
  case "$TARGET" in
    x86_64-*) [[ "$(uname -m)" == "x86_64" ]] || fail "target $TARGET does not match host $(uname -m)" ;;
    aarch64-*) [[ "$(uname -m)" == "aarch64" || "$(uname -m)" == "arm64" ]] || fail "target $TARGET does not match host $(uname -m)" ;;
  esac
  log "building Rust release binary for $TARGET ..."
  (cd "$ROOT" && cargo build --release --locked --target "$TARGET")
  local bin="$ROOT/target/$TARGET/release/mechmind-backend"
  [[ -x "$bin" ]] || fail "binary missing: $bin"

  if [[ -z "$onnx_dir" ]]; then
    for candidate in \
      "${ORT_HOME:-}" \
      "/tmp/onnxruntime-linux-x64-${ORT_VERSION}/lib" \
      "/usr/local/lib/onnxruntime" \
      "$ROOT/build/onnxruntime/lib"; do
      [[ -n "$candidate" && -f "$candidate/libonnxruntime.so.1.31.0" ]] && { onnx_dir="$candidate"; break; }
      [[ -n "$candidate" && -f "$candidate/libonnxruntime.so.1" ]] && { onnx_dir="$candidate"; break; }
    done
  fi
  [[ -n "$onnx_dir" ]] || fail "ONNX Runtime library not found; pass --onnxruntime-dir DIR"
  local ort_so
  ort_so="$(readlink -f "$onnx_dir/libonnxruntime.so.1.31.0" 2>/dev/null || readlink -f "$onnx_dir/libonnxruntime.so.1" 2>/dev/null || true)"
  [[ -f "$ort_so" ]] || fail "libonnxruntime shared object missing in $onnx_dir"
  local providers="$(dirname "$ort_so")/libonnxruntime_providers_shared.so"

  local stage="$ROOT/dist/mechmind-nexus"
  rm -rf "$stage"
  mkdir -p "$stage"/{bin,lib,web/dist,assets3d,scripts,models}
  cp "$bin" "$stage/bin/mechmind-backend"
  chmod 0755 "$stage/bin/mechmind-backend"
  cp -L "$ort_so" "$stage/lib/libonnxruntime.so.1"
  ln -sf libonnxruntime.so.1 "$stage/lib/libonnxruntime.so"
  [[ -f "$providers" ]] && cp -L "$providers" "$stage/lib/libonnxruntime_providers_shared.so"
  cp -r "$ROOT/web/dist/." "$stage/web/dist/"
  mkdir -p "$stage/assets3d/manifests" "$stage/assets3d/experiments" "$stage/assets3d/models"
  cp "$ROOT/assets3d/seed.json" "$stage/assets3d/" 2>/dev/null || true
  cp "$ROOT/assets3d/manifests/"*.json "$stage/assets3d/manifests/" 2>/dev/null || true
  cp "$ROOT/assets3d/experiments/"*.json "$stage/assets3d/experiments/" 2>/dev/null || true
  if [[ -d "$ROOT/assets3d/models" ]]; then
    (cd "$ROOT/assets3d/models" && tar cf - --exclude='*.tmp' .) | (cd "$stage/assets3d/models" && tar xf -)
  fi
  cp "$ROOT/scripts/mechmind.sh" "$stage/scripts/mechmind.sh"
  chmod 0755 "$stage/scripts/mechmind.sh"
  cp "$ROOT/.env.example" "$stage/.env.example"
  cp "$ROOT/README.md" "$stage/README.md" 2>/dev/null || true
  cat > "$stage/PACKAGE.txt" <<EOF
name=mechmind-nexus
version=${version}
target=${TARGET}
onnxruntime=${ORT_VERSION}
built_at=$(date -u +%FT%TZ)
EOF

  local out="$ROOT/dist/mechmind-nexus-${version}-${TARGET}.tar.gz"
  tar -C "$ROOT/dist" -czf "$out" mechmind-nexus
  rm -rf "$stage"
  (cd "$ROOT/dist" && sha256sum "$(basename "$out")" > "$(basename "$out").sha256")
  log "Package: $out"
  log "Size:    $(du -h "$out" | cut -f1)"
  log "Sha256:  $(cut -d' ' -f1 "$out.sha256")"
}

# ---------------------------------------------------------------------------
# Production install
# ---------------------------------------------------------------------------

install_package() {
  local src="${1:-$ROOT}"
  local dest="${2:-$DEFAULT_INSTALL_DIR}"
  local systemd_dir="${SYSTEMD_DIR:-$DEFAULT_SYSTEMD_DIR}"
  local env_dir="${ENV_DIR:-$DEFAULT_ENV_DIR}"
  [[ "$(id -u)" -eq 0 ]] || fail "install must run as root"
  [[ -x "$src/bin/mechmind-backend" ]] || fail "not a release package: $src/bin/mechmind-backend missing"

  log "creating service user and directories ..."
  id -u mechmind >/dev/null 2>&1 || useradd --system --home-dir "$dest" --shell /usr/sbin/nologin mechmind
  mkdir -p "$dest" "$dest/data/uploads" "$dest/models" "$env_dir" "$systemd_dir"
  chown -R mechmind:mechmind "$dest/data" "$dest/models"

  log "copying code (data/, models/ and uploaded GLB are never replaced) ..."
  rm -rf "$dest.new"
  mkdir -p "$dest.new"
  cp -r "$src/bin" "$src/lib" "$src/web" "$src/assets3d" "$dest.new/"
  mkdir -p "$dest.new/scripts"
  [[ -f "$src/scripts/mechmind.sh" ]] && cp "$src/scripts/mechmind.sh" "$dest.new/scripts/"
  [[ -f "$src/.env.example" ]] && cp "$src/.env.example" "$dest.new/.env.example"
  [[ -f "$src/README.md" ]] && cp "$src/README.md" "$dest.new/"
  [[ -f "$src/PACKAGE.txt" ]] && cp "$src/PACKAGE.txt" "$dest.new/"
  # Replace only code/assets; data/ (database, uploads, user-uploaded GLB under
  # data/uploads/glb) and models/ are kept untouched.
  find "$dest" -mindepth 1 -maxdepth 1 ! -name data ! -name models -exec rm -rf {} +
  cp -a "$dest.new/." "$dest/"
  rm -rf "$dest.new"
  mkdir -p "$dest/data/uploads"
  chmod 0755 "$dest/bin/mechmind-backend"
  [[ -f "$dest/scripts/mechmind.sh" ]] && chmod 0755 "$dest/scripts/mechmind.sh"
  chown -R mechmind:mechmind "$dest"

  log "installing systemd unit ..."
  unit_template | sed "s|$DEFAULT_INSTALL_DIR|$dest|g" > "$dest/mechmind-backend.service"
  install -m 0644 "$dest/mechmind-backend.service" "$systemd_dir/mechmind-backend.service"
  rm -f "$dest/mechmind-backend.service"
  if [[ "${SKIP_SYSTEMCTL:-0}" != "1" ]]; then
    systemctl daemon-reload
  fi

  log "preparing environment file ..."
  if [[ ! -f "$env_dir/mechmind.env" ]]; then
    if [[ -f "$dest/.env.example" ]]; then
      ENV_EXAMPLE_FILE="$dest/.env.example" env_template "$dest" > "$env_dir/mechmind.env"
    else
      env_template "$dest" > "$env_dir/mechmind.env"
    fi
    chmod 0600 "$env_dir/mechmind.env"
    log "created $env_dir/mechmind.env — fill in MECHMIND_JWT_SECRET before starting"
  else
    chmod 600 "$env_dir/mechmind.env"
    log "keeping existing $env_dir/mechmind.env"
  fi

  log "enabling service (not starting automatically) ..."
  if [[ "${SKIP_SYSTEMCTL:-0}" != "1" ]]; then
    systemctl enable mechmind-backend.service >/dev/null
    if [[ "${START_SERVICE:-0}" == "1" ]]; then
      systemctl restart mechmind-backend.service
      log "service restarted"
    else
      log "service enabled; start with: systemctl start mechmind-backend"
    fi
  else
    log "SKIP_SYSTEMCTL=1: unit written to $systemd_dir, service manager untouched"
  fi
}

# ---------------------------------------------------------------------------
# Local service
# ---------------------------------------------------------------------------

read_bind() {
  local bind=""
  if [[ -f "$ROOT/.env" ]]; then
    bind="$(grep -E '^MECHMIND_BIND_ADDR=' "$ROOT/.env" | tail -1 | cut -d= -f2- || true)"
  fi
  bind="${bind:-${MECHMIND_BIND_ADDR:-127.0.0.1:8000}}"
  HOST="${bind%:*}"
  PORT="${bind##*:}"
  [[ -n "$HOST" && -n "$PORT" ]] || fail "invalid MECHMIND_BIND_ADDR: $bind"
}

running_pid() {
  [[ -f "$PID_FILE" ]] || return 1
  local pid
  pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q 'mechmind-backend' || return 1
  echo "$pid"
}

port_pid() {
  ss -ltnpH "sport = :$PORT" 2>/dev/null | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2- || true
}

health() {
  curl -fsS --max-time 3 "http://127.0.0.1:$PORT/api/health" 2>/dev/null || true
}

local_start() {
  local do_build=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --build) do_build=1; shift ;;
      --release) LOCAL_MODE="release"; shift ;;
      *) fail "unknown start argument: $1" ;;
    esac
  done
  [[ -n "$LOCAL_BIN" ]] || LOCAL_BIN="$ROOT/target/$LOCAL_MODE/mechmind-backend"
  read_bind
  local pid
  if pid="$(running_pid)"; then
    log "already running: pid=$pid  http://$HOST:$PORT"
    return 0
  fi
  local occupant
  occupant="$(port_pid)"
  [[ -z "$occupant" ]] || fail "port $PORT is already used by pid=$occupant"
  if [[ "$do_build" == "1" ]]; then
    [[ "$LOCAL_MODE" == "release" ]] && build_all 1 0 || build_all 0 0
  elif [[ ! -x "$LOCAL_BIN" ]]; then
    fail "binary missing: $LOCAL_BIN (run: $0 build)"
  fi
  mkdir -p "$RUN_DIR"
  : > "$LOG_FILE"
  log "starting $LOCAL_BIN ..."
  setsid nohup "$LOCAL_BIN" serve >> "$LOG_FILE" 2>&1 < /dev/null &
  echo $! > "$PID_FILE"
  local i
  for i in $(seq 1 30); do
    if health | grep -q '"status":"ok"'; then
      log "started: pid=$(cat "$PID_FILE")  http://$HOST:$PORT"
      return 0
    fi
    if ! kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then break; fi
    sleep 1
  done
  log "failed to start; last log lines:" >&2
  tail -30 "$LOG_FILE" >&2 || true
  exit 1
}

local_stop() {
  read_bind
  local pid
  if pid="$(running_pid)"; then
    log "stopping pid=$pid ..."
    kill "$pid" 2>/dev/null || true
    local i
    for i in $(seq 1 20); do
      kill -0 "$pid" 2>/dev/null || { rm -f "$PID_FILE"; log "stopped"; return 0; }
      sleep 0.5
    done
    log "process did not exit in 10s; sending SIGKILL" >&2
    kill -9 "$pid" 2>/dev/null || true
    rm -f "$PID_FILE"
    log "stopped"
    return 0
  fi
  rm -f "$PID_FILE"
  local occupant
  occupant="$(port_pid)"
  [[ -z "$occupant" ]] || fail "not managed by this script; port $PORT is used by pid=$occupant"
  log "not running"
}

local_status() {
  read_bind
  local pid
  if pid="$(running_pid)"; then
    local rss elapsed
    rss="$(ps -p "$pid" -o rss= | tr -d ' ')"
    elapsed="$(ps -p "$pid" -o etime= | tr -d ' ')"
    log "running: pid=$pid  rss=$((rss / 1024)) MiB  uptime=$elapsed"
    log "url: http://$HOST:$PORT"
    printf 'health: '
    health || log "unavailable"
  else
    log "stopped"
    [[ -f "$PID_FILE" ]] && log "stale pid file: $PID_FILE"
  fi
}

local_logs() {
  mkdir -p "$RUN_DIR"
  touch "$LOG_FILE"
  tail -n 100 -f "$LOG_FILE"
}

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

cmd="${1:-status}"
shift || true
case "$cmd" in
  build)
    release=0
    skip=0
    while [[ $# -gt 0 ]]; do
      case "$1" in
        --release) release=1; shift ;;
        --skip-frontend) skip=1; shift ;;
        *) fail "unknown build argument: $1" ;;
      esac
    done
    build_all "$release" "$skip"
    ;;
  release) build_release "$@" ;;
  install) install_package "$@" ;;
  start) local_start "$@" ;;
  stop) local_stop ;;
  restart)
    local_stop
    local_start "$@"
    ;;
  status) local_status ;;
  logs) local_logs ;;
  env) env_template "${1:-}" ;;
  unit) unit_template ;;
  *)
    cat >&2 <<EOF
usage: $0 <command> [options]

  build [--release] [--skip-frontend]
  release [--version V] [--onnxruntime-dir DIR] [--skip-frontend]
  install [PACKAGE_DIR] [INSTALL_DIR]
  start [--build] [--release]
  stop
  restart [--build] [--release]
  status
  logs
  env
  unit
EOF
    exit 2
    ;;
esac
