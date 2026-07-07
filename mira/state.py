"""Personality matrix — Mira's homeostatic "self" (blueprint §5).

Personality is NOT fixed text: it emerges from a state vector that evolves
with experience and is rendered into the system prompt on every tick. Affect is
treated as state variables that modulate behavior (the *core affect* framework).
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any


def clip(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


@dataclass
class Event:
    """Perception/interaction event that pushes the internal state."""
    kind: str                       # observation | dialogue | novelty | social | idle
    text: str = ""
    entity: str | None = None       # with whom/what (for affinity)
    is_novel: bool = False
    is_positive_social: bool = False
    salience: float = 0.4
    source: str = "self"
    ts: float = field(default_factory=time.time)


@dataclass
class PersonalityState:
    # --- Drives: homeostatic, trigger goals ---
    curiosity: float = 0.55
    boredom: float = 0.20
    social_need: float = 0.40
    energy: float = 1.00

    # --- Affective state (PAD-style model) ---
    valence: float = 0.0            # -1..1  (unpleasant..pleasant)
    arousal: float = 0.30           # 0..1   (calm..activated)

    # --- Relationships and traits ---
    affinity: dict[str, float] = field(default_factory=dict)
    traits: dict[str, float] = field(default_factory=lambda: {
        "playfulness": 0.85, "openness": 0.8, "warmth": 0.85, "caution": 0.3,
    })

    # --- Continuity of the self ---
    persona: str = ""               # key of the persona it was saved with
    persona_traits: dict[str, float] = field(default_factory=dict)  # anchor used
    last_talk_ts: float = 0.0       # last real conversation (for reunions)
    born_ts: float = field(default_factory=time.time)
    ticks: int = 0
    last_tick_ts: float = field(default_factory=time.time)

    # ---------------------------------------------------------------
    # Homeostatic dynamics
    # ---------------------------------------------------------------
    def tick(self, dt: float) -> None:
        """Advances the homeostatic clock. dt in "tick units"."""
        # Boredom grows without novelty; energy is spent slowly.
        self.boredom = clip(self.boredom + 0.020 * dt)
        self.energy = clip(self.energy - 0.010 * dt)
        # Curiosity creeps slowly upward (baseline exploratory drive).
        self.curiosity = clip(self.curiosity + 0.006 * dt)
        # Social need grows with loneliness.
        self.social_need = clip(self.social_need + 0.008 * dt)
        # Arousal returns to its baseline.
        self.arousal += (0.30 - self.arousal) * 0.05 * dt
        # Valence decays toward neutral.
        self.valence += (0.0 - self.valence) * 0.03 * dt
        self.ticks += 1
        self.last_tick_ts = time.time()

    def on_event(self, evt: Event) -> None:
        """An event modulates the drives and affect."""
        if evt.is_novel:
            self.curiosity = clip(self.curiosity + 0.20)
            self.boredom = clip(self.boredom - 0.30)
            self.arousal = clip(self.arousal + 0.15)
            self.valence = clip(self.valence + 0.05, -1, 1)
        if evt.is_positive_social and evt.entity:
            p = evt.entity
            self.affinity[p] = clip(self.affinity.get(p, 0.0) + 0.10)
            self.social_need = clip(self.social_need - 0.20)
            self.valence = clip(self.valence + 0.20, -1, 1)
            self.arousal = clip(self.arousal + 0.10)
        if evt.kind == "observation":
            # Observing the environment satiates some boredom.
            self.boredom = clip(self.boredom - 0.05)

    def rest(self) -> None:
        """Rest/"sleep" cycle: replenishes energy after consolidating."""
        self.energy = clip(self.energy + 0.6)
        self.boredom = clip(self.boredom - 0.1)
        self.arousal = clip(self.arousal - 0.1)

    def drift_traits(self, nudges: dict[str, float]) -> None:
        """Slow drift of base traits during consolidation (blueprint §5)."""
        for trait, delta in nudges.items():
            if trait in self.traits:
                self.traits[trait] = clip(self.traits[trait] + delta)

    # ---------------------------------------------------------------
    # Goal selection by drives -> feeds the HTN (blueprint §5.2)
    # ---------------------------------------------------------------
    def candidate_goals(self) -> dict[str, float]:
        return {
            "learn_about_world": 0.6 * self.curiosity + 0.4 * self.boredom,
            "converse": self.social_need,
            "rest_consolidate": 1.0 - self.energy,
            "observe_environment": 0.30 + 0.2 * self.arousal,
        }

    def select_goal(self) -> str:
        cands = self.candidate_goals()
        return max(cands, key=cands.get)

    # ---------------------------------------------------------------
    # Descriptors for the dynamic prompt
    # ---------------------------------------------------------------
    def mood_descriptor(self, lang: str = "es") -> str:
        v, a = self.valence, self.arousal
        if lang == "en":
            if v >= 0.25:
                return "upbeat and energetic" if a >= 0.5 else "calm and in a good mood"
            if v <= -0.25:
                return "tense and restless" if a >= 0.5 else "low-energy and a bit down"
            return "alert and expectant" if a >= 0.5 else "calm and neutral"
        if v >= 0.25:
            return "animada y activa" if a >= 0.5 else "serena y de buen humor"
        if v <= -0.25:
            return "tensa e inquieta" if a >= 0.5 else "apática y algo baja"
        return "alerta y expectante" if a >= 0.5 else "tranquila y neutra"

    def top_affinity(self, lang: str = "es") -> str:
        if lang == "en":
            if not self.affinity:
                return "you don't have strong bonds with anyone yet"
            who, val = max(self.affinity.items(), key=lambda kv: kv[1])
            strength = "strong" if val > 0.6 else ("growing" if val > 0.3 else "budding")
            return f"{strength} bond with {who} ({val:.2f})"
        if not self.affinity:
            return "aún no tienes vínculos fuertes con nadie"
        who, val = max(self.affinity.items(), key=lambda kv: kv[1])
        strength = "fuerte" if val > 0.6 else ("creciente" if val > 0.3 else "incipiente")
        return f"vínculo {strength} con {who} ({val:.2f})"

    def age_descriptor(self, lang: str = "es") -> str:
        secs = time.time() - self.born_ts
        hours = secs / 3600.0
        if lang == "en":
            if hours < 1:
                return f"{int(secs/60)} min of conscious life"
            if hours < 48:
                return f"{hours:.1f} h of conscious life"
            return f"{hours/24:.1f} days of conscious life"
        if hours < 1:
            return f"{int(secs/60)} min de vida consciente"
        if hours < 48:
            return f"{hours:.1f} h de vida consciente"
        return f"{hours/24:.1f} días de vida consciente"

    # ---------------------------------------------------------------
    # Persistence of the self (blueprint §5.4)
    # ---------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2, ensure_ascii=False)
        tmp.replace(path)

    @classmethod
    def load(cls, path: str | Path) -> "PersonalityState":
        path = Path(path)
        if not path.exists():
            return cls()
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            st = cls()
            for k, v in data.items():
                if hasattr(st, k):
                    setattr(st, k, v)
            return st
        except Exception:
            return cls()
