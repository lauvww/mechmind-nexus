#!/usr/bin/env bash
# Install or upgrade MechMind Nexus into /opt/mechmind-nexus without touching data or models.
#
# Usage (as root):
#   scripts/install.sh [PACKAGE_DIR] [INSTALL_DIR]
# Defaults: PACKAGE_DIR = directory containing this script's parent; INSTALL_DIR = /opt/mechmind-nexus.
#
# What it does:
#   1. Copies binary, lib, web, assets3d and scripts files to INSTALL_DIR (code only).
#   2. Never deletes or overwrites $INSTALL_DIR/data or $INSTALL_DIR/models.
#   3. Installs /etc/systemd/system/mechmind-backend.service, creates system user `mechmind`.
#   4. Does NOT start or restart the service unless START_SERVICE=1 is set.
set -euo pipefail

SRC="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
DEST="${2:-/opt/mechmind-nexus}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
ENV_DIR="${ENV_DIR:-/etc/mechmind}"
SKIP_SYSTEMCTL="${SKIP_SYSTEMCTL:-0}"
[[ "$(id -u)" -eq 0 ]] || { echo "install.sh must run as root"; exit 1; }

echo "[1/5] Creating service user and directories..."
id -u mechmind >/dev/null 2>&1 || useradd --system --home-dir "$DEST" --shell /usr/sbin/nologin mechmind
mkdir -p "$DEST" "$DEST/data/uploads" "$DEST/models" "$ENV_DIR" "$SYSTEMD_DIR"
chown -R mechmind:mechmind "$DEST/data" "$DEST/models"

echo "[2/5] Copying code (never touching data/ or models/)..."
rm -rf "$DEST.new"
mkdir -p "$DEST.new"
cp -r "$SRC/bin" "$SRC/lib" "$SRC/web" "$SRC/assets3d" "$DEST.new/"
mkdir -p "$DEST.new/scripts"
cp "$SRC/scripts/"* "$DEST.new/scripts/" 2>/dev/null || true
cp "$SRC/README.md" "$DEST.new/" 2>/dev/null || true
[[ -f "$SRC/PACKAGE.txt" ]] && cp "$SRC/PACKAGE.txt" "$DEST.new/"
# Swap the code tree in place while preserving data/ and models/.
find "$DEST" -mindepth 1 -maxdepth 1 ! -name data ! -name models -exec rm -rf {} +
cp -a "$DEST.new/." "$DEST/"
rm -rf "$DEST.new"
chmod 0755 "$DEST/bin/mechmind-backend"
chown -R mechmind:mechmind "$DEST"
chown -R mechmind:mechmind "$DEST/data" "$DEST/models"

echo "[3/5] Installing systemd unit..."
install -m 0644 "$DEST/scripts/mechmind-backend.service" "$SYSTEMD_DIR/mechmind-backend.service"
[[ "$SKIP_SYSTEMCTL" == "1" ]] || systemctl daemon-reload

echo "[4/5] Preparing environment file (if absent)..."
if [[ ! -f "$ENV_DIR/mechmind.env" ]]; then
  install -m 0600 "$DEST/scripts/mechmind.env.example" "$ENV_DIR/mechmind.env"
  echo "Created $ENV_DIR/mechmind.env — fill in MECHMIND_JWT_SECRET before starting."
else
  chmod 600 "$ENV_DIR/mechmind.env"
  echo "Keeping existing $ENV_DIR/mechmind.env."
fi

echo "[5/5] Enabling service (not starting automatically)..."
if [[ "$SKIP_SYSTEMCTL" == "1" ]]; then
  echo "SKIP_SYSTEMCTL=1: unit written to $SYSTEMD_DIR, service manager untouched."
else
  systemctl enable mechmind-backend.service >/dev/null
  if [[ "${START_SERVICE:-0}" == "1" ]]; then
    systemctl restart mechmind-backend.service
    echo "Service restarted."
  else
    echo "Service enabled. Start with: systemctl start mechmind-backend"
  fi
fi
