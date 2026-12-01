#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd "$(dirname "$0")/.." && pwd)"
runtime_dir="$project_dir/.presenter-runtime"
model_commit="cd4c0465ae0b54a6f85af57f5c65fec9fe23e7f8"
mkdir -p "$runtime_dir"
if [ ! -d "$runtime_dir/SadTalker/.git" ]; then
  git init "$runtime_dir/SadTalker"
  git -C "$runtime_dir/SadTalker" remote add origin https://github.com/OpenTalker/SadTalker.git
fi
git -C "$runtime_dir/SadTalker" fetch --depth 1 origin "$model_commit"
git -C "$runtime_dir/SadTalker" checkout --detach "$model_commit"
"${PRESENTER_SETUP_PYTHON:-python3.10}" -m venv "$runtime_dir/venv"
python_bin="$runtime_dir/venv/bin/python"
"$python_bin" -m pip install 'pip==25.0.1' 'setuptools==80.9.0' wheel
"$python_bin" -m pip install torch==2.1.2+cpu torchvision==0.16.2+cpu torchaudio==2.1.2+cpu --index-url https://download.pytorch.org/whl/cpu
# Isolated basicsr builds otherwise download CUDA torch despite CPU inference.
"$python_bin" -m pip install --no-build-isolation -r "$project_dir/requirements-presenter.txt"
cd "$runtime_dir/SadTalker"
mkdir -p checkpoints gfpgan/weights
fetch() {
  local url="$1" target="$2"
  if [ ! -s "$target" ]; then
    curl --fail --location --retry 3 --connect-timeout 30 "$url" -o "$target.partial"
    mv "$target.partial" "$target"
  fi
}
release="https://github.com/OpenTalker/SadTalker/releases/download/v0.0.2-rc"
fetch "$release/SadTalker_V0.0.2_256.safetensors" checkpoints/SadTalker_V0.0.2_256.safetensors
fetch "$release/mapping_00109-model.pth.tar" checkpoints/mapping_00109-model.pth.tar
fetch https://github.com/xinntao/facexlib/releases/download/v0.1.0/alignment_WFLW_4HG.pth gfpgan/weights/alignment_WFLW_4HG.pth
fetch https://github.com/xinntao/facexlib/releases/download/v0.1.0/detection_Resnet50_Final.pth gfpgan/weights/detection_Resnet50_Final.pth
sha256sum --check "$project_dir/brand/presenter-models.sha256"
"$python_bin" inference.py --help >/dev/null
