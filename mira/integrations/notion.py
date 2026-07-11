"""Notion client: quick notes onto a page, to-dos, and search.

Uses an internal-integration token (a single paste in the panel wizard: no
OAuth dance). The token's integration must be connected to the target page
(page menu → Connections → your integration).
"""
from __future__ import annotations

import re

import requests

API = "https://api.notion.com/v1"
VERSION = "2022-06-28"


class Notion:
    def __init__(self, token: str, page_id: str = "", lang: str = "es"):
        self.token = (token or "").strip()
        self.page_id = _clean_id(page_id)
        self.lang = lang

    def _t(self, es: str, en: str) -> str:
        return en if self.lang == "en" else es

    @property
    def available(self) -> bool:
        return bool(self.token)

    def _hdrs(self) -> dict:
        return {"Authorization": f"Bearer {self.token}",
                "Notion-Version": VERSION,
                "Content-Type": "application/json"}

    # ------------------------------------------------------------------
    def me(self) -> tuple[bool, str]:
        """Connection test: the integration's bot name."""
        try:
            r = requests.get(f"{API}/users/me", headers=self._hdrs(), timeout=10)
            r.raise_for_status()
            return True, r.json().get("name", "ok")
        except Exception as e:
            return False, str(e)[:80]

    def add_note(self, text: str, todo: bool = False) -> tuple[bool, str]:
        """Appends a paragraph (or a to-do checkbox) to the configured page."""
        if not self.available:
            return False, self._t("Notion no está conectado todavía",
                                  "Notion isn't connected yet")
        if not self.page_id:
            return False, self._t("no hay página de notas configurada en Notion",
                                  "no default Notion page configured")
        text = (text or "").strip()
        if not text:
            return False, self._t("nada que apuntar", "nothing to note down")
        kind = "to_do" if todo else "paragraph"
        block = {"object": "block", "type": kind,
                 kind: {"rich_text": [{"type": "text",
                                       "text": {"content": text[:1800]}}]}}
        if todo:
            block[kind]["checked"] = False
        try:
            r = requests.patch(f"{API}/blocks/{self.page_id}/children",
                               headers=self._hdrs(),
                               json={"children": [block]}, timeout=10)
            r.raise_for_status()
        except Exception as e:
            return False, self._t(f"no pude escribir en Notion ({str(e)[:60]})",
                                  f"couldn't write to Notion ({str(e)[:60]})")
        return True, self._t(f"apuntado en Notion: {text[:80]}",
                             f"noted in Notion: {text[:80]}")

    def search(self, query: str) -> tuple[bool, str]:
        if not self.available:
            return False, self._t("Notion no está conectado todavía",
                                  "Notion isn't connected yet")
        try:
            r = requests.post(f"{API}/search", headers=self._hdrs(),
                              json={"query": query[:100], "page_size": 4},
                              timeout=10)
            r.raise_for_status()
            results = r.json().get("results", [])
        except Exception as e:
            return False, self._t(f"no pude buscar en Notion ({str(e)[:60]})",
                                  f"couldn't search Notion ({str(e)[:60]})")
        titles = [_title_of(x) for x in results]
        titles = [t for t in titles if t]
        if not titles:
            return True, self._t(f"no encontré nada en Notion sobre '{query}'",
                                 f"found nothing in Notion about '{query}'")
        return True, self._t("en Notion encontré: ", "in Notion I found: ") + \
            "; ".join(titles)


def _clean_id(raw: str) -> str:
    """Accepts a bare id, a dashed id, or a full Notion URL and returns the id.
    This is what kills the copy-paste pain: any pasted form works."""
    raw = (raw or "").strip()
    m = re.search(r"([0-9a-f]{32})", raw.replace("-", ""))
    return m.group(1) if m else raw


def _title_of(obj: dict) -> str:
    props = obj.get("properties", {})
    for p in props.values():
        if p.get("type") == "title":
            return "".join(t.get("plain_text", "")
                           for t in p.get("title", []))[:70]
    if obj.get("object") == "page":
        t = obj.get("title") or []
        return "".join(x.get("plain_text", "") for x in t)[:70]
    return ""
