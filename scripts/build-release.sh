#!/usr/bin/env bash
# Build a self-contained native release package for MechMind Nexus (Linux x86_64).
#
# Usage:
#   scripts/build-release.sh [--onnxruntime-dir DIR] [--version VERSION]
#
# Produces:
#   dist/mechmind-nexus-<version>-x86_64.tar.gz   native release package (staging tree is removed after packing)
#   dist/mechmind-nexus-<version>-x86_64.tar.gz
#   dist/mechmind-nexus-<version>-x86_64.tar.gz.sha256
#
# The package intentionally does NOT include the database, uploads or model weights.
# They are supplied at install time via environment variables (see scripts/mechmind.env.example).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ONNX_DIR="${ONNX_RUNTIME_DIR:-}"
VERSION="${VERSION:-}"
TARGET="${CARGO_BUILD_TARGET:-x86_64-unknown-linux-gnu}"
ORT_VERSION="1.31.0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --onnxruntime-dir) ONNX_DIR="$2"; shift 2 ;;
    --version) VERSION="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "$VERSION" ]]; then
  VERSION="$(date -u +%Y%m%d%H%M%S)"
fi

echo "[1/6] Checking toolchain and frontend..."
command -v cargo >/dev/null || { echo "cargo not found"; exit 1; }
if [[ "${SKIP_FRONTEND:-0}" != "1" ]]; then
  command -v npm >/dev/null || { echo "npm not found"; exit 1; }
  echo "[2/6] Building frontend (web/dist)..."
  (cd "$ROOT/web" && { [[ -d node_modules ]] || npm ci; } && npm run build)
else
  echo "[2/6] SKIP_FRONTEND=1: reusing existing web/dist"
  [[ -f "$ROOT/web/dist/index.html" ]] || { echo "web/dist/index.html missing"; exit 1; }
fi

case "$TARGET" in
  x86_64-*) [[ "$(uname -m)" == "x86_64" ]] || { echo "target $TARGET does not match host $(uname -m)"; exit 1; } ;;
  aarch64-*) [[ "$(uname -m)" == "aarch64" || "$(uname -m)" == "arm64" ]] || { echo "target $TARGET does not match host $(uname -m)"; exit 1; } ;;
esac

echo "[3/6] Building Rust release binary..."
(cd "$ROOT" && cargo build --release --locked --target "$TARGET")
BIN="$ROOT/target/$TARGET/release/mechmind-backend"
[[ -x "$BIN" ]] || { echo "binary missing: $BIN"; exit 1; }

echo "[4/6] Locating ONNX Runtime $ORT_VERSION shared library..."
if [[ -z "$ONNX_DIR" ]]; then
  for candidate in \
    "${ORT_HOME:-}" \
    "/tmp/onnxruntime-linux-x64-${ORT_VERSION}/lib" \
    "/usr/local/lib/onnxruntime" \
    "$ROOT/build/onnxruntime/lib"; do
    if [[ -n "$candidate" && -f "$candidate/libonnxruntime.so.1.31.0" ]]; then
      ONNX_DIR="$candidate"; break
    fi
    if [[ -n "$candidate" && -f "$candidate/libonnxruntime.so.1" ]]; then
      ONNX_DIR="$candidate"; break
    fi
  done
fi
if [[ -z "$ONNX_DIR" ]]; then
  echo "ONNX Runtime library not found. Pass --onnxruntime-dir DIR or set ONNX_RUNTIME_DIR." >&2
  echo "Download: https://github.com/microsoft/onnxruntime/releases/download/v${ORT_VERSION}/onnxruntime-linux-x64-${ORT_VERSION}.tgz" >&2
  exit 1
fi
ORT_SO="$(readlink -f "$ONNX_DIR/libonnxruntime.so.1.31.0" 2>/dev/null || readlink -f "$ONNX_DIR/libonnxruntime.so.1" 2>/dev/null || true)"
[[ -f "$ORT_SO" ]] || { echo "libonnxruntime shared object missing in $ONNX_DIR"; exit 1; }
ORT_PROVIDERS="$(dirname "$ORT_SO")/libonnxruntime_providers_shared.so"

STAGE="$ROOT/dist/mechmind-nexus"
rm -rf "$STAGE"
mkdir -p "$STAGE"/{bin,lib,web/dist,assets3d,scripts,models}

echo "[5/6] Staging package..."
cp "$BIN" "$STAGE/bin/mechmind-backend"
chmod 0755 "$STAGE/bin/mechmind-backend"
# Ship the versioned library under its SONAME expected by the binary and a plain symlink.
cp -L "$ORT_SO" "$STAGE/lib/libonnxruntime.so.1"
ln -sf libonnxruntime.so.1 "$STAGE/lib/libonnxruntime.so"
[[ -f "$ORT_PROVIDERS" ]] && cp -L "$ORT_PROVIDERS" "$STAGE/lib/libonnxruntime_providers_shared.so"
cp -r "$ROOT/web/dist/." "$STAGE/web/dist/"
# Config assets needed at runtime: 3D manifests, seed and built-in experiment JSON (no GLB weights / no DB).
mkdir -p "$STAGE/assets3d/manifests" "$STAGE/assets3d/experiments" "$STAGE/assets3d/models"
cp "$ROOT/assets3d/seed.json" "$STAGE/assets3d/" 2>/dev/null || true
cp "$ROOT/assets3d/manifests/"*.json "$STAGE/assets3d/manifests/" 2>/dev/null || true
cp "$ROOT/assets3d/experiments/"*.json "$STAGE/assets3d/experiments/" 2>/dev/null || true
# GLB models are data assets kept with the installation, not baked into the code package; copy if present.
if [[ -d "$ROOT/assets3d/models" ]]; then
  (cd "$ROOT/assets3d/models" && tar cf - --exclude='*.tmp' .) | (cd "$STAGE/assets3d/models" && tar xf -)
fi
cp "$ROOT/scripts/mechmind-backend.service" "$STAGE/scripts/"
cp "$ROOT/scripts/mechmind.env.example" "$STAGE/scripts/"
cp "$ROOT/scripts/install.sh" "$STAGE/scripts/"
cp "$ROOT/README.md" "$STAGE/README.md" 2>/dev/null || true
chmod 0755 "$STAGE/scripts/install.sh"

# Manifest of package contents for verification/upgrade.
cat > "$STAGE/PACKAGE.txt" <<EOF
name=mechmind-nexus
version=${VERSION}
target=${TARGET}
onnxruntime=${ORT_VERSION}
built_at=$(date -u +%FT%TZ)
EOF

echo "[6/6] Creating tarball..."
OUT="$ROOT/dist/mechmind-nexus-${VERSION}-${TARGET}.tar.gz"
tar -C "$ROOT/dist" -czf "$OUT" mechmind-nexus
rm -rf "$STAGE"
(cd "$ROOT/dist" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")

echo "Package: $OUT"
echo "Size:    $(du -h "$OUT" | cut -f1)"
echo "Sha256:  $(cut -d' ' -f1 "$OUT.sha256")"
