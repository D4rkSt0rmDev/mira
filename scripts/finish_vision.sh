#!/usr/bin/env bash
# Finishes Phase C (vision) without breaking the system's OpenCV+CUDA:
#  - torchvision compatible with torch 2.8.0
#  - ultralytics with --no-deps (avoids PyPI's opencv-python, which lacks
#    GStreamer/CUDA and would clobber the system's cv2)
#  - re-pin numpy 1.x (critical for cv2/TensorRT)
#  - build the YOLO11n TensorRT FP16 engine
set -uo pipefail
cd /home/d4rkst0rm/mira
source venv/bin/activate
IDX="https://pypi.jetson-ai-lab.io/jp6/cu126"

echo "== waiting for the torch 2.8 install to finish =="
until ! pgrep -f 'torch==2.8' >/dev/null 2>&1; do sleep 5; done

echo "== torchvision 0.23.0 (compatible with torch 2.8.0) =="
pip install --no-cache-dir "torchvision==0.23.0" --index-url "$IDX" 2>&1 | tail -3

echo "== ultralytics (--no-deps, preserving the system's cv2) =="
pip install --no-cache-dir --no-deps ultralytics ultralytics-thop 2>&1 | tail -2
echo "== minimal ultralytics deps (no opencv-python) =="
pip install --no-cache-dir pandas matplotlib pyyaml tqdm psutil py-cpuinfo requests onnx onnxslim 2>&1 | tail -3

echo "== RE-PIN numpy 1.26.4 (required for cv2/TensorRT) =="
pip install --no-cache-dir "numpy==1.26.4" 2>&1 | tail -2

echo "== torch/cv2/ultralytics check =="
python - <<'PY'
import warnings; warnings.filterwarnings("ignore")
import torch, cv2
print("torch", torch.__version__, "| cuda", torch.cuda.is_available(),
      "|", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "nocuda")
print("cv2", cv2.__version__)
import ultralytics; print("ultralytics", ultralytics.__version__)
PY

echo "== building the YOLO11n TensorRT FP16 engine =="
python scripts/export_yolo.py 2>&1 | tail -8
ls -la models/ 2>/dev/null
echo "== PHASE C COMPLETE =="
