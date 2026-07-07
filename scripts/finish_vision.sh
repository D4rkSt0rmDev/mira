#!/usr/bin/env bash
# Completa la Fase C (visión) sin romper el OpenCV+CUDA del sistema:
#  - torchvision compatible con torch 2.8.0
#  - ultralytics con --no-deps (evita opencv-python de PyPI, que no trae
#    GStreamer/CUDA y pisaría el cv2 del sistema)
#  - re-pin de numpy 1.x (crítico para cv2/TensorRT)
#  - construcción del engine YOLO11n TensorRT FP16
set -uo pipefail
cd /home/d4rkst0rm/mira
source venv/bin/activate
IDX="https://pypi.jetson-ai-lab.io/jp6/cu126"

echo "== esperando a que termine la instalación de torch 2.8 =="
until ! pgrep -f 'torch==2.8' >/dev/null 2>&1; do sleep 5; done

echo "== torchvision 0.23.0 (compatible con torch 2.8.0) =="
pip install --no-cache-dir "torchvision==0.23.0" --index-url "$IDX" 2>&1 | tail -3

echo "== ultralytics (--no-deps, preservando cv2 del sistema) =="
pip install --no-cache-dir --no-deps ultralytics ultralytics-thop 2>&1 | tail -2
echo "== deps mínimas de ultralytics (sin opencv-python) =="
pip install --no-cache-dir pandas matplotlib pyyaml tqdm psutil py-cpuinfo requests onnx onnxslim 2>&1 | tail -3

echo "== RE-PIN numpy 1.26.4 (obligatorio para cv2/TensorRT) =="
pip install --no-cache-dir "numpy==1.26.4" 2>&1 | tail -2

echo "== verificación torch/cv2/ultralytics =="
python - <<'PY'
import warnings; warnings.filterwarnings("ignore")
import torch, cv2
print("torch", torch.__version__, "| cuda", torch.cuda.is_available(),
      "|", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "nocuda")
print("cv2", cv2.__version__)
import ultralytics; print("ultralytics", ultralytics.__version__)
PY

echo "== construyendo engine YOLO11n TensorRT FP16 =="
python scripts/export_yolo.py 2>&1 | tail -8
ls -la models/ 2>/dev/null
echo "== FASE C COMPLETADA =="
