# Connections

Connections sind explizite Profile zu externen Systemen. Sie sind eine der wichtigsten Grundlagen für ARIAs agentisches Routing.

Unterstützte Familien:

- SSH
- SFTP
- SMB
- RSS
- Beobachtete Webseiten
- Discord
- HTTP API
- Google Calendar
- Webhook
- SMTP
- IMAP
- MQTT
- MCP (externe MCP-Server)
- Coding-Agent-Verbindungen (für Vibe:Lab, an eine bestehende SSH-Verbindung gebunden)

Google Calendar, MQTT, SMTP und IMAP sind in der Oberfläche als «Alpha!» markiert.

## Metadaten sind wichtig

Pflege:

- Titel
- Kurzbeschreibung
- Aliase
- Tags
- Beschreibung (wofür die Verbindung gedacht ist)

ARIA nutzt diese Informationen, damit der Agent die passende Verbindung findet (semantische Suche im Routing-Index), und als Kontext für Aktionen. Der Knopf «Check mit LLM» im Formular kann Metadaten vorschlagen. Gute Metadaten machen Prompts wie `mein dns server`, `management server` oder `security news` deutlich zuverlässiger.

## Agentic Action Flow

Bei Action-Prompts kann ARIA Connection-Metadaten, Qdrant-Kandidaten, aktuellen Kontext und LLM-Drafts kombinieren. Policy und Guardrails entscheiden weiterhin, ob die Aktion erlaubt ist, bestätigt werden muss oder blockiert wird.

## Beispiele

- SSH: read-only Health- und Disk-Checks
- SMB/SFTP: Dateien innerhalb erlaubter Pfade listen, lesen und (mit Guardrails und Bestätigung) schreiben
- HTTP API: konfigurierte Health-Endpunkte prüfen
- Discord/Webhook: ausgehende Nachrichten mit Bestätigung
- RSS: Digests mit Titel, Quelle, Datum, Kurztext und Link
- Google Calendar: read-only Terminabfragen über die geheime iCal-Adresse aus Google Calendar; kein Google-Cloud-/OAuth-Setup im aktuellen Alpha-Enduser-Pfad

Nützliche Referenzen:

- [`docs/help/alpha-help-system.de.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/docs/help/alpha-help-system.de.md)
- [`docs/product/feature-list.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/docs/product/feature-list.md)
- [`docs/setup/setup-overview.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/docs/setup/setup-overview.md)
