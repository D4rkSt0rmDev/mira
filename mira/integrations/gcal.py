"""Google Calendar client (REST v3) + tiny bilingual "when" parser.

Only two operations the agent needs: list events in a window, and create an
event from natural language ("recuérdame el dentista mañana a las 5",
"schedule lunch with Ana on friday at 2pm").
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

import requests

API = "https://www.googleapis.com/calendar/v3"

_WEEKDAYS = {
    # es
    "lunes": 0, "martes": 1, "miercoles": 2, "miércoles": 2, "jueves": 3,
    "viernes": 4, "sabado": 5, "sábado": 5, "domingo": 6,
    # en
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4,
    "saturday": 5, "sunday": 6,
}


def parse_when(text: str, now: datetime | None = None) -> tuple[datetime | None, str]:
    """Extracts a datetime from ES/EN natural language and returns
    (start, leftover_text). Understands: hoy/today, mañana/tomorrow,
    pasado mañana, weekday names, "a las 5(:30)", "at 5pm", "de la tarde/noche",
    "por la mañana". Defaults: today; hour defaults to 09:00 if only a day."""
    now = now or datetime.now().astimezone()
    t = " " + text.lower() + " "
    day = None

    def cut(m):
        nonlocal t
        t = t[:m.start()] + " " + t[m.end():]

    m = re.search(r"\bpasado\s+ma[ñn]ana\b|\bday after tomorrow\b", t)
    if m:
        day = now + timedelta(days=2); cut(m)
    if day is None:
        m = re.search(r"\bma[ñn]ana\b(?!\s+por)|\btomorrow\b", t)
        # "mañana" is also "morning": only treat as +1 day when it is not
        # preceded by "por la/de la/in the/this" (that case is a time of day).
        if m and not re.search(r"(por la|de la|esta|in the|this)\s*$",
                               t[:m.start()]):
            day = now + timedelta(days=1); cut(m)
    if day is None:
        m = re.search(r"\bhoy\b|\btoday\b|\btonight\b|\besta noche\b", t)
        if m:
            day = now; cut(m)
    if day is None:
        for name, wd in _WEEKDAYS.items():
            m = re.search(rf"\b(el |este |próximo |proximo |next |on |this )*{name}\b", t)
            if m:
                ahead = (wd - now.weekday()) % 7 or 7   # always the NEXT one
                day = now + timedelta(days=ahead); cut(m)
                break

    hour, minute, ampm = None, 0, ""
    # "a las 5", "a la 1:30", "at 5pm", "at 17:30", bare "5pm"
    m = re.search(r"\b(?:a las?|at)\s+(\d{1,2})(?:[:.h](\d{2}))?\s*(am|pm|h)?\b", t) \
        or re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", t)
    if m:
        hour = int(m.group(1)) % 24
        minute = int(m.group(2) or 0)
        ampm = (m.group(3) or "").lower()
        cut(m)
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
    # time-of-day words modify an ambiguous hour (or set a default one)
    tod = ""
    m = re.search(r"\b(de la|por la|in the|this) (tarde|noche|afternoon|evening|night)\b", t)
    if m:
        cut(m)
        tod = "pm"
        if hour is None:
            hour = 19 if m.group(2) in ("noche", "evening", "night") else 16
        elif hour < 12:
            hour += 12
    m = re.search(r"\b(de la|por la|in the|this) (ma[ñn]ana|morning)\b", t)
    if m:
        cut(m)
        tod = "am"
        if hour is None:
            hour = 9
    # Bare small hour with no am/pm hint: "a las 5" is an appointment at
    # 17:00 far more often than one at dawn.
    if hour is not None and not ampm and not tod and 1 <= hour <= 7:
        hour += 12
    # "mediodía"/"noon", "medianoche"/"midnight"
    if re.search(r"\bmediod[íi]a\b|\bnoon\b", t):
        t = re.sub(r"\b(al? )?mediod[íi]a\b|\b(at )?noon\b", " ", t); hour = 12
    if re.search(r"\bmedianoche\b|\bmidnight\b", t):
        t = re.sub(r"\b(a )?medianoche\b|\b(at )?midnight\b", " ", t); hour = 0

    if day is None and hour is None:
        return None, text
    day = day or now
    if hour is None:
        hour = 9
    start = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if start < now and day.date() == now.date() and hour <= 12:
        # "a las 5" said in the evening usually means 5pm, not 5am tomorrow
        pm = start + timedelta(hours=12)
        start = pm if pm > now else start + timedelta(days=1)
    leftover = re.sub(r"\s+", " ", t).strip(" .,;-")
    return start, leftover


class GoogleCalendar:
    def __init__(self, auth, calendar_id: str = "primary", lang: str = "es"):
        self.auth = auth
        self.cal = calendar_id or "primary"
        self.lang = lang

    def _t(self, es: str, en: str) -> str:
        return en if self.lang == "en" else es

    @property
    def available(self) -> bool:
        return self.auth is not None and self.auth.authorized

    # ------------------------------------------------------------------
    def events(self, when: str = "today") -> tuple[bool, str]:
        """Human summary of events for 'today' | 'tomorrow' | 'week'."""
        hdrs = self.auth.headers() if self.available else None
        if not hdrs:
            return False, self._t("no tengo acceso a tu calendario todavía",
                                  "I don't have access to your calendar yet")
        now = datetime.now().astimezone()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if when == "tomorrow":
            start += timedelta(days=1)
            end = start + timedelta(days=1)
        elif when == "week":
            end = start + timedelta(days=7)
        else:  # today
            start = now                     # from now on, not past events
            end = now.replace(hour=23, minute=59, second=59)
        try:
            r = requests.get(f"{API}/calendars/{self.cal}/events", headers=hdrs,
                             params={"timeMin": start.isoformat(),
                                     "timeMax": end.isoformat(),
                                     "singleEvents": "true",
                                     "orderBy": "startTime", "maxResults": 8},
                             timeout=10)
            r.raise_for_status()
            items = r.json().get("items", [])
        except Exception as e:
            return False, self._t(f"no pude leer el calendario ({str(e)[:60]})",
                                  f"couldn't read the calendar ({str(e)[:60]})")
        if not items:
            label = {"today": self._t("hoy", "today"),
                     "tomorrow": self._t("mañana", "tomorrow"),
                     "week": self._t("esta semana", "this week")}[when]
            return True, self._t(f"no tienes nada en el calendario {label}",
                                 f"you have nothing on your calendar {label}")
        parts = []
        for ev in items:
            st = ev.get("start", {})
            title = ev.get("summary", self._t("(sin título)", "(untitled)"))
            if "dateTime" in st:
                dt = datetime.fromisoformat(st["dateTime"])
                hh = dt.strftime("%H:%M")
                if when == "week":
                    dname = (_ES_DAYS if self.lang != "en" else _EN_DAYS)[dt.weekday()]
                    parts.append(f"{dname} {hh} {title}")
                else:
                    parts.append(f"{hh} {title}")
            else:  # all-day
                parts.append(self._t(f"todo el día: {title}", f"all day: {title}"))
        label = {"today": self._t("hoy", "today"),
                 "tomorrow": self._t("mañana", "tomorrow"),
                 "week": self._t("esta semana", "this week")}[when]
        return True, self._t(f"{label} tienes: ", f"{label} you have: ") + \
            "; ".join(parts)

    def add_event(self, title: str, when_text: str = "",
                  duration_min: int = 60) -> tuple[bool, str]:
        hdrs = self.auth.headers() if self.available else None
        if not hdrs:
            return False, self._t("no tengo acceso a tu calendario todavía",
                                  "I don't have access to your calendar yet")
        start, leftover = parse_when(when_text or title)
        if when_text == "" and leftover:
            title = leftover or title      # the date words were inside the title
        if start is None:
            start = (datetime.now().astimezone() + timedelta(days=1)).replace(
                hour=9, minute=0, second=0, microsecond=0)
        end = start + timedelta(minutes=duration_min)
        body = {"summary": title.strip().capitalize(),
                "start": {"dateTime": start.isoformat()},
                "end": {"dateTime": end.isoformat()},
                "reminders": {"useDefault": True}}
        try:
            r = requests.post(f"{API}/calendars/{self.cal}/events",
                              headers={**hdrs, "Content-Type": "application/json"},
                              json=body, timeout=10)
            r.raise_for_status()
        except Exception as e:
            return False, self._t(f"no pude crear el evento ({str(e)[:60]})",
                                  f"couldn't create the event ({str(e)[:60]})")
        dname = (_ES_DAYS if self.lang != "en" else _EN_DAYS)[start.weekday()]
        return True, self._t(
            f"apuntado: {body['summary']}, el {dname} a las {start.strftime('%H:%M')}",
            f"noted: {body['summary']}, {dname} at {start.strftime('%H:%M')}")


_ES_DAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_EN_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
