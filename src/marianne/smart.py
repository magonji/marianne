"""The SMART of a disk, as the server's collector leaves it (deploy/smart/): its health, its bad
sectors and how they change, its temperature and hours.

Marianne runs in a container without the rights to ask a disk for its SMART, so a timer of the
server's does it every hour, as root, and writes the answer to a JSON file readable by all, whole
each time (a temporary file, then renamed):

    {"read_at": ISO time, "ok": true, "device": "/dev/sdb", "exit_status": 0, "smartctl": {...}}
    {"read_at": ISO time, "ok": true, "standby": true}      the disk at rest: not woken up
    {"read_at": ISO time, "ok": false, "error": "disco no conectado"}

Each full reading is kept (data/smart.json), so a change shows against the one before it.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .sources.base import Reading

FILE = "/var/lib/marianne-smart/wd.json"
HISTORY_FILE = "data/smart.json"
# The attributes watched (ata_smart_attributes' ids) and their short names.
REALLOCATED, PENDING, UNCORRECTABLE, CRC = 5, 197, 198, 199
NAMES = {REALLOCATED: "reasignados", PENDING: "pendientes", UNCORRECTABLE: "irrecuperables", CRC: "errores CRC"}
# A rise of these is serious (the alarm strip); one of CRC is the cable or the connection.
SECTORS = (REALLOCATED, PENDING, UNCORRECTABLE)
# Defaults: a reading older than this is stale (the collector runs hourly), a disk hotter than
# this is too hot, and a change shows for this long after it.
STALE_MINUTES, TEMPERATURE_ABOVE, CHANGE_HOURS = 180, 50.0, 24
KEEP = 2000  # readings kept: about 80 days, hourly
BARS = "▁▂▃▄▅▆▇█"


def load(path: Path) -> dict[str, Any]:
    """The collector's file: {"state": "ok" | "standby" | "error", "read_at", "error", "reading"}.
    No file, or one that isn't what the collector writes, is an error too."""
    try:
        data = json.loads(path.read_text())
    except OSError:
        return {"state": "error", "read_at": None, "error": "sin lecturas: ¿está instalado deploy/smart?", "reading": None}
    except ValueError:
        return {"state": "error", "read_at": None, "error": "fichero de lectura ilegible", "reading": None}
    return parse(data)


def parse(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {"state": "error", "read_at": None, "error": "fichero de lectura ilegible", "reading": None}
    read_at = moment(data.get("read_at"))
    if not data.get("ok"):
        return {"state": "error", "read_at": read_at, "error": str(data.get("error") or "smartctl falló"), "reading": None}
    if data.get("standby"):
        return {"state": "standby", "read_at": read_at, "error": "", "reading": None}
    smartctl = data.get("smartctl")
    if not isinstance(smartctl, dict) or read_at is None:
        return {"state": "error", "read_at": read_at, "error": "lectura sin datos de smartctl", "reading": None}
    raw = {}
    for row in (smartctl.get("ata_smart_attributes") or {}).get("table") or []:
        try:
            raw[int(row["id"])] = int(row["raw"]["value"])
        except (KeyError, TypeError, ValueError):
            continue
    passed = (smartctl.get("smart_status") or {}).get("passed")
    reading = {"at": read_at.isoformat(), "passed": passed if isinstance(passed, bool) else None,
               "temperature": (smartctl.get("temperature") or {}).get("current"),
               "hours": (smartctl.get("power_on_time") or {}).get("hours"),
               **{str(attribute): raw.get(attribute) for attribute in NAMES}}
    return {"state": "ok", "read_at": read_at, "error": "", "reading": reading}


def moment(text: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when if when.tzinfo else when.astimezone()


def read_history(path: str) -> list[dict[str, Any]]:
    try:
        readings = json.loads(Path(path).read_text()).get("readings", [])
    except (OSError, ValueError, AttributeError):
        return []
    return [r for r in readings if isinstance(r, dict) and moment(r.get("at"))] if isinstance(readings, list) else []


def keep(path: str, reading: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The readings kept, with this one if it's new (the collector's file is read every few
    seconds, but changes hourly); written only then, whole."""
    readings = read_history(path)
    if reading is None or any(r["at"] == reading["at"] for r in readings):
        return readings
    readings = sorted([*readings, reading], key=lambda r: moment(r["at"]))[-KEEP:]
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_suffix(".tmp")
    temporary.write_text(json.dumps({"readings": readings}, ensure_ascii=False, indent=1) + "\n")
    temporary.replace(file)
    return readings


def changes(readings: list[dict[str, Any]], now: datetime, hours: float) -> dict[int, dict[str, Any]]:
    """Each attribute that changed in the last `hours`: {id: {"from", "to", "rose"}}, from the
    reading before that time to the last; `rose` if it went up at some point in between (an
    increase still counts if it went back down)."""
    since = now - timedelta(hours=hours)
    recent = [k for k, r in enumerate(readings) if moment(r["at"]) >= since]
    if not recent:
        return {}
    start = max(recent[0] - 1, 0)
    window = readings[start:]
    found = {}
    for attribute in NAMES:
        values = [r.get(str(attribute)) for r in window]
        values = [v for v in values if v is not None]
        if len(values) < 2:
            continue
        rose = any(b > a for a, b in zip(values, values[1:]))
        if rose or values[-1] != values[0]:
            found[attribute] = {"from": values[0], "to": values[-1], "rose": rose}
    return found


def sparkline(readings: list[dict[str, Any]], now: datetime, attribute: int = PENDING, days: int = 7) -> str:
    """The last `days` days of an attribute, one character each (the day's highest), from the
    lowest to the highest of them; "·" for a day without readings."""
    today = now.astimezone().date()
    by_day: dict[Any, int] = {}
    for r in readings:
        value = r.get(str(attribute))
        if value is None:
            continue
        day = moment(r["at"]).astimezone().date()
        by_day[day] = max(by_day.get(day, value), value)
    values = [by_day.get(today - timedelta(days=d)) for d in range(days - 1, -1, -1)]
    known = [v for v in values if v is not None]
    if not known:
        return ""
    low, high = min(known), max(known)
    return "".join("·" if v is None else BARS[0 if high == low else round((v - low) / (high - low) * (len(BARS) - 1))]
                   for v in values)


def ago(when: datetime, now: datetime) -> str:
    minutes = max(0, int((now - when).total_seconds() // 60))
    if minutes < 60:
        return f"hace {minutes} min"
    if minutes < 48 * 60:
        return f"hace {minutes // 60} h"
    return f"hace {minutes // 1440} d"


def thousands(number: int) -> str:
    return f"{number:,}".replace(",", " ")


def status_reading(label: str, state: dict[str, Any], readings: list[dict[str, Any]], now: datetime,
                   item: dict[str, Any]) -> Reading:
    """The disk's health: PASSED or not, its temperature, hours and the reading's age; red when
    the health fails (with the alarm strip), it's too hot, or there's no fresh reading."""
    stale = timedelta(minutes=float(item.get("stale_after", STALE_MINUTES)))
    hot = float(item.get("temperature_above", TEMPERATURE_ABOVE))
    hidden = bool(item.get("hidden"))
    last = readings[-1] if readings else None
    if state["state"] == "error":
        note = state["error"] + (f" · {ago(state['read_at'], now)}" if state["read_at"] else "")
        return Reading(label, "SIN DISCO" if "conectado" in state["error"] else "ERROR", note=note, alert=True, hidden=hidden)
    if state["read_at"] is None or now - state["read_at"] > stale:
        when = f"última lectura {ago(state['read_at'], now)}" if state["read_at"] else "sin hora de lectura"
        return Reading(label, "SIN LEER", note=f"{when}: ¿funciona marianne-smart.timer?", alert=True, hidden=hidden)
    if last is None:
        return Reading(label, "EN REPOSO", note=f"aún sin lectura completa · {ago(state['read_at'], now)}", hidden=hidden)
    passed = last.get("passed")
    temperature = last.get("temperature")
    parts = []
    if temperature is not None:
        parts.append(f"{temperature} °C")
    if last.get("hours") is not None:
        parts.append(f"{thousands(last['hours'])} h")
    if state["state"] == "standby":
        parts.append(f"en reposo · lectura {ago(moment(last['at']), now)}")
    else:
        parts.append(ago(state["read_at"], now))
    too_hot = temperature is not None and temperature > hot
    alert = passed is False or too_hot
    alarm = f"{label}: SMART no pasa la comprobación de salud" if passed is False else None
    value = "PASSED" if passed else "FALLA" if passed is False else "¿SALUD?"
    return Reading(label, value, note=" · ".join(parts), alert=alert, alarm=alarm, hidden=hidden)


def sectors_reading(label: str, title: str, readings: list[dict[str, Any]], now: datetime,
                    item: dict[str, Any]) -> Reading:
    """The bad sectors: the pending ones with their change since the reading before and their
    week, and the reallocated, uncorrectable and CRC errors. A rise of the sectors in the last
    `change_hours` is red with the alarm strip, one of CRC red (the cable?); fewer pending sectors,
    good news (the notice strip). `title`: the disk's name for the strips."""
    hidden = bool(item.get("hidden"))
    if not readings:
        return Reading(label, "–", note="sin lecturas", hidden=hidden)
    last = readings[-1]
    found = changes(readings, now, float(item.get("change_hours", CHANGE_HOURS)))
    previous = readings[-2] if len(readings) > 1 else None
    pending = last.get(str(PENDING))
    step = ""
    if previous and pending is not None and previous.get(str(PENDING)) is not None:
        difference = pending - previous[str(PENDING)]
        step = f"▲{difference}" if difference > 0 else f"▼{-difference}" if difference < 0 else ""
    parts = [" ".join(p for p in (step, sparkline(readings, now)) if p)]
    for attribute, short in ((REALLOCATED, "reas"), (UNCORRECTABLE, "irrec"), (CRC, "crc")):
        value = last.get(str(attribute))
        parts.append(f"{short} {'–' if value is None else value}")
    risen = [a for a in SECTORS if found.get(a, {}).get("rose")]
    crc = found.get(CRC, {}).get("rose")
    if crc:
        parts.append("¿cable o conexión?")
    text = lambda attributes: " · ".join(  # noqa: E731
        f"{NAMES[a]} {found[a]['from']} → {found[a]['to']}" for a in attributes)
    alarm = f"{title}: {text(risen)}" if risen else None
    fell = found.get(PENDING)
    notice = (f"{title}: {text([PENDING])}" if fell and not fell["rose"] and fell["to"] < fell["from"] and not risen
              else None)
    return Reading(label, "–" if pending is None else str(pending), "pend.", note=" · ".join(p for p in parts if p),
                   alert=bool(risen or crc), alarm=alarm, notice=notice, hidden=hidden)
