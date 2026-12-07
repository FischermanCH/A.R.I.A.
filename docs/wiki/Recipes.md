# Recipes

Recipes are ARIA's visible automation model. Legacy Skills remain only as compatibility bridges.

A recipe is a curated JSON manifest with:

- a description, an optional schedule and a category (ARIA decides whether a recipe fits a request from its description and the enabled recipes, not through fixed trigger words)
- connection references
- ordered steps
- optional LLM transforms
- guardrail and confirmation behavior

## Capability families

- SSH
- SFTP
- SMB
- RSS
- Discord
- Webhook
- HTTP API
- SMTP / IMAP
- MQTT
- Google Calendar (read)
- chat output (`chat_send`, no configuration needed)
- LLM transform steps

## How recipes relate to Agentic Actions

Recipes are explicit, reviewable workflows. Agentic Action Flow is the runtime architecture around them:

1. enrich context
2. build or select a bounded draft
3. apply policy/guardrails
4. execute or ask/block

Recipes can therefore stay controlled while still benefiting from LLM understanding.

## Recurring workflows

Repeated comparable actions can be offered as an inactive recipe draft. A user can also explicitly preserve a workflow through `recipe_remember`. Neither path bypasses review: a recipe is stored only after a deliberate user action and remains subject to the existing guardrails and confirmations.

The former start/stop chat learning mode has been removed. Those command-like messages are now handled as ordinary chat messages.

A recipe draft never becomes active on its own: it stays inactive until you review and enable it under "My recipes".

## Binding steps to a connection kind

A step can be bound to a connection kind instead of a fixed connection (`connection_kind`, for example `ssh`, with `binding=all` for every matching connection or `binding=one` for exactly one; at most 20 targets). The confirmation lists the resolved targets before anything runs.

## Managing recipes

You manage recipes under Recipes: "My recipes", "Start" (wizard, import, templates) and "Core / System". Recipes can be duplicated (the copy is always inactive), exported as JSON and imported. Editing, importing and enabling require Extended view; in user mode recipes are read-only.

## Samples

Bundled samples are templates. Adjust refs, hosts, URLs, Discord targets, and guardrails for your environment.

Three adaptive, read-only SSH samples ship with ARIA (uptime, disk usage, update check). They run on all configured SSH hosts. Import them under Recipes → Start → "Import template".

Useful references:

- [`samples/recipes/`](https://github.com/FischermanCH/A.R.I.A./tree/main/samples/recipes)
- [`docs/product/feature-list.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/docs/product/feature-list.md)
