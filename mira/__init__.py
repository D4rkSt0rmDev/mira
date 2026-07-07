"""Mira — local embodied autonomous agent for NVIDIA Jetson Orin Nano Super.

Hybrid neuro-symbolic architecture (blueprint):
  - Symbolic layer : HTN planner (operators + methods + decomposition).
  - Neural layer   : LLM (llama3.2:3b via Ollama) + perception (YOLO/TensorRT, ASR).
  - State layer    : homeostatic personality matrix + episodic/semantic memory.

The name "Mira" refers to the variable star Mira, whose brightness changes over
time: here the personality drifts and evolves with experience.
"""

__version__ = "0.1.0"
__agent_name__ = "Mira"
