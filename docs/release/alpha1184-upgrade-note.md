# Alpha1184 upgrade notes

Upgrading from the public `0.1.0-alpha1007` (or older public builds `604`, `982`, `983`). The upgrade harness `scripts/e2e/upgrade_604.sh` passed from 604, 982 and 1007 (evidence in `test-results/e2e-upgrade/`).

1. Create a fresh configuration backup and keep a copy of the data and Qdrant volumes.
2. Replace the image with `fischermanch/aria:0.1.0-alpha.1184` (or run `aria-updater`).
3. Hard-refresh the browser once (new `shell.css`/`shell.js` device layers).

What changes on disk:

- **Chat history** moves to SQLite on first start; existing JSON history is migrated losslessly (archiving default: 90 days).
- **Vibe:Lab** creates its own SQLite store on first use; nothing existing is rewritten.
- **Documents** get their manifest backfilled; **memories** in Qdrant are untouched.
- **API channel:** new installations ship with it off. An existing `config.yaml` keeps its value; if `channels.api.enabled` is `true` and no token is set, ARIA creates one at start (shown once under Settings → Security & access → API access). Set `enabled: false` if you do not use it.
- **Legacy learning data** stays in its Qdrant collections until you opt in to the cleanup.

Manual steps: stop and remove old SearXNG and Valkey containers yourself (ARIA no longer uses them).

After upgrading check: `/stats`, one chat with history, `/memories`, `/vibelab` (administrators).
