# Navigation, Menüs und Erweiterte Ansicht

Stand: 2026-11-17

## Zweck

ARIAs Navigation ist in Bereiche aufgeteilt, damit Alltagsarbeit und technische Pflege nicht im selben Menü miteinander konkurrieren. Der Header, das Account-Menü und die Bereichsnavigation folgen derselben Struktur.

## Header

Der Header zeigt die aktuelle Hauptnavigation für den Bereich, in dem du gerade arbeitest. Unterseiten sollen nicht plötzlich in ein anderes Hauptmenü springen:

- Settings-Unterseiten behalten die Settings-Navigation.
- Admin-Unterseiten behalten die Admin-Navigation.
- Memory-Unterseiten behalten die Memory-Navigation.
- Recipes und Connections behalten ihren eigenen Bereichskontext.

Detailfunktionen liegen als Karten oder Inhalte auf der Seite, nicht als wechselnde Header-Sondermenüs.

## Account-Menü

Das Account-Menü ist der Einstieg in die grossen Bereiche:

- Chat
- Memory
- Notizen
- Vibe:Lab (Coding-Agents, Terminal und LLM-Fenster, siehe eigene Hilfe)
- Einstellungen
- Statistiken
- Updates, wenn relevant
- Hilfe

Wenn **Erweiterte Ansicht** aktiv ist, wird **Einstellungen** im Account-Menü zu einem aufklappbaren Eintrag mit **Einstellungen** und **Admin**. Damit bleibt Admin erreichbar, ohne die normale Alltagsnavigation zu überladen.

## Erweiterte Ansicht

**Erweiterte Ansicht** ersetzt die frühere Admin-Modus-Sprache in der normalen UI. Sie schaltet technische Bereiche sichtbar, ändert aber nicht automatisch deine Rolle.

Wichtig:

- Nur berechtigte Admins können Admin-Funktionen nutzen.
- Wenn Erweiterte Ansicht aus ist, bleiben normale Arbeitsbereiche sichtbar.
- Technische Systemseiten werden ausgeblendet, damit die normale Bedienung ruhiger bleibt.
- Du kannst die Option unter `/config/admin-mode` umschalten.

## Einstellungen

`/config` ist der ruhige Settings-Hub. Dort findest du Alltags- und Betriebsoptionen wie:

- LLM und Embeddings
- Aussehen und Sprache
- Verbindungen und Rezepte
- Updates
- Logs und Backup
- Zugriff und Security

Viele technische Details erscheinen erst bei aktiver Erweiterter Ansicht.

## Darstellung und Themes

Unter **Einstellungen → Persönlichkeit → Aussehen & Theme** wählst du Theme-Set, Palette und Hintergrundstil. Die Theme-Sets «Steampunk Labor» und «Fischerman-Terminal» zeigen ein Bildrahmen-Bild mit lebendigen Instrumenten: Lampen, Zeiger, Röhren und beim Fischerman-Terminal auch Uhren und ein Oszilloskop folgen dem Zustand von ARIA (Ruhe, Lauf, wartet auf dich). Bei «Bewegung reduzieren» im System stehen die Effekte still.

«Warp Core» kommt ohne Bildrahmen aus und lässt der App fast die ganze Fläche: durchscheinendes Glas, ein kreisendes Licht am aktiven Fenster und unten eine Statusleiste mit Ring. Arbeitet ARIA, dreht der Ring schnell und wird orange; wartet etwas auf dich, pulsiert er. Am Desktop zeigt eine schmale Leiste rechts das Kontingent. Jede Seite ist ein Fenster mit zwei kleinen abgeschrägten Ecken (oben links, unten rechts) und einem feinen Lichtrand. Als Arbeit zählen auch Aufträge, die im Hintergrund des Chats laufen (die Anzeige folgt dem Takt der Auftragsabfrage, bis zu 10 Sekunden). Zwei kleine orange Striche im Rahmen (oben links und unten rechts) gehören zum Fenster. Solange ARIA arbeitet, wird der Rand orange und atmet leise, ein Lichtstrahl läuft unter der Kopfzeile entlang und die Striche am linken Rand laufen nach oben. Der Hintergrund bleibt ruhig. Das Theme gilt für Desktop, iPad und iPhone (auf dem iPhone mit demselben feinen Rand und dem atmenden Rand bei Arbeit, nur mit kleinerer Statusleiste und ohne Randleisten).

Bei «Warp Core» stellst du unter **Aussehen & Theme** Hauptfarbe und Markierungsfarbe ein: ein Farbton-Regler mit Schnellwahl und ein Regler **Intensität** von ruhig bis kräftig (so sind auch sehr satte Farben wie `#00ff00` möglich). «Zurück zu gespeicherten Farben» setzt auf den zuletzt gespeicherten Stand zurück, nicht auf die Werkseinstellung. Für die älteren Themes legst du dort ausserdem eine **eigene Darstellung** (fünf Farben) über die Vorlage; die Vorschau ändert sich sofort, gespeichert wird erst mit «Speichern».

Der Rahmen gilt pro Gerät und erscheint, wenn der Bildschirm gross genug ist: am Desktop in grossen Fenstern, auf dem iPad quer und hoch, auf dem iPhone im Hochformat, wenn ARIA als App vom Home-Bildschirm läuft (nicht im Browser-Tab und nicht quer). Sonst bleibt der Bildschirm ohne Rahmen. Beim Fischerman-Terminal wählst du «Mit Labor» oder «Gross» (Labor nur am Rand); auf dem Tablet erscheint der Rahmen immer ganz, ohne Labor. Fehlt ein Rahmen, zeigt die Zeile **Anzeige-Prüfung** auf der Seite, was die Entscheidung auf diesem Gerät gesehen hat.

## Admin

Mit eingeschalteter Erweiterten Ansicht ist `/config` zugleich die Admin-Übersicht. Admin ist in echte Gruppen aufgeteilt:

- **Systemkonfiguration**
- **Daten & Verbindungen**
- **Memory**
- **Betrieb**
- **Rezepte & Lernen**

Jede Gruppe hat eine eigene Seite. Ein Klick auf eine Admin-Gruppe wechselt sichtbar den Inhalt, statt nur auf einen Anker innerhalb einer langen Seite zu springen.

## Memory

Memory ist ein eigener Bereich:

- `/memories` zeigt den grafischen Gedächtnis-Browser.
- `/memories/import` importiert Dokumente und Memory-Daten.
- `/memories/create` erfasst manuelle Erinnerungen.
- `/memories/auto-memory` zeigt das persönliche Modell.
- `/memories/maintenance` sammelt technische Pflege.

Memory-Wartung ist nicht mehr als globale Admin-Abkürzung verdoppelt, sondern bleibt im Memory-Kontext.

## Rezepte

Recipes sind als eigener Bereich gegliedert:

- `/recipes` ist der Rezepte-Hub.
- `/recipes/mine` ist die Arbeitsliste für gespeicherte Rezepte.
- `/recipes/start` und `/recipes/templates` helfen beim Erstellen und Importieren.
- `/recipes/system` zeigt mitgelieferte Systemrezepte.

## Connections

Connections sind über Settings erreichbar, behalten aber einen eigenen Bereichskontext. Die Übersicht ist absichtlich kein Live-Status-Dashboard; operative Signale gehören in Stats oder dedizierte Statusseiten.

## Mobile und iOS

Auf schmalen Viewports dürfen Menüs, Tabs und Hilfelinks umbrechen. Der Account-Einstieg bleibt der zentrale Weg, wenn Header-Navigation nicht alles gleichzeitig zeigen kann.

## Gute Tests nach einem Update

- Account-Menü mit und ohne Erweiterte Ansicht öffnen
- `/config`, `/config/access` und `/config/operations` prüfen
- `/memories`, `/memories/import`, `/memories/auto-memory` und `/memories/maintenance` prüfen
- `/recipes`, `/recipes/mine`, `/recipes/start` und `/recipes/system` prüfen
- dieselben Wege auf iPhone-Breite prüfen
