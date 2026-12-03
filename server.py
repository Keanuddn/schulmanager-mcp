#!/usr/bin/env python3
"""Schulmanager MCP Server — inoffizieller MCP-Zugriff auf schulmanager-online.de.

Auth: PBKDF2-SHA512 (99999 Iterationen, 512 Byte) über Salt, dann JWT.
Alle Datenabfragen laufen über den zentralen /api/calls-Batch-Endpunkt.
Messaging-Modul ist "messenger" (get-subscriptions, get-messages-by-subscription,
send-message, get-chat-users, create-thread).
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer

BASE = "https://login.schulmanager-online.de/api"
FALLBACK_BUNDLE_VERSION = "138baca5f4c6fb8d92ce"

# ---------------------------------------------------------------------------
# Credentials: Environment oder .env neben der Server-Datei
# ---------------------------------------------------------------------------

def _load_env_file() -> None:
    env_path = Path(__file__).parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)

_load_env_file()

EMAIL = os.environ.get("SCHULMANAGER_EMAIL", "")
PASSWORD = os.environ.get("SCHULMANAGER_PASSWORD", "")

mcp = MCPServer(
    "schulmanager",
    instructions=(
        "Inoffizieller Schulmanager-Online-Zugriff: Nachrichten (Postfach, "
        "Konversationen, Antworten), Stundenplan mit Vertretungen, Hausaufgaben, "
        "Klassenarbeiten, Elternbriefe. Für alles andere: raw_call."
    ),
)

# ---------------------------------------------------------------------------
# API-Client
# ---------------------------------------------------------------------------

class SchulmanagerError(Exception):
    pass


_state: dict[str, Any] = {"token": None, "token_time": 0.0, "user": None, "bundle_version": None}
_client: httpx.AsyncClient | None = None


def _client_get() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            base_url=BASE,
            timeout=30.0,
            headers={
                "User-Agent": "schulmanager-mcp/1.0 (private MCP integration)",
                "Content-Type": "application/json",
            },
        )
    return _client


def _salted_hash(password: str, salt: str) -> str:
    # Salt als UTF-8 (nicht hex!), 512 Byte Output = 1024 Hex-Zeichen
    return hashlib.pbkdf2_hmac(
        "sha512", password.encode("utf-8"), salt.encode("utf-8"), 99999, dklen=512
    ).hex()


async def _fetch_bundle_version() -> str | None:
    """bundleVersion vom Frontend-Bundle abgreifen, Fallback auf Hardcode."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as c:
            r = await c.get("https://login.schulmanager-online.de/")
            for candidate in __import__("re").findall(
                r'[a-f0-9]{20}(?=\.js)', r.text
            ):
                return candidate
    except Exception:
        pass
    return None


async def _login() -> None:
    if not EMAIL or not PASSWORD:
        raise SchulmanagerError(
            "Keine Zugangsdaten: SCHULMANAGER_EMAIL und SCHULMANAGER_PASSWORD "
            "setzen (Environment oder .env neben server.py)."
        )
    c = _client_get()
    r = await c.post("/get-salt", json={"emailOrUsername": EMAIL, "mobileApp": False})
    if r.status_code != 200:
        raise SchulmanagerError(f"get-salt fehlgeschlagen: {r.status_code} {r.text[:200]}")
    salt = r.json()
    if isinstance(salt, dict):
        salt = salt.get("salt")
    if not salt:
        raise SchulmanagerError("Kein Salt erhalten — Account/Institution prüfen.")

    r = await c.post(
        "/login",
        json={
            "emailOrUsername": EMAIL,
            "password": PASSWORD,
            "hash": _salted_hash(PASSWORD, salt),
            "mobileApp": False,
        },
    )
    if r.status_code != 200:
        raise SchulmanagerError(
            f"Login fehlgeschlagen: {r.status_code} {r.text[:200]} "
            "(E-Mail/Passwort falsch oder 2FA aktiv — 2FA wird nicht unterstützt, "
            "in Schulmanager-Einstellungen deaktivieren.)"
        )
    data = r.json()
    token = data.get("jwt") or data.get("token")
    if not token:
        raise SchulmanagerError(f"Login-Antwort ohne JWT: {json.dumps(data)[:200]}")
    _state["token"] = token
    _state["token_time"] = time.time()
    _state["user"] = data.get("user")
    if _state["bundle_version"] is None:
        _state["bundle_version"] = (await _fetch_bundle_version()) or FALLBACK_BUNDLE_VERSION


async def _calls(requests: list[dict[str, Any]], retry_auth: bool = True) -> list[dict[str, Any]]:
    if _state["token"] is None or time.time() - _state["token_time"] > 3600:
        await _login()
    c = _client_get()
    payload = {
        "bundleVersion": _state["bundle_version"],
        "requests": requests,
    }
    r = await c.post(
        "/calls",
        json=payload,
        headers={"Authorization": f"Bearer {_state['token']}"},
    )
    if r.status_code == 401 and retry_auth:
        _state["token"] = None
        await _login()
        return await _calls(requests, retry_auth=False)
    if r.status_code != 200:
        raise SchulmanagerError(f"/calls fehlgeschlagen: {r.status_code} {r.text[:300]}")
    body = r.json()
    results = body.get("results") or []
    errors = []
    for res in results:
        if isinstance(res, dict) and res.get("status") != 200:
            errors.append(f"{res.get('moduleName', '?')}/{res.get('endpointName', '?')}: "
                          f"Status {res.get('status')}: {json.dumps(res.get('data'))[:300]}")
    if errors:
        raise SchulmanagerError("API-Fehler: " + " | ".join(errors))
    return results


async def _call(module: str, endpoint: str, parameters: dict[str, Any] | None = None) -> Any:
    results = await _calls(
        [{"moduleName": module, "endpointName": endpoint, "parameters": parameters or {}}]
    )
    if not results:
        raise SchulmanagerError(f"Leere Antwort von {module}/{endpoint}")
    return results[0].get("data")


def _own_student() -> dict[str, Any]:
    """Für Schüler-Accounts: der eigene User ist der Student. Für Eltern: erstes Kind."""
    user = _state.get("user") or {}
    students = user.get("students") or []
    if students:
        return students[0]
    # Schüler-Account: user selbst hat class-/institutions-Bezug
    return {"id": user.get("id"), "firstname": user.get("firstname"),
            "lastname": user.get("lastname")}


def _fmt_dt(iso: str | None) -> str:
    if not iso:
        return "?"
    return iso.replace("T", " ").replace("Z", "")[:16]


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

import functools

def safe(fn):
    """Tool-Fehler als lesbarer Text zurückgeben statt generischem isError."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except Exception as e:
            return f"Fehler: {e}"
    return wrapper

@mcp.tool()
@safe
async def sm_get_messages() -> str:
    """Postfach-Übersicht: alle Nachrichtenthreads mit Absender, Betreff,
    Ungelesen-Zähler und Zeitpunkt der letzten Nachricht. Neueste zuerst."""
    subs = await _call("messenger", "get-subscriptions")
    out = []
    for s in subs:
        t = s.get("thread") or {}
        out.append(
            f"[{s.get('id')}] {t.get('subject', '?')} — von {t.get('senderString', '?')} "
            f"an {t.get('recipientString', '?')} | ungelesen: {s.get('unreadCount', 0)} "
            f"| letzte Nachricht: {_fmt_dt(t.get('lastMessageTimestamp'))}"
        )
    if not out:
        return "Keine Nachrichtenthreads im Postfach."
    return "\n".join(out)


@mcp.tool()
@safe
async def sm_get_thread(subscription_id: int) -> str:
    """Alle Nachrichten einer Konversation vollständig auslesen (Text + Anhänge).
    subscription_id aus sm_get_messages (Zahl in eckigen Klammern)."""
    data = await _call("messenger", "get-messages-by-subscription",
                       {"subscriptionId": subscription_id})
    messages = (data or {}).get("messages") or []
    out = []
    for m in messages:
        sender = f"{(m.get('sender') or {}).get('firstname', '?')} {(m.get('sender') or {}).get('lastname', '')}".strip()
        lines = [f"— {sender}, {_fmt_dt(m.get('createdAt'))} —", m.get("text") or "(kein Text)"]
        for a in m.get("attachments") or []:
            try:
                meta = json.loads(a.get("file") or "[]")
                name = meta[6] if len(meta) > 6 else "Anhang"
            except Exception:
                name = "Anhang"
            import base64
            url = "https://login.schulmanager-online.de/download-file/" + base64.b64encode(
                (a.get("file") or "").encode()).decode()
            lines.append(f"  Anhang: {name} — {url}")
        out.append("\n".join(lines))
    if not out:
        return "Keine Nachrichten in dieser Konversation."
    return "\n\n".join(out)


@mcp.tool()
@safe
async def sm_send_message(subscription_id: int, text: str) -> str:
    """In einer bestehenden Konversation antworten (subscription_id aus sm_get_messages).
    ACHTUNG: sendet wirklich eine Nachricht im Namen des Accounts."""
    subs = await _call("messenger", "get-subscriptions")
    sub = next((s for s in subs if s.get("id") == subscription_id), None)
    if not sub:
        return f"Fehler: subscription_id {subscription_id} nicht gefunden."
    thread_id = sub["thread"]["id"]
    await _call("messenger", "send-message",
                {"thread": {"id": thread_id}, "text": text, "attachments": []})
    return f"Nachricht in Konversation {subscription_id} gesendet."


@mcp.tool()
@safe
async def sm_get_schedule(start: str | None = None, end: str | None = None) -> str:
    """Stundenplan inkl. Vertretungen/Ausfälle für einen Zeitraum.
    start/end als YYYY-MM-DD; Default: heute bis +7 Tage."""
    from datetime import date, timedelta
    start_d = date.fromisoformat(start) if start else date.today()
    end_d = date.fromisoformat(end) if end else start_d + timedelta(days=7)
    student = _own_student()
    data = await _call("schedules", "get-actual-lessons",
                       {"student": student, "start": start_d.isoformat(),
                        "end": end_d.isoformat()})
    lessons = data if isinstance(data, list) else (data or {}).get("lessons") or []
    if not lessons:
        return f"Keine Stunden für {start_d} bis {end_d} (Ferien/wochenende?)."
    out = []
    for l in lessons:
        day = l.get("day") or l.get("date") or "?"
        start_t = (l.get("startTime") or "?")
        end_t = (l.get("endTime") or "?")
        subject = ((l.get("subject") or {}).get("name")
                   or (l.get("subject") or {}).get("shortName") or "?")
        teacher = ""
        teachers = l.get("teachers") or []
        if teachers:
            t = teachers[0]
            teacher = f" ({t.get('firstname', '')} {t.get('lastname', '')}".strip() + ")"
        room = l.get("room") or l.get("rooms") or ""
        if isinstance(room, list):
            room = ", ".join(str(r.get("name", r)) if isinstance(r, dict) else str(r) for r in room)
        substitution = ""
        if l.get("substitution"):
            s = l["substitution"]
            parts = []
            if s.get("status"):
                parts.append(str(s["status"]))
            if s.get("note"):
                parts.append(str(s["note"]))
            if s.get("teacher"):
                t = s["teacher"]
                parts.append(f"Vertretung: {t.get('firstname', '')} {t.get('lastname', '')}".strip())
            if s.get("room"):
                parts.append(f"Raum: {s['room']}")
            if s.get("subject"):
                sub = s["subject"]
                parts.append(f"Fach: {sub.get('name', sub)}")
            substitution = " — VERTRETUNG: " + ", ".join(parts) if parts else ""
        elif l.get("status") == "cancelled" or l.get("canceled"):
            substitution = " — ENTFAILT"
        out.append(f"{day} {start_t}–{end_t}: {subject}{teacher} {('Raum ' + str(room)) if room else ''}{substitution}")
    return "\n".join(out)


@mcp.tool()
@safe
async def sm_get_homework() -> str:
    """Aktuelle Hausaufgaben (inkl. Hinweise/Anhang-Infos)."""
    data = await _call("classbook", "get-homework", {"student": _own_student()})
    homeworks = (data or {}).get("homeworks") or (data or {}).get("data") or []
    if not homeworks:
        return "Keine Hausaufgaben offen."
    out = []
    for h in homeworks:
        subject = ((h.get("lesson") or {}).get("subject") or {}).get("name", "?")
        due = h.get("dueDate") or h.get("due") or "?"
        out.append(f"{due} | {subject}: {h.get('task') or h.get('text') or '?'}"
                   + (f" (Hinweis: {h['note']})" if h.get("note") else ""))
    return "\n".join(out)


@mcp.tool()
@safe
async def sm_get_exams(start: str | None = None, end: str | None = None) -> str:
    """Klassenarbeiten/Tests im Zeitraum. start/end als YYYY-MM-DD; Default: heute bis +30 Tage."""
    from datetime import date, timedelta
    start_d = date.fromisoformat(start) if start else date.today()
    end_d = date.fromisoformat(end) if end else start_d + timedelta(days=30)
    data = await _call("exams", "get-exams",
                       {"student": _own_student(), "start": start_d.isoformat(),
                        "end": end_d.isoformat()})
    exams = data if isinstance(data, list) else (data or {}).get("exams") or (data or {}).get("data") or []
    if not exams:
        return f"Keine Klassenarbeiten zwischen {start_d} und {end_d}."
    out = []
    for e in exams:
        subject = ((e.get("subject") or {}).get("name")
                   or ((e.get("lesson") or {}).get("subject") or {}).get("name", "?"))
        out.append(f"{e.get('date') or '?'} | {subject} | {e.get('name') or e.get('type') or ''}"
                   + (f" — {e['comment']}" if e.get("comment") else ""))
    return "\n".join(out)


@mcp.tool()
@safe
async def sm_get_letters() -> str:
    """Elternbriefe/Schulbriefe (Titel, Datum, Inhalt)."""
    data = await _call("letters", "get-letters")
    letters = data if isinstance(data, list) else (data or {}).get("letters") or []
    if not letters:
        return "Keine Briefe."
    out = []
    for l in letters:
        out.append(f"{_fmt_dt(l.get('createdAt'))} | {l.get('title') or '?'} | "
                   f"ID {l.get('id')} | {str(l.get('text') or '')[:300]}")
    return "\n".join(out)


@mcp.tool()
@safe
async def sm_raw_call(module: str, endpoint: str, parameters: str = "{}") -> str:
    """Beliebiger Schulmanager-API-Aufruf für nicht abgedeckte Endpunkte.
    module/endpoint wie 'grades/get-grades'; parameters als JSON-String.
    Nutze das, wenn ein fester Tool-Endpunkt fehlt oder die Antwortstruktur
    abweicht — so kann die API vollständig erkundet werden."""
    try:
        params = json.loads(parameters) if parameters and parameters.strip() else {}
    except json.JSONDecodeError as e:
        return f"Fehler: parameters ist kein gültiges JSON ({e})."
    data = await _call(module, endpoint, params)
    return json.dumps(data, ensure_ascii=False, default=str)[:20000]


if __name__ == "__main__":
    mcp.run()
