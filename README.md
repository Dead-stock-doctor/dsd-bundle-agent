<!-- repo-header -->
# dsd-bundle-agent

Part of Dead Stock Doctor: the whole system, its docs and how to run it are in [dead-stock-doctor/dsd-platform](https://github.com/dead-stock-doctor/dsd-platform).

**In short:**

- LLM agent that proposes bundles (kits) to move at-risk stock with faster sellers.
- Reads matching lessons from memory and cites them in its rationale.
- Falls back to rules when no Azure OpenAI deployment is configured.
- Proposes only; guardrails decide.
- Owner: team-ai.

- **Owner:** Person C, team `@dead-stock-doctor/team-ai`
- **Port:** 8202
- **Image:** `ghcr.io/dead-stock-doctor/dsd-bundle-agent:<git sha>` (and `:main`)

## Endpoints

- `POST /a2a/tasks`
- `GET /health`

## Run

```sh
docker build -t dsd-bundle-agent . && docker run --env-file .env -p 8202:8202 dsd-bundle-agent
# or the whole system: see dsd-platform (make clone-all && make up)
```

## Test

```sh
uv sync
uv run ruff check .
uv run pytest -q
```

<!-- /repo-header -->

# bundle_agent

Bundle & Recipe agent (LLM): proposes a 2–4 item meal kit around the at-risk batch.

- **Owner:** C
- **Port:** 8202

## Endpoints

- `GET /health`
- `POST /a2a/tasks` — `AgentTask` → `Proposal` (`action="bundle"`), or **204**.

## How it works

- `AzureChatOpenAI` (`AZURE_OPENAI_CHAT_MINI`, temperature 0.2) → `BundleDraft {items, bundle_price, name, rationale, lessons_used}`,
  Langfuse-traced (v2 or v3 handler) with `metadata.run_id`.
- Cites only the lessons the model says it followed, and only those it was given.
- 204 unless the items are 2–4 distinct in-stock SKUs including the batch SKU.
- Price split: `price = bundle_price × list_price / Σ item list prices` (batch `list_price` + the others' shelf prices),
  raised to `limits.floor_price` (and `bundle_price` with it); 204 if `discount = 1 − price / list_price > max_cut`.
  A kit is never priced above the sum of its items.
- `expected_recovery = price × min(units, BUNDLE_UNITS_GUESS=10)`, `confidence = 0.5`.
- Model failure, 15 s timeout or Azure not configured → canned kit from `app/fallback.py` (category pairings,
  85 % of list), same pricing rules, `confidence = 0.3`.

## Run

```bash
cd services/bundle_agent && uv run pytest     # the real-model test runs only with AZURE_OPENAI_API_KEY set
uv run uvicorn app.main:app --reload --port 8202
```
