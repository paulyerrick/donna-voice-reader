#!/bin/bash
# Build Donna.app for Apple Silicon macOS (macOS 14+, MLX GPU-accelerated local TTS)
set -euo pipefail
cd "$(dirname "$0")"

if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" != "1" ]; then
  echo "Donna's MLX local TTS requires an Apple Silicon Mac (M1 or newer)."
  exit 1
fi
TARGET_ARCH=arm64

# Usable when it's Python 3.10–3.12 running natively on arm64.
python_matches() {
  "$1" -c 'import platform, sys
ok = (3, 10) <= sys.version_info[:2] < (3, 13) and platform.machine() == sys.argv[1]
raise SystemExit(0 if ok else 1)' "$TARGET_ARCH" >/dev/null 2>&1
}

pick_python() {
  local candidates=(
    /opt/homebrew/opt/python@3.12/bin/python3.12
    /opt/homebrew/opt/python@3.11/bin/python3.11
  )
  # Python installed by uv (`uv python install 3.12`).
  if command -v uv >/dev/null 2>&1; then
    local found v
    for v in 3.12 3.11; do
      found=$(uv python find "cpython-$v-macos-aarch64-none" 2>/dev/null || true)
      [ -n "$found" ] && candidates+=("$found")
    done
  fi
  candidates+=(python3.12 python3.11 python3)

  local candidate
  for candidate in "${candidates[@]}"; do
    if { [ -x "$candidate" ] || command -v "$candidate" >/dev/null 2>&1; } && python_matches "$candidate"; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

PYTHON="$(pick_python || true)"
if [ -z "$PYTHON" ]; then
  echo "Need Python 3.10–3.12 built for arm64 (Apple Silicon)."
  echo "Install a native Apple Silicon Python with either:"
  echo "  uv python install 3.12"
  echo "  /opt/homebrew/bin/brew install python@3.12   (Apple Silicon Homebrew)"
  exit 1
fi

PY_ARCH=$("$PYTHON" -c 'import platform; print(platform.machine())')
echo "Using Python: $PYTHON ($PY_ARCH, target $TARGET_ARCH)"

if [ -d "venv" ]; then
  venv_arch=$(file venv/bin/python 2>/dev/null | grep -oE 'arm64|x86_64' | head -1 || true)
  venv_py=$("venv/bin/python" - <<'PY' 2>/dev/null || echo 0
import sys
print(f"{sys.version_info.major}.{sys.version_info.minor}")
PY
)
  want_py=$("$PYTHON" - <<'PY'
import sys
print(f"{sys.version_info.major}.{sys.version_info.minor}")
PY
)
  if [ -n "$venv_arch" ] && { [ "$venv_arch" != "$PY_ARCH" ] || [ "$venv_py" != "$want_py" ]; }; then
    echo "Recreating venv ($venv_arch python$venv_py -> $PY_ARCH python$want_py)..."
    rm -rf venv
  fi
fi

if [ ! -d "venv" ]; then
  echo "Creating virtual environment..."
  "$PYTHON" -m venv venv
fi

source venv/bin/activate
pip install -q --upgrade pip

# Install macOS 14.0+ arm64 wheels for mlx/mlx-metal so the bundle runs on
# macOS 14 (Sonoma), 15 (Sequoia), and newer (and avoids larger OS-specific wheels).
SITE_PACKAGES=$(python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
pip install -q --only-binary=:all: --platform macosx_14_0_arm64 --target "$SITE_PACKAGES" --upgrade mlx mlx-metal
pip install -q -r requirements.txt

echo "Downloading bundled MLX Kokoro model assets..."
chmod +x scripts/download_kokoro_assets.sh
./scripts/download_kokoro_assets.sh

echo "Building Donna.app for $TARGET_ARCH (Apple Silicon MLX)..."
rm -rf build dist

./scripts/build_icns.sh

pyinstaller --noconfirm --clean Donna.spec

echo ""
du -sh dist/Donna.app
echo ""
echo "Done! Install with:"
echo "  open dist/Donna.app"
echo "Or copy to Applications:"
echo "  cp -R dist/Donna.app /Applications/"
