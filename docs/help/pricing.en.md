# ARIA Help: Pricing and USD Costs

Updated: 2026-11-17

## Goal

ARIA should show how much LLM and embedding usage costs. This includes visible chat answers and internal agentic calls such as routing, guardrail decisions, RSS summaries, native web searches, recipe suggestions, and RAG/memory embeddings.

ARIA only calculates costs when it knows the price for a model. Unknown models are not guessed; they are shown as unpriced in `/stats`.

Important: these figures are local usage estimates, not a provider invoice. Token and cost archives follow their own limited retention; native traces keep seven days by default. Old runtime data is cleaned up automatically at start-up and during maintenance. Personal memories, documents, notes and recipes are never swept.

## Data source

The primary source is the LiteLLM GitHub pricing list:

- ARIA syncs `model_prices_and_context_window.json` from the LiteLLM repository
- ARIA does **not** import or install the LiteLLM Python package for this
- the last good copy is cached locally under `pricing.litellm_cache_file`
- at start-up the cache is only renewed when it is older than `pricing.refresh_interval_days` (default 7); "Refresh prices" on `/stats` always renews it; merely opening `/stats` never fetches the price list
- if GitHub is unavailable, ARIA keeps using the last good local copy
- if no copy exists yet, ARIA uses a small bundled emergency seed

A LiteLLM proxy can still be used as a normal LLM provider. Pricing is separate from that.

## Manual overrides

Own deployments, provider aliases, or contract prices can be maintained in the pricing admin UI under `/stats`.

Important fields in `config/config.yaml`:

- `pricing.enabled`
- `pricing.currency`
- `pricing.litellm_cache_file`
- `pricing.refresh_interval_days`
- `pricing.model_aliases.<logged-model-name>`
- `pricing.chat_models.<model>`
- `pricing.embedding_models.<model>`

Manual prices should be marked with `source_name: Manual` or `notes: source=manual` when they should keep precedence during refresh.

Example alias:

```yaml
pricing:
  model_aliases:
    openai/embed-small: openai/text-embedding-3-small
    embed-small: openai/text-embedding-3-small
```

## Calculation

Chat:

- Input cost: `prompt_tokens * input_per_million / 1_000_000`
- Output cost: `completion_tokens * output_per_million / 1_000_000`

Embeddings:

- Input cost: `embedding_tokens * input_per_million / 1_000_000`

`total_cost_usd` is the sum of the known parts. If no price is found, that component stays `null` and the model appears as unpriced in coverage.

## Visibility in `/stats`

`/stats` answers four questions: Is ARIA healthy? What does it cost? What is ARIA doing? How full is storage? The cost block shows today, 7 days and this month (recorded and estimated afterwards), the 30-day daily chart, costs by model and the largest cost drivers. The pricing status shows coverage for chat and embedding models, unpriced models and tokens, and unpriced web searches. Pricing sources, cache status, the refresh button and the manual alias/price overrides are in the **Pricing admin** under "Technical details". Only configured or actually used models are listed there (at most 20 rows).

If older token rows can later be priced through new prices or aliases, the estimated total can be higher than the originally logged total.

## Cost chip and monthly limit

The "API month" chip in the header shows the API cost of the current calendar month from ARIA's own usage log (administrators only). Under Settings → Models → **Costs & limit** you can see it per model and set one shared monthly limit: the chip turns amber from 80 % and red from 95 %. The limit does not block any calls. The balance left with the provider cannot be queried via API and is not estimated. In Vibe:Lab the header shows the coding agent's quota instead of the cost chip.

## Coding agents

With a subscription login, coding agents (Codex, Claude Code) report their quota instead of dollars. In Vibe:Lab a chip shows what is left; `/stats` lists the runs with estimated costs as an API equivalent. This is not an invoice; runs without a cost figure show "unknown" rather than $0.

## Maintenance workflow

1. Open `/stats` (refreshing, aliases and manual prices are only available in **Extended view**).
2. Run **Refresh prices**.
3. Check coverage.
4. Add aliases for provider/proxy model names.
5. Add manual prices for special contracts.
6. Run a small prompt and check whether chat details show tokens and USD.

## Common problems

- `0 tokens` although an LLM was clearly used: metering bug in that action path.
- `n/a` or unpriced: model name is unknown or an alias is missing.
- Refresh takes very long: check GitHub/LiteLLM source reachability; ARIA should fall back to cache/seed and not wait forever.
