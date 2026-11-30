#!/bin/bash
# Download MLX Kokoro-82M model + curated voices into assets/kokoro for bundling in Donna.app
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python3}"
if [ -x "venv/bin/python" ]; then
  PYTHON="venv/bin/python"
fi

DEST="assets/kokoro"
mkdir -p "$DEST/voices"

"$PYTHON" - <<'PY'
import json
import os
import shutil
import urllib.request

BASE_URL = "https://huggingface.co/mlx-community/Kokoro-82M-bf16/resolve/main"
DEST = "assets/kokoro"
VOICES = ["af_heart", "af_bella", "am_adam", "am_michael", "bf_emma"]
FP16_MODEL = os.path.join(DEST, "kokoro-v1_0-mlx-fp16.safetensors")
RAW_MODEL = os.path.join(DEST, "kokoro-v1_0.safetensors")

# Remove legacy PyTorch weights if present so they aren't bundled by mistake.
for legacy in [os.path.join(DEST, "kokoro-v1_0.pth")] + [
    os.path.join(DEST, "voices", f"{v}.pt") for v in VOICES
]:
    if os.path.lexists(legacy):
        os.remove(legacy)


def download(rel_path, target):
    if os.path.isfile(target) and os.path.getsize(target) > 0:
        print(f"Cached {target}")
        return
    url = f"{BASE_URL}/{rel_path}"
    tmp = target + ".part"
    print(f"Downloading {rel_path}...")
    req = urllib.request.Request(url, headers={"User-Agent": "Donna-Voice-Reader/0.3"})
    with urllib.request.urlopen(req, timeout=180) as resp, open(tmp, "wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    os.replace(tmp, target)
    print(f"Ready {target}")


config_path = os.path.join(DEST, "config.json")
download("config.json", config_path)

for voice in VOICES:
    download(
        f"voices/{voice}.safetensors",
        os.path.join(DEST, "voices", f"{voice}.safetensors"),
    )

if os.path.isfile(FP16_MODEL) and os.path.getsize(FP16_MODEL) > 0:
    print(f"Cached {FP16_MODEL}")
else:
    download("kokoro-v1_0.safetensors", RAW_MODEL)
    print("Pre-sanitizing and compacting weights to mixed float16...")
    import mlx.core as mx
    from kokoro_mlx import Model, ModelConfig

    with open(config_path, encoding="utf-8") as f:
        cfg = ModelConfig.from_dict(json.load(f))
    model = Model(cfg)
    weights = model.sanitize(mx.load(RAW_MODEL))
    # Store 2D/3D weight matrices in float16 (halves file size to ~156 MB)
    # while keeping 1D biases/norms in float32 for full precision.
    compact = {
        k: (v.astype(mx.float16) if v.dtype == mx.float32 and v.ndim >= 2 else v)
        for k, v in weights.items()
    }
    tmp_fp16 = os.path.join(DEST, ".tmp-kokoro-v1_0-mlx-fp16.safetensors")
    mx.save_safetensors(tmp_fp16, compact)
    os.replace(tmp_fp16, FP16_MODEL)
    print(f"Ready {FP16_MODEL}")

if os.path.lexists(RAW_MODEL):
    os.remove(RAW_MODEL)
PY

echo ""
du -sh "$DEST" "$DEST/kokoro-v1_0-mlx-fp16.safetensors"
echo "Kokoro MLX assets ready in $DEST"
