# Schulmanager MCP

> Unofficial MCP server for [Schulmanager Online](https://schulmanager-online.de) (German school portal): messages, timetable incl. substitutions, homework, exams, parent letters. README in German, tool names self-explanatory.

Inoffizieller MCP-Server für [Schulmanager Online](https://schulmanager-online.de) —
Nachrichten, Stundenplan mit Vertretungen, Hausaufgaben, Klassenarbeiten, Elternbriefe.
Nutzung der inoffiziellen API (`get-salt` → PBKDF2-SHA512-Login → JWT → `/api/calls`), eigenes Risiko.

## Tools

| Tool | Was es macht |
|---|---|
| `sm_get_messages` | Postfach: alle Threads mit Absender, Betreff, Ungelesen |
| `sm_get_thread` | Eine Konversation komplett (Text + Anhänge-Links) |
| `sm_send_message` | In Konversation antworten (sendet wirklich!) |
| `sm_get_schedule` | Stundenplan inkl. Vertretungen/Ausfälle (Zeitraum wählbar) |
| `sm_get_homework` | Hausaufgaben |
| `sm_get_exams` | Klassenarbeiten/Tests |
| `sm_get_letters` | Eltern-/Schulbriefe |
| `sm_raw_call` | Beliebiger API-Endpunkt (`module/endpoint` + JSON-Parameter) |

## Einrichtung

1. Zugangsdaten in `.env` neben `server.py` (Vorlage: `.env.example`):
   ```
   SCHULMANAGER_EMAIL=...
   SCHULMANAGER_PASSWORD=...
   ```
2. In Bionic/Client als MCP-Server registrieren (siehe `mcp-config.example.json`):
   ```json
   {
     "mcpServers": {
       "schulmanager": {
         "command": "<Projekt>/schulmanager-mcp/.venv/bin/python",
         "args": ["<Projekt>/schulmanager-mcp/server.py"],
         "env": {
           "SCHULMANAGER_EMAIL": "...",
           "SCHULMANAGER_PASSWORD": "..."
         }
       }
     }
   }
   ```
3. Client neu starten, Tools testen: „Was steht morgen auf dem Stundenplan?", „Zeig mir neue Nachrichten".

## Hinweise

- **2FA wird nicht unterstützt** — für diesen Account in Schulmanager deaktivieren.
- `bundleVersion` wird beim Login automatisch vom Frontend-Bundle abgegriffen, Fallback hardcoded.
- Token wird gecacht und bei 401 automatisch neu geholt.
- Nicht zu häufig pollen (Vertretungsplan-Check 1–2×/Tag reicht); bei exzessiver Nutzung droht Sperrung durch Schulmanager GmbH.
