"""Mira — agente autónomo corporizado local para NVIDIA Jetson Orin Nano Super.

Arquitectura neuro-simbólica híbrida (blueprint):
  - Capa simbólica  : planificador HTN (operadores + métodos + descomposición).
  - Capa neuronal   : LLM (llama3.2:3b vía Ollama) + percepción (YOLO/TensorRT, ASR).
  - Capa de estado  : matriz de personalidad homeostática + memoria episódica/semántica.

El nombre "Mira" alude a la estrella variable Mira, cuyo brillo cambia con el
tiempo: aquí la personalidad deriva y evoluciona con la experiencia.
"""

__version__ = "0.1.0"
__agent_name__ = "Mira"
