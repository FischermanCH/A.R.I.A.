# Vibe:Lab

Vibe:Lab verbindet Coding-Agents, Terminal und ARIAs Hauptchat in einer gemeinsamen Arbeitsansicht.

## Erste Schritte

Solange noch nichts eingerichtet ist, zeigt Vibe:Lab drei Karten in dieser Reihenfolge:

1. **Coding-Agent einrichten** (nur für Administratorinnen und Administratoren): Du bindest Codex oder Claude Code an einen SSH-Host. Für einen reinen LLM-Chat ist dieser Schritt optional; für Uploads, Messwerte und Coding-Agent-Fenster ist er nötig.
2. **Projekt anlegen**: Du wählst den Projektordner und den Coding-Agent, der den SSH-Host bestimmt.
3. **Workspace anlegen**: Ein Workspace speichert ein bis vier Fenster und ihre Anordnung.

## Projekte, Agents und Workspaces

Ein **Projekt** besteht aus einem Projektordner und dem SSH-Host, auf dem er liegt. «Verbindung» bedeutet in Vibe:Lab immer diese SSH-Verbindung. Du legst das Projekt einmal unter **Projekte** an (`/vibelab/projects`). Daran hängst du beliebig viele **Coding-Agents** an, zum Beispiel Codex und Claude Code für denselben Ordner: in den **Projekt-Einstellungen** im Abschnitt «Angehängte Coding-Agents» mit **Coding-Agent hinzufügen**. ARIA legt den Agent auf dem Host des Projekts an und prüft ihn einmal. Alle Agents eines Projekts laufen über denselben Host. Mit **Vom Projekt lösen** entfernst du einen Agent wieder aus dem Projekt (der Standard-Agent lässt sich erst lösen, wenn ein anderer Standard gewählt ist). Der dritte Reiter **Coding-Agents** verwaltet die eingerichteten Coding-Agents selbst.

Autonomie, Modell und Denkaufwand stellst du **pro Agent** ein. So kann Claude auf demselben Projekt mehr Rechte haben als Codex und umgekehrt. Der **Standard-Agent** gilt, wenn ein Fenster keinen anderen wählt. Jedes Coding-Agent-Fenster wählt selbst, welchen angehängten Agent es nutzt (unter dem Eingabefeld). LLM-Chat- und Terminal-Fenster brauchen nur das Projekt.

Ein **Workspace** speichert nur die Anordnung von bis zu vier Fenstern. Er besitzt keinen eigenen Ordner. Du kannst ihn oben erstellen, umbenennen oder löschen; das Layout wird automatisch gespeichert. Das Löschen eines Workspace löscht weder Projekte noch Agents noch Arbeitsdaten.

## Projekt-Einstellungen

Auf der Seite eines Projekts (**Bearbeiten** in der Projektliste) findest du:

- **SSH-Verbindung** (nur Anzeige) und **Standard-Agent**: Neue Coding-Agent-Fenster starten mit diesem Agent.
- **Name**, **Beschreibung** und **Projektordner**. Der Projektordner ist die Sicherheitsgrenze für Agents, Uploads und Lesezugriffe. **Ordner durchsuchen** wählt ihn auf dem Host aus; existiert er noch nicht, zeigt ARIA eine Vorschau und legt ihn nach deiner Bestätigung an (optional als Git-Repository).
- **Standard-Fenstertyp** und **LLM-Profil** (ein gespeichertes Profil oder ARIAs Standard-LLM).
- **Gedankenansicht** (Aus, Kurz, Ausführlich): zeigt Zusammenfassungen und Pläne des Anbieters; Denk-Token können Kosten verursachen.
- **Upload-Quote (MiB)** für die Austauschdateien des Projekts und **Abgeschlossene Läufe nach Tagen archivieren** (Standard 7, 0 schaltet es aus).
- Pro angehängtem Agent: **Autonomie**, **Modell** und **Denkaufwand**. Die Beschreibungen der Felder stehen hinter dem ⓘ neben dem Abschnittstitel.

Die Projektliste zeigt zusätzlich Upload-Nutzung und die Arbeitskopien des Projekts. **Arbeitskopien aufräumen** entfernt nur saubere, bereits übernommene Arbeitskopien und verlangt als Bestätigung den Projektnamen.

## Fenster und Layout

- **LLM-Chat** zeigt standardmässig denselben aktiven Chat wie ARIAs Hauptchat, einschliesslich dessen Verlauf und Memory. Eine bestimmte Unterhaltung kann später ausdrücklich gebunden werden.
- **Coding-Agent** arbeitet mit dem gewählten Agent im zugehörigen Ordner und ist für Administratorinnen und Administratoren verfügbar.
- **Terminal** öffnet für Administratorinnen und Administratoren eine direkte Shell über die gewählte Verbindung (siehe unten).

Im Kopf jedes Fensters wählst du Projekt und Fenstertyp (auf kleinen Bildschirmen hinter dem ⋯ «Projekt und Fenstertyp»). Das Menü **Layout** oben bietet 1 bis 4 Fenster: bei 2 Fenstern **Nebeneinander** oder **Übereinander**, bei 3 Fenstern **Fokus** oder **Spalten**. Die Trennbalken zwischen den Fenstern lassen sich ziehen, und Fenster lassen sich über ihren Kopf umordnen. Das Layout bleibt gespeichert.

## Was der Agent gerade tut

Im Kopf jedes Coding-Agent-Fensters zeigt ein Chip den Zustand: **Arbeitet** (mit dem aktuellen Schritt, der Laufzeit und der letzten Ausgabe), **Wartet auf dich** (eine Freigabe oder Rückfrage steht aus), **Keine Ausgabe** (ein langer Befehl oder eine Denkpause ist möglich) oder **Keine Verbindung**. Das ARIA-Logo oben links und der Titel des Browser-Tabs folgen demselben Zustand auf jeder Seite: grün pulsierend, solange ein Agent arbeitet, amber bei einer offenen Freigabe, gestrichelt bei Ruhe oder Verbindungsverlust. Dazu zeigt Vibe:Lab das Kontingent des Coding-Agents, sobald der Dienst es gemeldet hat (zum Beispiel «Codex-Agent noch 82 %» oder «Claude-Agent noch 64 %»; auf dem Handy entfällt der Zusatz «Agent»). Der Chip **Kontext** im Fensterkopf zeigt, wie voll das Kontextfenster des Agents ist, sobald er einen Wert gemeldet hat.

Unter jeder Frage eines Laufs stehen zwei kleine Aktionen. **Prompt wiederverwenden** setzt die Frage zurück ins Eingabefeld, damit du sie anpassen und erneut senden kannst, ohne sie neu zu tippen. **Schritt entfernen** blendet die Frage samt Antwort aus der Ansicht aus, zum Beispiel nach einem Fehler. Das ändert nur die Ansicht: Der Coding-Agent erinnert sich weiterhin an den Schritt, und seine Dateiänderungen bleiben bestehen. Laufende Läufe und der einzige verbleibende Schritt lassen sich nicht entfernen.

## Eingabe, Modell und Befehle

Die Eingabe unten setzt standardmässig den letzten Lauf fort («Setzt fort: …»). **Neuer Lauf** beginnt mit frischem Kontext. Wählst du bei einem älteren Lauf **Fortsetzen**, erscheint über der Eingabe der Chip **Fortsetzen von:** mit der Aufgabe dieses Laufs; **Abbrechen** im Chip verwirft die Wahl wieder.

Das ⋯-Menü neben der Eingabe enthält je nach Fenster: **Neuer Lauf (frischer Kontext)** bzw. **Neuer Chat**, **Datei hochladen**, **Lauf als Notiz speichern**, **Notizen öffnen**, **Chat exportieren**, **Austauschdateien · Entwicklungsverlauf**, **Laufarchiv**, **Benachrichtigungen**, **Ton**, einen Link zur **Autonomie** des Agents sowie bei laufenden oder fertigen Läufen **Technische Details**, **Änderungen ansehen** und **Abbrechen**. Bei Coding-Agent-Fenstern wählst du dort auch **Modell** und **Denkaufwand**; die Auswahl gilt für dieses Fenster und die Liste kommt vom Agent selbst.

Befehle im Eingabefeld (mit `/` beginnen, ein Vorschlag erscheint):

- Coding-Agent-Fenster: `/cls` und `/clear` (Fenster archivieren), `/new` (neuer Agent-Lauf), `/cancel` (Lauf abbrechen), `/diff` (Änderungen ansehen).
- LLM-Chat-Fenster: `/cls` und `/clear` (Fenster archivieren), `/new` (neue Unterhaltung), `/note` (als Notiz speichern), `/export` (Verlauf exportieren).
- Terminal-Fenster: `/clear` (leeren), `/reconnect` (neu verbinden).

**Abbrechen** (oder `/cancel`) stoppt einen laufenden Lauf; er steht danach als «Abgebrochen». Meldet sich der Agent länger als zwei Minuten nicht, erscheint im Lauf der Hinweis «Keine Rückmeldung vom Agenten seit … s» mit **Stopp** und **Stopp & fortsetzen**: Das zweite stoppt den Lauf und legt eine Fortsetzung («Mach dort weiter, wo du stehen geblieben bist.») ins Eingabefeld, die du nur noch absendest.

## Dateiaustausch und Bilder

Über **Datei hochladen** im ⋯-Menü oder über **Austauschdateien · Entwicklungsverlauf** legst du Dateien in ein eigenes Austauschverzeichnis auf dem Host des Projekts, ausserhalb des Projektordners (es wird nicht von Git erfasst). Die Seitenleiste zeigt das Ziel, die Liste der Dateien mit ihrem Pfad (**Kopieren** übernimmt den Pfad für den Agent) und **Löschen**. Der Speicher pro Projekt ist durch die Upload-Quote begrenzt. Bilder (PNG, JPEG, WebP, GIF; höchstens 4 MB, HEIC wird nicht unterstützt) lassen sich direkt an eine Nachricht anhängen, höchstens vier pro Nachricht; kann das Modell keine Bilder sehen, bleibt die Datei trotzdem im Austauschverzeichnis. Die Seitenleiste enthält ausserdem den **Entwicklungsverlauf** des Projekts.

## Sichere Arbeitskopien und Freigaben

Jeder Agent-Lauf arbeitet in einer eigenen **Arbeitskopie** (einem Git-Worktree). Dein **Projektordner** ist dein eigener Ordner und bleibt unberührt, bis du die Änderungen übernimmst. Unter **Änderungen ansehen** siehst du vorher, was der Agent geändert hat.

Ein fertiger Lauf mit Änderungen zeigt «Noch nicht übernommen» mit zwei Aktionen:

- **In Projektordner übernehmen** lädt zuerst eine Vorschau (Diff, Zahl der Commits, Zielordner und Branch). Erst der zweite Klick auf **In Projektordner übernehmen** schreibt die Änderungen lokal in den Projektordner; dabei erfolgt kein Push. Danach zeigt der Lauf «Übernommen», und **Rückgängig** macht die Übernahme wieder rückgängig. Haben du und der Agent dieselben Stellen geändert, bricht ARIA ab und verändert nichts.
- **Änderungen verwerfen** setzt die Arbeitskopie nach einer Rückfrage zurück; der Lauf steht danach als «Verworfen».

Bevor ein **neuer** Lauf startet, prüft ARIA den Projektordner. Hat er Änderungen, die noch nicht committet sind, sieht der Agent sie nicht, weil er in einer Kopie vom letzten Commit arbeitet. Dann fragt ARIA vor dem Start (dein Text bleibt im Eingabefeld): **Stand sichern und starten** legt eine private Kopie deiner ungesicherten Änderungen an (dein Zweig und deine Dateien bleiben unverändert, nichts wird gepusht), und der Agent startet von dieser Kopie. **Trotzdem starten** beginnt vom letzten Commit. Bei sehr vielen oder sehr grossen neuen Dateien ist das Sichern nicht möglich. Committe sie oder nimm sie in die `.gitignore` auf. Zum Übernehmen musst du deine eigenen Änderungen danach selbst committen. Lässt sich der Ordner nicht prüfen, startet der Lauf trotzdem und zeigt eine kleine Warnung. Beim Fortsetzen eines Laufs gibt es diese Frage nicht.

Die **Autonomie** wird pro Agent gewählt, und jede Stufe schliesst die tieferen ein:

- **L0**: Jede Aktion fragt nach.
- **L1**: Lesen in der Arbeitskopie ist erlaubt, alles andere fragt nach.
- **L2**: zusätzlich Dateien in der Arbeitskopie ändern, ohne zu fragen.
- **L3**: zusätzlich Befehle ohne Rückfrage ausführen. Diese Stufe läuft **abgeschirmt** (bubblewrap auf dem Host): Der Agent liest das System, schreibt aber nur die Arbeitskopie, seine eigenen Agent-Dateien und die in den Agent-Einstellungen eingetragenen zusätzlichen Pfade; SSH-Schlüssel und Cloud-Zugangsdaten sind unsichtbar. Fehlt bubblewrap auf dem Host, startet L3 nicht, bis du es installierst oder die Abschirmung für diesen Agent bewusst ausschaltest (dann läuft L3 **nicht abgeschirmt**, mit den Rechten deines Benutzers). Kann der Host nicht abschirmen (bubblewrap fehlt oder darf nicht starten, zum Beispiel auf Ubuntu 24.04), fragt dich ARIA beim Start einmal im Browser, ob dieser Agent ohne Abschirmung laufen soll, und zeigt die Anleitung zum Nachrüsten; jeder Lauf nennt «nicht abgeschirmt», und du kannst es in den Projekt-Einstellungen zurückstellen.

Es gilt die Stufe, auf die der Agent gerade gestellt ist, auch für Folgeaufträge. ARIAs harte Sicherheitsregeln und die Bestätigung gelten auf jeder Stufe. Wenn eine Aktion nicht gedeckt ist, erscheint **Freigabe nötig** direkt bei der Eingabe mit **Einmal erlauben**, **Ablehnen** und unter ⋯ **Für diesen Lauf**; das ⓘ erklärt, warum gefragt wird. **Setzt fort** kennzeichnet die Fortsetzung eines bestehenden Laufs.

Endete ein Lauf durch einen Neustart von ARIA (zum Beispiel ein Update), nennt er den Grund; mit **Fortsetzen** machst du dort weiter. Schlägt ein Lauf fehl, zeigt ARIA die Begründung des Agents.

### Ungesendeter Text bleibt erhalten

Wenn du in einem Fenster den Coding-Agent, das Projekt oder den Fenstertyp umstellst, lädt die Seite neu. Was du bereits ins Eingabefeld geschrieben, aber noch nicht gesendet hast, merkt sich der Browser pro Fenster und stellt es danach wieder her. Der Text bleibt nur in diesem Browser-Tab (nicht auf anderen Geräten) und verschwindet, sobald du sendest oder das Feld leerst. Angehängte Dateien kommen nicht mit zurück.

### Bilder ansehen, Anhänge und Lesemodus

- **Bilder vergrössern:** Ein Klick auf ein Bild (im gesendeten Prompt oder als Kachel unter dem Eingabefeld) öffnet es gross. Ein Klick, das ×, oder Esc schliesst es.
- **Anhänge nach dem Senden:** Die Kacheln verschwinden, sobald der Prompt gesendet ist. Läuft gerade ein Lauf, nimmt die Warteschlange nur Text: Mit Anhang sendest du erst, wenn der Lauf fertig ist; ARIA sagt es dir.
- **Weitermachen nach «Fertig»:** Hast du nicht selbst «Neuer Lauf» gewählt, stellt sich das Eingabefeld nach dem Ende eines Laufs auf «Setzt fort» um.
- **Lesemodus (nur iPhone):** Im Menü «⋯» neben dem Arbeitsbereich schaltest du ihn ein. Kopfzeile, Projektzeile, Fensterkopf und Eingabefeld treten zurück, der Text des Laufs bekommt den ganzen Bildschirm. Oben bleibt eine schmale Leiste mit dem Laufstatus, «↓» (ans Ende) und «Schreiben» (zurück). Der Modus wird nie gemerkt: Neuladen bringt dich immer zurück in die normale Ansicht. Eine offene Freigabe bleibt sichtbar.
- **Fensterbreite auf dem iPad:** Bei zwei Fenstern nebeneinander ziehst du den Strich zwischen den Fenstern mit dem Finger nach links oder rechts (Hoch- und Querformat). Die Breite merkt sich das Gerät; das gespeicherte Layout bleibt unverändert.
- **Leere Antwort und Kosten:** Beendet der Agent einen Durchgang ohne ein einziges Zeichen, zeigt ARIA das als Fehler ("Der Agent hat nicht geantwortet") und nicht als "Fertig"; dein Prompt steht wieder im Eingabefeld. Der Dollarbetrag am Lauf ist ein Wert nach API-Listenpreisen (Schätzung), nicht das, was dein Abo kostet.

### Neuer Lauf mit Übergabe (lange Läufe)

Je länger ein Lauf wird, desto teurer wird jeder weitere Schritt, weil der Agent jedes Mal den ganzen Verlauf neu liest. Kostet ein Durchgang mindestens so viel wie in den Coding-Agent-Einstellungen unter «Neuen Lauf vorschlagen ab (US$ pro Durchgang)» eingestellt (Standard 1 $, 0 schaltet es aus), schlägt ARIA einen neuen Lauf vor. Du kannst ihn auch jederzeit im Menü ⋯ eines beendeten Laufs wählen: **Neuer Lauf mit Übergabe**.

Du findest den Knopf **Übergabe** in der Zeile unter dem Lauf (neben «Fortsetzen» und «Archivieren»). Er geht nach jedem Ende des Laufs: Fertig, Übernommen, Fehler (zum Beispiel Zeitlimit) und Unterbrochen. Auch ein Lauf, der mit einem Fehler endete, lässt sich fortsetzen oder per Übergabe weiterführen. Die Zeit, in der der Agent auf deine Freigabe wartet, zählt nicht zum Gesamt-Zeitlimit.

1. ARIA bittet **denselben Agent** um eine kurze Übergabe (Ziel, Stand, Entscheidungen, offene Punkte, wichtige Dateien). Das ist ein normaler, sichtbarer Durchgang und kostet wenig, solange der Verlauf noch im Zwischenspeicher liegt.
2. Unter der Antwort erscheint **Mit dieser Übergabe neu starten**. Der Text landet im Eingabefeld, du kannst ihn ändern.
3. Mit **Senden** beginnt ein **frischer Lauf** mit frischem Gespräch, aber mit den Dateien des alten Laufs (nicht mit dem Stand deines Projektordners). Nicht gesicherte Arbeit des alten Laufs wird dafür zuerst als Commit gesichert. Dein Projektordner und dein Zweig bleiben unverändert.

## Terminal

Ein Terminal-Fenster öffnet eine direkte Shell über die Verbindung des Projekts. Die Befehle gibst du selbst ein; ARIA zeichnet sie nicht auf (das ⓘ neben «Direktes Terminal» sagt es noch einmal). Eine Tastenleiste (Esc, Tab, Ctrl, Pfeile, `|`, `~`, `/`) hilft bei Touch-Bedienung. Das ⋯ im Fensterkopf («Terminal-Aktionen») bietet **Leeren**, **Neu verbinden** und **Terminal beenden**. Bricht die Verbindung ab, erscheint im Terminal **Neu verbinden**.

## Benachrichtigungen und Ton

Im ⋯-Menü schaltest du **Benachrichtigungen** und **Ton** pro Browser ein oder aus. Endet ein Lauf oder braucht er eine Freigabe, während der Tab im Hintergrund ist oder ein anderes Fenster aktiv ist, zeigt der Tab-Titel «● Freigabe nötig» bzw. «✓ Fertig», und bei eingeschalteter Benachrichtigung erscheint zusätzlich eine Browser-Benachrichtigung.

## Archiv und Notizen

`/cls` und `/clear` archivieren die offenen Agent-Läufe, **Ältere archivieren** nur die älteren; die Seite lädt danach neu, und ein Hinweis erlaubt, das Archivieren rückgängig zu machen. Fertige Läufe werden zusätzlich nach einer einstellbaren Zahl von Tagen archiviert (Standard 7; 0 schaltet es aus) und nie automatisch gelöscht. Im **Laufarchiv** stellst du Läufe wieder her oder löschst sie endgültig.

**Lauf als Notiz speichern** (im Menü neben der Eingabe und im ⋯ eines fertigen Laufs) legt Aufgabe und Ergebnis als Notiz im Ordner `Vibe-Lab/<Monat>` ab. Im LLM-Chat-Fenster speichert derselbe Menüpunkt den Chat dieses Fensters.

## Handy und iPad

Auf dem **iPhone** zeigt Vibe:Lab ein Fenster; ein einziges **⋯** oben öffnet das Menü des aktiven Fensters (Projekt und Typ, Workspace-Aktionen). Die Zahl der archivierten Läufe steht im Menü neben der Eingabe. Auf dem **iPad** sind höchstens zwei Fenster gleichzeitig sichtbar (das aktive und sein Nachbar; ein laufender Auftrag oder eine Freigabe holt sein Fenster nach vorn). Das gespeicherte Layout bleibt dabei unverändert, das Layout-Menü bietet 1 oder 2 Fenster an. Bedienelemente haben auf Handy und iPad mindestens 44 Pixel Tippfläche.

## Technik und Fehlersuche

Uploads und Läufe bleiben beim Agent gespeichert. Vibe:Lab synchronisiert laufende Zustände zwischen geöffneten Geräten. Ist ein Host nicht erreichbar, bleibt der Verlauf erhalten; prüfe die Verbindung und nutze **Erneut versuchen**.

Wenn ein Lauf hängt → **Technische Details** (im ⋯ des Laufs) → **Kopieren**. Die Angaben enthalten den Laufzustand und bei Claude-Läufen auch den Grund, warum die Verbindung endete, aber keine geheimen Zugangsdaten.
