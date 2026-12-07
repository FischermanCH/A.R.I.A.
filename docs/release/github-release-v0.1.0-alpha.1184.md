# ARIA 0.1.0-alpha1184

This is the first public release since Alpha1007. It bundles the internal builds Alpha1008 to Alpha1184.

## Highlights

- **Vibe:Lab** (administrators): named workspaces with their own window layout; each window is an LLM chat, a coding agent (Codex or Claude Code, run over SSH in an isolated working copy) or a terminal. A project (folder + host) is defined once and any number of coding agents attach to it, each with its own autonomy level, model and effort.
- **Safe agent runs:** sandboxed L3 (bubblewrap) with a clear fallback when a host cannot sandbox, an approval gate for write actions, credentials masked in exports and diagnostics, a monthly cost budget, and an honest "API value" estimate (not what a subscription costs).
- **Hand over between agents:** start a new run with a handover (Codex to Claude and back keeps the work), apply the result to the project folder with undo, resume runs after errors, keep unsent text, send and enlarge pictures.
- **Chat management:** SQLite as authoritative store with lossless migration, chat switcher, search, folders, archiving (90-day retention), round-level actions with undo.
- **Themes and layout:** header toolbar in the top bar, frame themes (Fischerman terminal, Steampunk lab), the new "Warp Core" theme with colour and intensity settings, your own appearance on top of the older themes, device layers for phone, tablet and desktop (draggable window divider on iPad, reading mode on iPhone).
- **API access page:** token for programs and scripts under Settings → Security & access → API access.

## Security

- **The API channel (`/v1/chat/completions`) is off on new installations.** Switch it on in `config.yaml` (`channels.api.enabled: true`); ARIA then creates a token itself on first start, shows it once and compares it in constant time. Existing installations keep their own setting, so check `config.yaml` and set a token or switch the channel off.
- Every Vibe:Lab action that executes something is administrator-only; the terminal WebSocket checks the origin.
- Secret redaction in run exports and technical details.

## Known limitations

- ALPHA software: expect rough edges, back up before upgrading.
- Vibe:Lab needs reachable SSH hosts with the coding-agent CLI installed and logged in; administrator-only.
- Release items shipped **untested**: the AppArmor guide for the L3 sandbox on Ubuntu 24.04, and the cleanup of a duplicated "coding agent ended" error text (reproduced twice, fix not re-verified live).
- The Codex price table behind the "API value" estimate is not verified against current list prices.
- After an expired approval a run may keep showing "Waiting for you" until reloaded.
- A fresh installation on a clean host is not part of the evidence for this candidate; upgrades were tested from 604, 982 and 1007.

## Upgrade

Back up the ARIA config and data mounts, the Qdrant volume and export a configuration backup, then replace the image with `fischermanch/aria:0.1.0-alpha.1184`. See `alpha1184-upgrade-note.md`.

The immutable image tag is `fischermanch/aria:0.1.0-alpha.1184`; moving `alpha` and `latest` tags are updated only after explicit release approval.
