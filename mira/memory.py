"""Memory engine and continual learning (blueprint §3).

Hierarchy:
  - Episodic (short term): SQLite table with timestamp and metadata.
  - Semantic (long term): vector store (embeddings) for RAG.
  - Belief store: facts/opinions with confidence, revisable.

"Learning" = updating retrievable memory + structured state (not the weights).
Retrieval weighted by recency × importance × relevance (Generative Agents).
Consolidation ("sleep"): summarizes episodic->semantic, decays salience, promotes
what's important, and synthesizes *insights*.
"""
from __future__ import annotations

import math
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

import numpy as np


SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id         TEXT PRIMARY KEY,
    text       TEXT NOT NULL,
    kind       TEXT DEFAULT 'observation',
    source     TEXT DEFAULT 'self',
    ts         REAL NOT NULL,
    salience   REAL DEFAULT 0.4,
    confidence REAL DEFAULT 0.7,
    consolidated INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_mem_ts ON memories(ts);
CREATE INDEX IF NOT EXISTS idx_mem_kind ON memories(kind);

CREATE TABLE IF NOT EXISTS beliefs (
    id         TEXT PRIMARY KEY,
    statement  TEXT NOT NULL,
    confidence REAL DEFAULT 0.6,
    updated_ts REAL NOT NULL,
    evidence   INTEGER DEFAULT 1
);
"""


class Memory:
    def __init__(self, cfg, llm):
        self.cfg = cfg
        self.llm = llm
        from .config import resolve
        self.db_path = resolve(cfg.db_path)
        self.vec_path = resolve(cfg.vector_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self.decay = cfg.get("decay_lambda", 0.03)
        self.w_r = cfg.get("w_recency", 0.9)
        self.w_i = cfg.get("w_importance", 1.2)
        self.w_v = cfg.get("w_relevance", 1.4)
        self.k = cfg.get("retrieve_k", 6)
        self.prune_floor = cfg.get("prune_below_salience", 0.12)
        self.lang = cfg.get("language", "es")

        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.executescript(SCHEMA)
        self._conn.commit()

        # Parallel vector store: ids + embedding matrix (persisted as .npz).
        # The lock keeps (ids, mat) coherent between the background memory
        # writer thread and retrieval — an append mid-retrieve desyncs the
        # similarity math ("shapes (759,) (760,)", 10-jul).
        self._ids: list[str] = []
        self._mat: np.ndarray | None = None
        self._vec_lock = threading.Lock()
        self._load_vectors()

    # ------------------------------------------------------------------
    # Vector store (numpy on disk — robust and without heavy dependencies)
    # ------------------------------------------------------------------
    def _load_vectors(self) -> None:
        if self.vec_path.exists():
            try:
                data = np.load(self.vec_path, allow_pickle=True)
                self._ids = list(data["ids"])
                self._mat = data["mat"]
                return
            except Exception:
                pass
        self._ids, self._mat = [], None

    def _save_vectors(self) -> None:
        try:
            with self._vec_lock:
                mat = (self._mat if self._mat is not None
                       else np.zeros((0, 1), np.float32))
                ids = np.array(self._ids, dtype=object)
            np.savez(self.vec_path, ids=ids, mat=mat)
        except Exception as e:
            print(f"[MEM] could not save vectors: {e}", flush=True)

    def _add_vector(self, mem_id: str, vec: np.ndarray) -> None:
        vec = vec.astype(np.float32).reshape(1, -1)
        with self._vec_lock:
            if self._mat is None or self._mat.shape[0] == 0:
                self._mat = vec
                self._ids = [mem_id]
            else:
                if vec.shape[1] != self._mat.shape[1]:
                    # Mismatched dimensions (e.g. the embedding model changed): resize.
                    d = self._mat.shape[1]
                    vec = _resize(vec, d)
                self._mat = np.vstack([self._mat, vec])
                self._ids.append(mem_id)

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------
    def write(self, text: str, kind: str = "observation", source: str = "self",
              salience: float = 0.4, confidence: float = 0.7) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        mem_id = uuid.uuid4().hex
        ts = time.time()
        self._conn.execute(
            "INSERT INTO memories(id,text,kind,source,ts,salience,confidence) "
            "VALUES(?,?,?,?,?,?,?)",
            (mem_id, text, kind, source, ts, float(salience), float(confidence)),
        )
        self._conn.commit()
        try:
            self._add_vector(mem_id, self.llm.embed(text))
            self._save_vectors()
        except Exception as e:
            print(f"[MEM] embed/store failed: {e}", flush=True)
        return mem_id

    # ------------------------------------------------------------------
    # Weighted retrieval (recency × importance × relevance)
    # ------------------------------------------------------------------
    def retrieve(self, query: str, k: int | None = None,
                 kinds: Iterable[str] | None = None) -> list[dict]:
        k = k or self.k
        rows = self._fetch_rows(kinds)
        if not rows:
            return []
        now = time.time()
        by_id = {r["id"]: r for r in rows}

        scores: dict[str, float] = {}
        # Coherent snapshot: the writer thread may append while we compute.
        with self._vec_lock:
            mat, ids = self._mat, list(self._ids)
        if mat is not None and mat.shape[0] and query.strip():
            q = self.llm.embed(query).astype(np.float32)
            q = _resize(q.reshape(1, -1), mat.shape[1]).reshape(-1)
            qn = np.linalg.norm(q) or 1.0
            sims = (mat @ q) / (np.linalg.norm(mat, axis=1) * qn + 1e-8)
            for idx, mem_id in enumerate(ids[:sims.shape[0]]):
                if mem_id in by_id:
                    scores[mem_id] = float(sims[idx])

        ranked = []
        for r in rows:
            relevance = scores.get(r["id"], 0.0)
            recency = math.exp(-self.decay * ((now - r["ts"]) / 3600.0))
            importance = r["salience"]
            total = self.w_r * recency + self.w_i * importance + self.w_v * relevance
            ranked.append((total, r))
        ranked.sort(key=lambda x: x[0], reverse=True)
        return [r for _, r in ranked[:k]]

    def recent(self, k: int = 20, kinds: Iterable[str] | None = None) -> list[dict]:
        rows = self._fetch_rows(kinds, order="ts DESC", limit=k)
        return rows

    def _fetch_rows(self, kinds: Iterable[str] | None = None,
                    order: str = "ts DESC", limit: int | None = None) -> list[dict]:
        q = "SELECT id,text,kind,source,ts,salience,confidence,consolidated FROM memories"
        params: list[Any] = []
        if kinds:
            kinds = list(kinds)
            q += " WHERE kind IN (%s)" % ",".join("?" * len(kinds))
            params += kinds
        q += f" ORDER BY {order}"
        if limit:
            q += " LIMIT ?"
            params.append(limit)
        cur = self._conn.execute(q, params)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def count(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]

    # ------------------------------------------------------------------
    # Belief store (belief revision) — blueprint §3.3
    # ------------------------------------------------------------------
    def upsert_belief(self, statement: str, confidence: float = 0.6) -> None:
        statement = statement.strip()
        if not statement:
            return
        # Does a very similar belief already exist? (by embedding)
        existing = self._nearest_belief(statement)
        now = time.time()
        if existing and existing[1] > 0.86:
            bid = existing[0]
            row = self._conn.execute(
                "SELECT confidence,evidence FROM beliefs WHERE id=?", (bid,)
            ).fetchone()
            conf, ev = row
            new_conf = min(1.0, (conf * ev + confidence) / (ev + 1))
            self._conn.execute(
                "UPDATE beliefs SET confidence=?,evidence=?,updated_ts=? WHERE id=?",
                (new_conf, ev + 1, now, bid),
            )
        else:
            self._conn.execute(
                "INSERT INTO beliefs(id,statement,confidence,updated_ts,evidence) "
                "VALUES(?,?,?,?,1)",
                (uuid.uuid4().hex, statement, confidence, now),
            )
        self._conn.commit()

    def _nearest_belief(self, statement: str) -> tuple[str, float] | None:
        rows = self._conn.execute("SELECT id,statement FROM beliefs").fetchall()
        if not rows:
            return None
        q = self.llm.embed(statement)
        # Belief vectors are cached per id: without this, every upsert
        # re-embedded EVERY stored belief through Ollama (O(n) HTTP calls).
        cache = getattr(self, "_belief_vecs", None)
        if cache is None:
            cache = self._belief_vecs = {}
        best, best_sim = None, -1.0
        for bid, st in rows:
            v = cache.get(bid)
            if v is None:
                v = cache[bid] = self.llm.embed(st)
            d = min(q.size, v.size)
            sim = float(np.dot(q[:d], v[:d]) /
                        ((np.linalg.norm(q[:d]) * np.linalg.norm(v[:d])) + 1e-8))
            if sim > best_sim:
                best, best_sim = bid, sim
        return (best, best_sim) if best else None

    def beliefs(self, top: int = 8) -> list[dict]:
        cur = self._conn.execute(
            "SELECT statement,confidence FROM beliefs ORDER BY confidence DESC LIMIT ?",
            (top,),
        )
        return [{"statement": s, "confidence": c} for s, c in cur.fetchall()]

    # ------------------------------------------------------------------
    # Consolidation ("sleep") — blueprint §3.3
    # ------------------------------------------------------------------
    def consolidate(self) -> dict:
        """Summarizes recent memories, decays salience, prunes trivia, synthesizes an insight."""
        report = {"decayed": 0, "pruned": 0, "insight": None}

        # 1) Salience decay for old, non-consolidated memories.
        now = time.time()
        rows = self._fetch_rows(order="ts ASC")
        for r in rows:
            age_h = (now - r["ts"]) / 3600.0
            if r["kind"] in ("insight", "fact", "belief"):
                continue
            new_sal = r["salience"] * math.exp(-0.05 * age_h)
            if abs(new_sal - r["salience"]) > 1e-3:
                self._conn.execute("UPDATE memories SET salience=? WHERE id=?",
                                   (new_sal, r["id"]))
                report["decayed"] += 1

        # 2) Prune trivial memories below the floor.
        cur = self._conn.execute(
            "SELECT id FROM memories WHERE salience < ? AND kind NOT IN "
            "('insight','fact','belief','dialogue')", (self.prune_floor,))
        prune_ids = [r[0] for r in cur.fetchall()]
        for pid in prune_ids:
            self._conn.execute("DELETE FROM memories WHERE id=?", (pid,))
        report["pruned"] = len(prune_ids)
        self._conn.commit()
        if prune_ids:
            self._forget_vectors(set(prune_ids))

        # 3) Reflection: synthesizes a high-level insight from recent memories.
        recent = self.recent(k=20)
        if len(recent) >= 4 and self.llm.available:
            corpus = "\n".join(f"- ({r['kind']}) {r['text']}" for r in recent)
            if self.lang == "en":
                instruction = ("You are Mira reflecting on your recent experiences. "
                              "Synthesize ONE high-level learning or pattern in 1-2 "
                              "sentences, in first person.")
            else:
                instruction = ("Eres Mira reflexionando sobre tus experiencias recientes. "
                              "Sintetiza UN aprendizaje o patrón de alto nivel en 1-2 frases, "
                              "en primera persona.")
            insight = self.llm.summarize(corpus, instruction=instruction)
            if insight:
                self.write(insight, kind="insight", source="self", salience=0.8)
                report["insight"] = insight
        return report

    def _forget_vectors(self, ids_to_drop: set[str]) -> None:
        with self._vec_lock:
            if self._mat is None or not self._ids:
                return
            keep = [i for i, mid in enumerate(self._ids)
                    if mid not in ids_to_drop]
            self._ids = [self._ids[i] for i in keep]
            self._mat = self._mat[keep] if keep else None
        self._save_vectors()

    def close(self) -> None:
        try:
            self._save_vectors()
            self._conn.commit()
            self._conn.close()
        except Exception:
            pass


def _resize(vec: np.ndarray, dim: int) -> np.ndarray:
    """Adjusts a vector/matrix (n,d0) to (n,dim) by trimming or padding."""
    d0 = vec.shape[1]
    if d0 == dim:
        return vec
    if d0 > dim:
        return vec[:, :dim]
    pad = np.zeros((vec.shape[0], dim - d0), dtype=vec.dtype)
    return np.hstack([vec, pad])
