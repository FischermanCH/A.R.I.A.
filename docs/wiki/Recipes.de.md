# Rezepte

Rezepte sind ARIAs sichtbares Automationsmodell. Legacy-Skills bleiben nur als Kompatibilitätsbrücken erhalten.

Ein Rezept ist ein kuratiertes JSON-Manifest mit:

- Beschreibung, optionalem Zeitplan und Kategorie (ob ein Rezept zu einer Anfrage passt, entscheidet ARIA anhand der Rezeptbeschreibung und der aktivierten Rezepte, nicht über feste Trigger-Wörter)
- Connection-Referenzen
- geordneten Steps
- optionalen LLM-Transforms
- Guardrail- und Bestätigungsverhalten

## Capability-Familien

- SSH
- SFTP
- SMB
- RSS
- Discord
- Webhook
- HTTP API
- SMTP / IMAP
- MQTT
- Google Kalender (lesen)
- Chat-Ausgabe (`chat_send`, ohne Konfiguration)
- LLM-Transform-Steps

## Wie Rezepte zu Agentic Actions passen

Rezepte sind explizite, reviewbare Workflows. Agentic Action Flow ist die Runtime-Architektur darum herum:

1. Kontext anreichern
2. begrenzten Draft bauen oder auswählen
3. Policy/Guardrails anwenden
4. ausführen oder fragen/blocken

So bleiben Rezepte kontrolliert, profitieren aber trotzdem vom LLM-Verständnis.

## Wiederkehrende Abläufe

Wiederholt beobachtete, vergleichbare Aktionen können als inaktiven Rezeptentwurf angeboten werden. Alternativ legt `recipe_remember` einen ausdrücklich gewünschten Ablauf ab. Beides ersetzt keine Prüfung: Ein Rezept wird erst durch eine bewusste Nutzeraktion gespeichert und bleibt den bestehenden Guardrails und Bestätigungen unterworfen.

Der frühere Chat-Lernmodus mit Start-/Stop-Kommandos ist entfernt. Solche Nachrichten werden heute als normale Chat-Nachrichten behandelt.

Ein Rezeptentwurf wird nie automatisch aktiv: Er bleibt inaktiv, bis du ihn unter «Meine Rezepte» prüfst und aktivierst.

## Schritte an eine Verbindungsart binden

Ein Schritt kann statt an eine feste Verbindung an eine Verbindungsart gebunden werden (`connection_kind`, zum Beispiel `ssh`, mit `binding=all` für alle passenden oder `binding=one` für genau eine Verbindung; höchstens 20 Ziele). Vor dem Ausführen nennt die Bestätigung die aufgelösten Ziele.

## Rezepte verwalten

Rezepte verwaltest du unter Rezepte: «Meine Rezepte», «Start» (Assistent, Import, Vorlagen) und «Core / System». Rezepte lassen sich duplizieren (die Kopie ist immer inaktiv), als JSON exportieren und importieren. Ändern, Importieren und Aktivieren braucht die Erweiterte Ansicht; im Benutzermodus sind Rezepte nur lesbar.

## Samples

Mitgelieferte Samples sind Templates. Refs, Hosts, URLs, Discord-Ziele und Guardrails müssen an die eigene Umgebung angepasst werden.

Mitgeliefert werden drei adaptive, schreibgeschützte SSH-Beispiele (Uptime, Festplattenbelegung, Update-Prüfung). Sie laufen auf allen konfigurierten SSH-Hosts. Importiere sie unter Rezepte → Start → «Vorlage importieren».

Nützliche Referenzen:

- [`samples/recipes/`](https://github.com/FischermanCH/A.R.I.A./tree/main/samples/recipes)
- [`docs/product/feature-list.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/docs/product/feature-list.md)
