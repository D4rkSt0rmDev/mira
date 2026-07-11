"""Gmail client (read-only): unread count + latest senders/subjects.

Deliberately small: Mira reports what's waiting, she doesn't send mail.
"""
from __future__ import annotations

import requests

API = "https://gmail.googleapis.com/gmail/v1/users/me"


class Gmail:
    def __init__(self, auth, lang: str = "es"):
        self.auth = auth
        self.lang = lang

    def _t(self, es: str, en: str) -> str:
        return en if self.lang == "en" else es

    @property
    def available(self) -> bool:
        return (self.auth is not None and self.auth.authorized
                and any("gmail" in s for s in self.auth.scopes()))

    def unread_summary(self, k: int = 3) -> tuple[bool, str]:
        hdrs = self.auth.headers() if self.available else None
        if not hdrs:
            return False, self._t("no tengo acceso a tu correo todavía",
                                  "I don't have access to your email yet")
        try:
            r = requests.get(f"{API}/messages", headers=hdrs,
                             params={"q": "is:unread category:primary",
                                     "maxResults": k}, timeout=10)
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            return False, self._t(f"no pude revisar el correo ({str(e)[:60]})",
                                  f"couldn't check your email ({str(e)[:60]})")
        total = data.get("resultSizeEstimate", 0)
        msgs = data.get("messages", []) or []
        if not msgs:
            return True, self._t("no tienes correos nuevos",
                                 "you have no new emails")
        lines = []
        for m in msgs[:k]:
            try:
                r = requests.get(f"{API}/messages/{m['id']}", headers=hdrs,
                                 params={"format": "metadata",
                                         "metadataHeaders": ["From", "Subject"]},
                                 timeout=10)
                r.raise_for_status()
                hs = {h["name"]: h["value"]
                      for h in r.json().get("payload", {}).get("headers", [])}
                sender = hs.get("From", "?").split("<")[0].strip(' "')
                subject = hs.get("Subject", self._t("(sin asunto)", "(no subject)"))
                lines.append(self._t(f"{sender} sobre «{subject[:60]}»",
                                     f"{sender} about “{subject[:60]}”"))
            except Exception:
                continue
        head = self._t(f"tienes {total} sin leer", f"you have {total} unread")
        if lines:
            head += self._t(". Los últimos: ", ". Latest: ") + "; ".join(lines)
        return True, head
