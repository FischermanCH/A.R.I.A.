# ARIA Hilfe: Pricing und USD-Kosten

Stand: 2026-11-17

## Ziel

ARIA soll sichtbar machen, wie viel LLM- und Embedding-Nutzung kostet. Das gilt nicht nur für sichtbare Chat-Antworten, sondern auch für interne Agentic-Aufrufe wie Routing, Guardrail-Entscheide, RSS-Zusammenfassungen, native Web-Suchen, Rezeptvorschläge und RAG/Memory-Embeddings.

ARIA berechnet Kosten nur, wenn für das verwendete Modell ein Preis bekannt ist. Unbekannte Modelle werden nicht geraten, sondern in `/stats` als unbepreist gezeigt.

Wichtig: Diese Werte sind lokale Nutzungsschätzungen und keine abrechnungsgenaue Provider-Rechnung. Token- und Kostenarchive folgen ihrer eigenen begrenzten Aufbewahrung; Native Traces verwenden standardmässig sieben Tage. Beim Start und durch Wartung werden alte Runtime-Daten automatisch bereinigt. Persönliche Erinnerungen, Dokumente, Notizen und Rezepte sind keine Sweep-Ziele.

## Datenquelle

Primäre Quelle ist die LiteLLM-GitHub-Preisliste:

- ARIA synchronisiert `model_prices_and_context_window.json` aus dem LiteLLM-Repository
- ARIA importiert oder installiert dafür **nicht** das LiteLLM-Python-Paket
- die letzte gute Kopie wird lokal unter `pricing.litellm_cache_file` gecached
- beim Start wird die Kopie nur erneuert, wenn sie älter als `pricing.refresh_interval_days` (Standard 7) ist; «Preise aktualisieren» auf `/stats` erneuert sie immer; das blosse Öffnen von `/stats` ruft keine Preisliste ab
- wenn GitHub nicht erreichbar ist, nutzt ARIA die letzte gute lokale Kopie
- wenn noch keine Kopie existiert, nutzt ARIA einen kleinen gebündelten Notfallseed

Ein LiteLLM-Proxy kann weiterhin normal als LLM-Provider genutzt werden. Das Pricing ist davon getrennt.

## Manuelle Overrides

Eigene Deployments, Provider-Aliase oder Vertrags-/Sonderpreise können in der Pricing-Admin-UI unter `/stats` gepflegt werden.

Wichtige Felder in `config/config.yaml`:

- `pricing.enabled`
- `pricing.currency`
- `pricing.litellm_cache_file`
- `pricing.refresh_interval_days`
- `pricing.model_aliases.<geloggter-modellname>`
- `pricing.chat_models.<modell>`
- `pricing.embedding_models.<modell>`

Manuelle Preise sollten mit `source_name: Manual` oder `notes: source=manual` markiert werden, wenn sie beim Refresh Vorrang behalten sollen.

Beispiel Alias:

```yaml
pricing:
  model_aliases:
    openai/embed-small: openai/text-embedding-3-small
    embed-small: openai/text-embedding-3-small
```

## Berechnung

Chat:

- Input-Kosten: `prompt_tokens * input_per_million / 1_000_000`
- Output-Kosten: `completion_tokens * output_per_million / 1_000_000`

Embeddings:

- Input-Kosten: `embedding_tokens * input_per_million / 1_000_000`

`total_cost_usd` ist die Summe der bekannten Teile. Wenn kein Preis gefunden wird, bleibt der Kostenanteil `null` und das Modell erscheint in der Coverage als unbepreist.

## Sichtbarkeit in `/stats`

`/stats` beantwortet vier Fragen: Ist ARIA gesund? Was kostet es? Was macht ARIA? Wie voll sind die Speicher? Der Kostenblock zeigt heute, 7 Tage und Monat (geloggt und nachträglich geschätzt), das Tagesdiagramm der letzten 30 Tage, die Kosten nach Modell und die grössten Kostentreiber. Der Preisstatus zeigt die Abdeckung für Chat- und Embedding-Modelle, unbepreiste Modelle und Tokens sowie unbepreiste Web-Suchen. Preisquellen, Cache-Status, Refresh-Knopf und die manuellen Alias-/Preis-Overrides stehen in der **Preisverwaltung** unter «Technik». Dort erscheinen nur die konfigurierten oder tatsächlich verwendeten Modelle (höchstens 20 Zeilen).

Wenn ältere Token-Zeilen später durch neue Preise oder Aliase bepreist werden können, kann die geschätzte Summe höher sein als die ursprünglich geloggte Summe.

## Kosten-Chip und Monatslimit

Der Chip «API Monat» in der Kopfzeile zeigt die API-Kosten des laufenden Kalendermonats aus ARIAs eigener Nutzungsstatistik (nur für Administratoren). Unter Einstellungen → Modelle → **Kosten & Limit** siehst du sie je Modell und kannst ein gemeinsames Monatslimit setzen: Der Chip wird ab 80 % gelb und ab 95 % rot. Das Limit sperrt keine Aufrufe. Das Restguthaben beim Anbieter lässt sich per API nicht abfragen und wird nicht geschätzt. In Vibe:Lab zeigt die Kopfzeile statt des Kosten-Chips das Kontingent des Coding-Agents.

## Coding-Agents

Coding-Agents (Codex, Claude Code) melden bei einem Abo-Login ihr Kontingent statt Dollar. In Vibe:Lab zeigt ein Chip den verbleibenden Anteil; `/stats` zeigt die Läufe mit geschätzten Kosten als API-Äquivalent. Das ist keine Rechnung; ohne Kostenangabe steht «unbekannt» statt 0 $.

## Pflegeprozess

1. `/stats` öffnen (Aktualisieren, Aliase und manuelle Preise gibt es nur in der **Erweiterten Ansicht**).
2. **Preise aktualisieren** ausführen.
3. Coverage prüfen.
4. Für Provider-/Proxy-Namen Aliase setzen.
5. Für Sonderpreise manuelle Preise setzen.
6. Danach einen kleinen Prompt ausführen und prüfen, ob Chat-Details Tokens und USD zeigen.

## Fehlerbilder

- `0 tokens`, obwohl ein LLM sichtbar genutzt wurde: Metering-Bug im jeweiligen Action-Pfad.
- `n/a` oder unbepreist: Modellname ist nicht bekannt oder Alias fehlt.
- Refresh dauert sehr lange: GitHub/LiteLLM-Quelle prüfen; ARIA sollte auf Cache/Seed zurückfallen und nicht endlos warten.
