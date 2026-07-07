"""HTN (Hierarchical Task Network) planner — blueprint §2.2.

Autonomy requires decomposing abstract goals into executable primitive
actions. Here:

  - OPERATORS (primitives): map 1:1 to the tools from §4. During planning they
    only model precondition/effect over a symbolic state; the real execution
    happens afterward, via ToolBox.
  - METHODS: decompose a compound task into subtasks, with preconditions.
  - NEURO-SYMBOLIC FALLBACK: if no symbolic method fits, the LLM proposes a
    decomposition restricted to the set of available operators, which is
    validated symbolically before execution (rejects nonexistent operators).

It's a GTPyhop-style HTN (Dana Nau), self-contained for embedded use. `gtpyhop`
is available as an alternative backend if the canonical planner is preferred.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Callable

try:
    import gtpyhop  # reference HTN backend (optional)
    HAS_GTPYHOP = True
except Exception:
    HAS_GTPYHOP = False


@dataclass
class Op:
    """Primitive operator = an executable tool."""
    name: str
    tool: str                                   # tool name in ToolBox
    precond: Callable[[dict, dict], bool] = lambda s, a: True
    effect: Callable[[dict, dict], None] = lambda s, a: None
    arg_keys: list[str] = field(default_factory=list)


class Planner:
    def __init__(self, llm, toolbox):
        self.llm = llm
        self.tools = toolbox
        self.lang = getattr(toolbox, "lang", "es")
        self.ops: dict[str, Op] = {}
        self.methods: dict[str, list[Callable[[dict, dict], Any]]] = {}
        self._build_domain()

    # ------------------------------------------------------------------
    # Domain: Mira's operators and methods
    # ------------------------------------------------------------------
    def _build_domain(self) -> None:
        def eff_observed(s, a): s["observed"] = True
        def eff_researched(s, a): s["researched"] = True; s["curiosity"] = max(0.0, s.get("curiosity", 0.5) - 0.15)
        def eff_stored(s, a): s["stored"] = True
        def eff_reflected(s, a): s["reflected"] = True

        self._declare_op(Op("op_detect", "detect_objects", effect=eff_observed))
        self._declare_op(Op("op_search", "web_search", effect=eff_researched,
                            arg_keys=["query"]))
        self._declare_op(Op("op_store", "store_memory", effect=eff_stored,
                            arg_keys=["text", "salience", "kind"]))
        self._declare_op(Op("op_reflect", "reflect", effect=eff_reflected))
        self._declare_op(Op("op_query_mem", "query_memory", arg_keys=["query"]))
        self._declare_op(Op("op_speak", "speak", arg_keys=["text"]))
        self._declare_op(Op("op_wait", "wait", arg_keys=["seconds"]))

        # Methods (decomposition of abstract goals)
        self._declare_method("learn_about_world", self._m_learn_about_world)
        self._declare_method("research_topic", self._m_research_topic)
        self._declare_method("observe_environment", self._m_observe_environment)
        self._declare_method("converse", self._m_converse)
        self._declare_method("rest_consolidate", self._m_rest_consolidate)

    def _declare_op(self, op: Op) -> None:
        self.ops[op.name] = op

    def _declare_method(self, task: str, fn: Callable) -> None:
        self.methods.setdefault(task, []).append(fn)

    # --- Concrete methods ---
    def _m_learn_about_world(self, s, a):
        default_topic = "something new about the world" if self.lang == "en" \
            else "algo nuevo del mundo"
        topic = s.get("topic") or default_topic
        return [("observe_environment", {}),
                ("research_topic", {"topic": topic}),
                ("rest_consolidate", {})] if s.get("energy", 1.0) < 0.3 else \
               [("observe_environment", {}),
                ("research_topic", {"topic": topic}),
                ("op_reflect", {})]

    def _m_research_topic(self, s, a):
        default_topic = "interesting facts" if self.lang == "en" else "curiosidades"
        topic = a.get("topic") or s.get("topic") or default_topic
        query = f"introduction to {topic}" if self.lang == "en" else f"introducción a {topic}"
        return [("op_search", {"query": query}),
                ("op_store", {"text": "__last_observation__", "salience": 0.6,
                              "kind": "fact"})]

    def _m_observe_environment(self, s, a):
        return [("op_detect", {})]

    def _m_converse(self, s, a):
        default_entity = "the person present" if self.lang == "en" else "la persona presente"
        return [("op_query_mem", {"query": s.get("topic", default_entity)})]

    def _m_rest_consolidate(self, s, a):
        return [("op_reflect", {})]

    # ------------------------------------------------------------------
    # Planning (recursive decomposition)
    # ------------------------------------------------------------------
    def find_plan(self, sym_state: dict, tasks: list[tuple]) -> list[tuple] | None:
        plan: list[tuple] = []
        if self._decompose(copy.deepcopy(sym_state), list(tasks), plan, depth=0):
            return plan
        return None

    def _decompose(self, state: dict, tasks: list[tuple], plan: list[tuple],
                   depth: int) -> bool:
        if depth > 12:
            return False
        if not tasks:
            return True
        head, *rest = tasks
        name, args = head if isinstance(head, tuple) else (head, {})

        # Is it a primitive operator?
        if name in self.ops:
            op = self.ops[name]
            if not op.precond(state, args):
                return False
            new_state = copy.deepcopy(state)
            op.effect(new_state, args)
            plan.append((name, args))
            if self._decompose(new_state, rest, plan, depth + 1):
                return True
            plan.pop()
            return False

        # Is it a compound task with methods?
        if name in self.methods:
            for method in self.methods[name]:
                sub = method(state, args)
                if sub is False or sub is None:
                    continue
                if self._decompose(copy.deepcopy(state), list(sub) + rest,
                                   plan, depth + 1):
                    return True
            return False

        # Unknown task.
        return False

    # ------------------------------------------------------------------
    # Neuro-symbolic fallback: the LLM proposes, the system validates
    # ------------------------------------------------------------------
    def llm_decompose(self, goal: str, sym_state: dict) -> list[tuple] | None:
        if not self.llm.available:
            return None
        op_catalog = "\n".join(
            f"- {op.name}(args={op.arg_keys}) -> tool {op.tool}"
            for op in self.ops.values()
        )
        if self.lang == "en":
            system = (
                "You are Mira's symbolic planner. Break the goal down into a SHORT "
                "sequence of EXISTING primitive operators. Reply ONLY with a JSON "
                "array of steps: [{\"op\": <name>, \"args\": {...}}]. "
                "Don't invent operators outside the catalog.\n\nCATALOG:\n" + op_catalog
            )
            prompt = f"GOAL: {goal}\nSTATE: {_short_state(sym_state)}"
        else:
            system = (
                "Eres el planificador simbólico de Mira. Descompón el objetivo en una "
                "secuencia CORTA de operadores primitivos EXISTENTES. Responde SOLO con "
                "un array JSON de pasos: [{\"op\": <nombre>, \"args\": {...}}]. "
                "No inventes operadores fuera del catálogo.\n\nCATÁLOGO:\n" + op_catalog
            )
            prompt = f"OBJETIVO: {goal}\nESTADO: {_short_state(sym_state)}"
        proposal = self.llm.propose_json(prompt, system)
        if not isinstance(proposal, list):
            return None
        return self.validate(proposal)

    def validate(self, proposal: list) -> list[tuple] | None:
        """Rejects nonexistent operators; returns the valid steps."""
        plan: list[tuple] = []
        for step in proposal:
            if not isinstance(step, dict):
                continue
            op = step.get("op") or step.get("operator") or step.get("name")
            args = step.get("args", {}) or {}
            if op in self.ops:
                plan.append((op, args))
        return plan or None

    # ------------------------------------------------------------------
    # High-level API
    # ------------------------------------------------------------------
    def plan_goal(self, sym_state: dict, goal: str) -> list[tuple]:
        """Symbolic HTN first; if nothing fits, validated LLM decomposition."""
        if goal in self.methods:
            plan = self.find_plan(sym_state, [(goal, {})])
            if plan:
                return plan
        # No symbolic method fits -> neuro-symbolic
        plan = self.llm_decompose(goal, sym_state)
        if plan:
            print(f"[HTN] LLM decomposition for '{goal}': "
                  f"{[p[0] for p in plan]}", flush=True)
            return plan
        # Safe last resort: observe the environment.
        return [("op_detect", {})]


def _short_state(s: dict) -> str:
    keys = ("curiosity", "boredom", "social_need", "energy", "topic")
    return ", ".join(f"{k}={s[k]}" for k in keys if k in s)
