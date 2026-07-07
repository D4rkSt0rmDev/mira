"""Matriz de personalidad — el "yo" homeostático de Mira (blueprint §5).

La personalidad NO es texto fijo: emerge de un vector de estado que evoluciona
con la experiencia y se renderiza al system-prompt en cada tick. El afecto se
trata como variables de estado que modulan la conducta (marco de *core affect*).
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
    """Evento de percepción/interacción que empuja el estado interno."""
    kind: str                       # observation | dialogue | novelty | social | idle
    text: str = ""
    entity: str | None = None       # con quién/qué (para afinidad)
    is_novel: bool = False
    is_positive_social: bool = False
    salience: float = 0.4
    source: str = "self"
    ts: float = field(default_factory=time.time)


@dataclass
class PersonalityState:
    # --- Pulsiones (drives): homeostáticas, disparan objetivos ---
    curiosity: float = 0.55
    boredom: float = 0.20
    social_need: float = 0.40
    energy: float = 1.00

    # --- Estado afectivo (modelo tipo PAD) ---
    valence: float = 0.0            # -1..1  (desagradable..agradable)
    arousal: float = 0.30           # 0..1   (calma..activación)

    # --- Relaciones y rasgos ---
    affinity: dict[str, float] = field(default_factory=dict)
    traits: dict[str, float] = field(default_factory=lambda: {
        "playfulness": 0.85, "openness": 0.8, "warmth": 0.85, "caution": 0.3,
    })

    # --- Continuidad del yo ---
    persona: str = ""               # clave de la persona con la que se guardó
    persona_traits: dict[str, float] = field(default_factory=dict)  # ancla usada
    last_talk_ts: float = 0.0       # última conversación real (para reencuentros)
    born_ts: float = field(default_factory=time.time)
    ticks: int = 0
    last_tick_ts: float = field(default_factory=time.time)

    # ---------------------------------------------------------------
    # Dinámica homeostática
    # ---------------------------------------------------------------
    def tick(self, dt: float) -> None:
        """Avanza el reloj homeostático. dt en "unidades de tick"."""
        # El aburrimiento crece sin novedad; la energía se gasta despacio.
        self.boredom = clip(self.boredom + 0.020 * dt)
        self.energy = clip(self.energy - 0.010 * dt)
        # La curiosidad reptа lentamente hacia arriba (impulso exploratorio basal).
        self.curiosity = clip(self.curiosity + 0.006 * dt)
        # La necesidad social crece con la soledad.
        self.social_need = clip(self.social_need + 0.008 * dt)
        # El arousal retorna a su línea base.
        self.arousal += (0.30 - self.arousal) * 0.05 * dt
        # La valencia decae hacia neutro.
        self.valence += (0.0 - self.valence) * 0.03 * dt
        self.ticks += 1
        self.last_tick_ts = time.time()

    def on_event(self, evt: Event) -> None:
        """Un evento modula las pulsiones y el afecto."""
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
            # Observar el entorno sacia algo de aburrimiento.
            self.boredom = clip(self.boredom - 0.05)

    def rest(self) -> None:
        """Ciclo de descanso/"sueño": repone energía tras consolidar."""
        self.energy = clip(self.energy + 0.6)
        self.boredom = clip(self.boredom - 0.1)
        self.arousal = clip(self.arousal - 0.1)

    def drift_traits(self, nudges: dict[str, float]) -> None:
        """Deriva lenta de rasgos base durante la consolidación (blueprint §5)."""
        for trait, delta in nudges.items():
            if trait in self.traits:
                self.traits[trait] = clip(self.traits[trait] + delta)

    # ---------------------------------------------------------------
    # Selección de objetivo por pulsiones -> alimenta al HTN (blueprint §5.2)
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
    # Descriptores para el prompt dinámico
    # ---------------------------------------------------------------
    def mood_descriptor(self) -> str:
        v, a = self.valence, self.arousal
        if v >= 0.25:
            return "animada y activa" if a >= 0.5 else "serena y de buen humor"
        if v <= -0.25:
            return "tensa e inquieta" if a >= 0.5 else "apática y algo baja"
        return "alerta y expectante" if a >= 0.5 else "tranquila y neutra"

    def top_affinity(self) -> str:
        if not self.affinity:
            return "aún no tienes vínculos fuertes con nadie"
        who, val = max(self.affinity.items(), key=lambda kv: kv[1])
        strength = "fuerte" if val > 0.6 else ("creciente" if val > 0.3 else "incipiente")
        return f"vínculo {strength} con {who} ({val:.2f})"

    def age_descriptor(self) -> str:
        secs = time.time() - self.born_ts
        hours = secs / 3600.0
        if hours < 1:
            return f"{int(secs/60)} min de vida consciente"
        if hours < 48:
            return f"{hours:.1f} h de vida consciente"
        return f"{hours/24:.1f} días de vida consciente"

    # ---------------------------------------------------------------
    # Persistencia del yo (blueprint §5.4)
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
