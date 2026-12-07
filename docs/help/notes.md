# Notizen

Stand: 2026-11-17

## Zweck

Notizen sind ARIAs Markdown-Arbeitsbereich. Sie sind bewusst von Memory getrennt: Eine Note ist ein bearbeitbares Dokument, während Memory semantische Fakten, Präferenzen, Dokument-Chunks und gelernte Erfahrung speichert.

## Arbeiten mit Notes

Unter `/notes` kannst du:

- neue Markdown-Notizen erstellen
- vorhandene Notes bearbeiten
- Notes in Ordnern organisieren
- Notes aus Karten oder Editor in einen anderen Ordner verschieben
- Ordner anlegen und umbenennen
- die dichte Listenansicht für schnelles Scannen nutzen
- mehrere Notes auswählen und gemeinsam verschieben
- jede Note als Markdown exportieren

Beim Verschieben aktualisiert ARIA Markdown-Pfad und Frontmatter. Wenn Notes indexiert sind, wird der Notes-Index passend nachgezogen.

## Inbox und Ordner

Die Inbox ist der neutrale Startort für unorganisierte Notes. Bestehende Ordner werden im Editor und beim Verschieben angeboten. So kannst du Ordnung herstellen, ohne Pfade von Hand zu bearbeiten.

## Suche und Index

Notes können für Suche und Kontext indexiert werden. Der Index ist abgeleitet. Wenn du eine Note löschst, soll auch der zugehörige Indexeintrag entfernt werden.

Mit dem Suchfeld auf `/notes` durchsuchst du deine Notizen; ARIA nutzt dafür den Qdrant-Index und weicht nur auf die Dateisuche aus, wenn dort nichts passt.

## Notizen aus Chat und Vibe:Lab

Aus dem Chat speicherst du den Verlauf («Chat als Notiz speichern») oder eine Webquelle («Webquelle als Notiz») als Notiz. Vibe:Lab kann einen fertigen Lauf (Aufgabe und Ergebnis) oder den Chat eines LLM-Fensters als Notiz speichern; sie landet im Ordner `Vibe-Lab/<Jahr-Monat>`, zum Beispiel `Vibe-Lab/2026-11`.

## ARIA und deine Notizen

ARIA kann deine Notizen im Chat lesen und durchsuchen. Notizen anlegen oder ändern kann es nur nach deiner Bestätigung.

## Unterschied zu Memory

Nutze Notes für:

- Arbeitsnotizen
- Entwürfe
- Meeting- oder Projekttexte
- längere Markdown-Inhalte

Nutze Memory für:

- stabile Fakten
- Präferenzen
- Dokument-RAG
- Experience Memory und gelernte Muster

## Gute Tests nach einem Update

- neue Note in einem vorhandenen Ordner erstellen
- Note aus einer Karte in einen anderen Ordner verschieben
- Note im Editor verschieben
- mehrere Notes in der Listenansicht markieren und verschieben
- danach Suche/Index-Verhalten prüfen
