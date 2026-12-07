# Quick Start

ARIA is designed to get from container to usable web UI quickly.

## Recommended path

1. install with `aria-setup` or a deliberate Docker Compose setup
2. open the web UI
3. create the first bootstrap user
4. configure chat LLM and embeddings under Settings → "Tune intelligence" (if these pages are missing, switch on "Extended view" in the account menu)
5. open `/stats` and check that ARIA is healthy (startup check), that costs and prices look right (price administration under "Technical details") and that the model gateway is set up correctly
6. create first connections under `/connections/types` (needs "Extended view")
7. test a simple prompt
8. open `/help?doc=chat`, `/help?doc=navigation`, and `/help?doc=agentic` if you want to understand queueing, menus, confirmations, and details

## Useful first prompts

- `is my dns server ok`
- `check whether my servers still have enough free disk space`
- `check whether the api is reachable`
- `summarize the latest it-security news`

## First daily-use areas

- `/notes` for Markdown notes
- `/memories` for the graphical Memory browser and `/memories/import` for document imports
- `/connections/types` for external systems
- `/recipes` for the recipe hub and `/recipes/mine` for saved recipes
- [Open LLM diagnostics](/config/llm/debug) for redacted model calls, durations and errors of the LLM gateway

## Deployment notes

- LAN/VPN is recommended
- direct public internet exposure is not recommended for the alpha
- managed installs should use the update helper instead of manually replacing random containers
- keep volumes and compose project names stable

References:

- [`README.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/README.md)
- [`docs/setup/setup-overview.md`](https://github.com/FischermanCH/A.R.I.A./blob/main/docs/setup/setup-overview.md)
