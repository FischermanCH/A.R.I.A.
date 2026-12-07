# Releases and Upgrades

Aktuelle Public Alpha: `0.1.0-alpha1007`. Wer von `0.1.0-alpha604` kommt, erstellt vor dem Image-Wechsel ein Backup unter `/config/backup` und liest die Upgrade-Hinweise in `CHANGELOG.de.md`.

ARIA hat drei Update-Wege. Diese sollten sauber getrennt bleiben.

## 1. Managed Installs mit `aria-setup`

Das ist der bevorzugte Public-Pfad.

Typische Befehle:

```bash
cd /opt/aria/aria
./aria-stack.sh update
./aria-stack.sh health
./aria-stack.sh logs
```

Der normale `aria-stack.sh update` erzeugt nur `aria` neu. Qdrant und alle Volumes bleiben unangetastet.
Sobald ARIA danach wieder gesund ist, entfernen managed/interne Helper dangling Docker-Image-Layer und alte ungenutzte ARIA-Docker-Images. Container, Volumes, Sidecars und getaggte fremde Images werden nicht bereinigt.

ARIA kann auf `/stats` im Prüfblock «Laufzeit & Dienste» ein Third-party-Sidecar-Inventar anzeigen, wenn die Runtime Docker-Container-Metadaten sehen darf. Wenn die Runtime Docker nicht sieht, ist das nur informativ; normale Updates lassen Sidecars trotzdem unverändert.

Wenn ein Release das Stack-Layout selbst ändert:

```bash
aria-setup upgrade --install-dir /opt/aria/aria
```

`update-all` oder `repair` nur verwenden, wenn Release Notes oder Recovery-Hinweise es explizit verlangen.

Nach einem bewussten Sidecar-/Full-Stack-Update kurz prüfen:

1. `/health` und der Prüfblock «Laufzeit & Dienste» auf `/stats`
2. `Memory / Qdrant` plus eine Memory- oder Notes-gestützte Chatfrage
3. Provider-/Web-Tooling-Bereitschaft, falls Webantworten aktiviert sind
4. `/updates`, damit der kontrollierte Update-Pfad weiter erreichbar ist

Die Seite `/updates` (Menü Hilfe → Updates) zeigt auf jeder Installation die installierte Version, die neueste öffentliche Version und die Release Notes. Auf Managed Installs mit aktivem `aria-updater`-Helper startet ein Admin dort mit «Update starten» das kontrollierte Update; Helper-Status, aktueller Schritt und «Update-Log» stehen auf derselben Seite, und die Seite verbindet sich nach dem Neustart automatisch wieder. Alternativ kann ein Admin das Update im Chat anfordern; es wird vor dem Start bestätigt. Freie Docker- oder Portainer-Setups bleiben manuell.

## 2. Manuelle Public-Docker-Compose-Installs

Normales Update:

```bash
docker compose -f docker-compose.public.yml pull aria
docker compose -f docker-compose.public.yml up -d --no-deps --force-recreate aria
```

Regeln:

- dasselbe Compose-File behalten
- denselben Compose-Projektnamen behalten
- dieselben Volumes behalten
- Host-seitige Docker-Kommandos nutzen, ausser der Stack enthält bewusst den Managed Helper

## 3. Interne lokale TAR-Builds

Dieser Pfad ist für interne Alpha-Tests:

- `aria-pull`
- `docker/update-local-aria.sh`
- `docker/portainer-stack.alpha3.local.yml`
- lokales Image `aria:alpha-local`

## Host-seitiger Upgrade-Helper

`docker/aria-host-update.sh` kann Compose-basierte ARIA-Stacks erkennen und aktualisieren.

Wichtige Befehle:

- `docker/aria-host-update.sh detect`
- `docker/aria-host-update.sh update --project <name> --dry-run`
- `docker/aria-host-update.sh update --project <name>`
- `docker/aria-host-update.sh update --project <name> --target-image fischermanch/aria:<version>`

Sicherheitsverhalten:

- erzeugt nur den ausgewählten `aria` Service neu
- lässt Qdrant und alle Volumes unangetastet
- aktualisiert Managed-Helper-Dateien aus dem Ziel-Image vor dem ARIA-Recreate
- prüft den geplanten Host-Port vor dem ARIA-Recreate
- bereinigt dangling Layer und alte ungenutzte ARIA-Images erst nach erfolgreichem Healthcheck
- bricht sicher ab, wenn ein anderer Prozess oder Container diesen Port belegt

## Schnelle Checks

- `aria --version`
- `aria version-check`
- `/stats` Starttest (Prüfblock «Startprüfung»)
- `/updates` Helper-Status bei Managed Installs
- harter Browser-Reload nach grösseren UI-/CSS-Updates

Referenzen:

- [`CHANGELOG.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/CHANGELOG.md)
- [`docs/release/versioning.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/docs/release/versioning.md)
- [`docs/setup/setup-overview.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/docs/setup/setup-overview.md)
