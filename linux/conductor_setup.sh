#!/usr/bin/env bash
# Local conductor 9B + Ollama on Linux, sharing everything with Windows (dual boot):
#   - new-model (training data, LoRA adapters, coach notes, guides, eval results) stays on the Windows partition
#     (/mnt/windows/Users/incho/Documents/claude code/new-model) and is used in place
#   - base model = LM Studio's Qwen3.5-9B-Q6_K.gguf on the Windows partition
#   - Ollama models = C:\Users\incho\.ollama\models (OLLAMA_MODELS), so pulls on either system are shared
# Builds llama.cpp b11370 (the build Windows uses) with CUDA for the RTX 3060 (sm_86), makes a Linux venv for
# new-model's scripts and one for LoRA training, and installs the user services conductor-9b.service (:8082) and ollama.service (:11434).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC=~/Applications/llama.cpp-build/src
command -v cmake >/dev/null || uv tool install cmake
command -v ninja >/dev/null || uv tool install ninja
[ -d "$SRC" ] || git clone --depth 1 --branch b11370 https://github.com/ggml-org/llama.cpp "$SRC"
export PATH=/opt/cuda/bin:$PATH
# the prebuilt web UI download doesn't match this tag (and the server doesn't need it)
cmake -S "$SRC" -B "$SRC/build" -G Ninja -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=86 -DLLAMA_CURL=OFF \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_CUDA_FLAGS=-allow-unsupported-compiler -DLLAMA_USE_PREBUILT_UI=OFF
cmake --build "$SRC/build" --target llama-server -j "$(nproc)"

V=~/.local/share/new-model-venv
[ -x "$V/bin/python" ] || uv venv -p 3.11 "$V"
uv pip install -p "$V/bin/python" "mcp<2" httpx

# LoRA training (Unsloth), the same versions as Windows' Unsloth Studio (2026-11-22). Python 3.12: the system
# 3.14 is too new for it. xformers 0.0.36 pulls in mslk built for another torch, so 0.0.35 like Windows.
# Base weights are read from the Windows Hugging Face cache (HF_HUB_CACHE in new-model/conductor_train/train_linux.sh).
U=~/.local/share/unsloth-venv
[ -x "$U/bin/python" ] || uv venv -p 3.12 "$U"
uv pip install -p "$U/bin/python" "torch==2.11.0" "unsloth==2026.10.3" "unsloth_zoo==2026.10.3" "transformers==5.5.0" \
  "peft==0.18.1" "trl==0.23.1" "datasets==4.3.0" "bitsandbytes==0.50.2" "xformers==0.0.35" "torchao==0.17.0" numpy \
  --extra-index-url https://download.pytorch.org/whl/cu130 --index-strategy unsafe-best-match
uv pip uninstall -p "$U/bin/python" mslk 2>/dev/null || true

mkdir -p ~/.config/systemd/user
cp "$HERE/systemd/conductor-9b.service" "$HERE/systemd/ollama.service" ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now ollama.service conductor-9b.service
echo "conductor: curl -s http://127.0.0.1:8082/health   ollama: ollama list"
