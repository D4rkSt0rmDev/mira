#!/usr/bin/env bash
# =========================================================================
#  Mira — phased installer for Jetson Orin Nano Super (JetPack 6.2)
#  Phase A: cognitive core (venv + deps)   -> essential
#  Phase B: voice (Piper)                  -> TTS
#  Phase C: vision (torch + ultralytics + TensorRT engine)
# =========================================================================
set -uo pipefail
BASE_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$BASE_DIR"
GREEN='\033[0;32m'; YEL='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
PHASE="${1:-all}"

apt_deps() {
  echo -e "${YEL}[A1] System dependencies (apt)...${NC}"
  sudo apt-get update -y
  sudo apt-get install -y python3-venv python3-dev libportaudio2 portaudio19-dev \
       libopenblas-dev ffmpeg espeak-ng git wget curl
}

make_venv() {
  echo -e "${YEL}[A2] Virtual environment (--system-site-packages for CUDA/cv2/TensorRT)...${NC}"
  [ -d venv ] || python3 -m venv --system-site-packages venv
  source venv/bin/activate
  pip install --upgrade pip wheel
  pip install -r requirements.txt
}

phase_voice() {
  echo -e "${YEL}[B] Piper TTS...${NC}"
  mkdir -p piper voices
  if [ ! -x piper/piper ]; then
    wget -qO piper.tar.gz https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_aarch64.tar.gz
    tar -xf piper.tar.gz -C piper --strip-components=1 && rm -f piper.tar.gz
  fi
  # Default voice (Spanish) + fallback
  if [ ! -f voices/es_ES-davefx-medium.onnx ]; then
    wget -qO voices/es_ES-davefx-medium.onnx \
      https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/es/es_ES/davefx/medium/es_ES-davefx-medium.onnx
    wget -qO voices/es_ES-davefx-medium.onnx.json \
      https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/es/es_ES/davefx/medium/es_ES-davefx-medium.onnx.json
  fi
  echo -e "${GREEN}[B] Piper ready. Adjust voice.voice_model in config.json if you want a different voice.${NC}"
}

phase_vision() {
  echo -e "${YEL}[C] Vision: torch 2.8 (Jetson) + ultralytics + TensorRT engine...${NC}"
  source venv/bin/activate
  IDX="https://pypi.jetson-ai-lab.io/jp6/cu126"
  # torch 2.11 fails due to missing libcudss.so.0 on JP6.2 -> use 2.8.0 + tv 0.23.0
  pip install --no-cache-dir "torch==2.8.0" "torchvision==0.23.0" --index-url "$IDX" || \
    echo -e "${RED}torch Jetson not installed; check $IDX${NC}"
  # ultralytics with --no-deps: avoids PyPI's opencv-python (no GStreamer/CUDA),
  # preserving the system's cv2. Installs only the minimal deps.
  pip install --no-cache-dir --no-deps ultralytics ultralytics-thop
  pip install --no-cache-dir pandas matplotlib pyyaml tqdm psutil py-cpuinfo requests onnx onnxslim
  # numpy MUST go back to 1.x (system cv2/TensorRT); the deps above bump it up.
  pip install --no-cache-dir "numpy==1.26.4"
  python scripts/export_yolo.py || echo -e "${RED}YOLO->TensorRT export failed (will use torch/off).${NC}"
}

case "$PHASE" in
  a|A|core) apt_deps; make_venv ;;
  b|B|voice) phase_voice ;;
  c|C|vision) phase_vision ;;
  all|*) apt_deps; make_venv; phase_voice; phase_vision ;;
esac
echo -e "${GREEN}✨ setup.sh ($PHASE) completed.${NC}"
