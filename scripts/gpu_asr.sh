#!/usr/bin/env bash
# Instala CTranslate2 con CUDA (Jetson) para ASR en GPU y re-fija numpy 1.x.
set -uo pipefail
cd /home/d4rkst0rm/mira; source venv/bin/activate
IDX="https://pypi.jetson-ai-lab.io/jp6/cu126"
echo "== instalando ctranslate2 CUDA =="
pip install --no-cache-dir --force-reinstall "ctranslate2==4.8.0" --index-url "$IDX" 2>&1 | tail -4
echo "== re-pin numpy 1.26.4 =="
pip install --no-cache-dir "numpy==1.26.4" 2>&1 | tail -2
echo "== verificando GPU ASR =="
python - <<'PY'
import warnings; warnings.filterwarnings("ignore")
try:
    from faster_whisper import WhisperModel
    m = WhisperModel("base", device="cuda", compute_type="int8_float16")
    print("GPU ASR OK: faster-whisper en CUDA")
except Exception as e:
    print("GPU ASR NO:", str(e)[:120])
PY
echo "== FIN gpu_asr =="
