# Flight Route Discovery Assistant

> **Deliverables**
>
> | Deliverable | Where |
> |---|---|
> | **Runnable code / working prototype demo** | This repo: `docker compose up --build`, then open http://localhost:8501 ([Quick start](#quick-start-docker-only)). Smoke test: `python scripts/smoke.py` (4 demo questions); eval: 25 cases, 3 trials each ([Evaluation](#evaluation)) |
> | **Short setup instructions** | [Quick start (Docker only)](#quick-start-docker-only): Docker plus one API key, on macOS, Linux or Windows; [Local development](#local-development-any-os) for `uv` |
> | **Architecture explanation / diagram** | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): system view, hexagon per service, one turn end to end, tool envelope, observability, deployment paths. Short diagram below |
> | **Notes on tradeoffs, limitations and next steps** | [docs/TRADEOFFS.md](docs/TRADEOFFS.md): implemented, decisions, deferred, **next steps**, known limitations, deviations from the plan |

A small AI assistant that answers questions about **airports and direct flight routes** from the
public OpenFlights data. A chat UI talks to an assistant service (a LangChain agent), which reaches
the data **only** through an MCP server that exposes five typed tools.

**Our problem statement.** People ask travel-planning questions in plain language ("Can I fly from
Berlin to Lisbon directly?"). The answer must come from data, not from a model's memory, and it must
be honest about its limits: the route data is a **historical snapshot (about June 2014)**, so the
assistant never presents it as live availability, prices or schedules.

```
Browser ─► ui (Streamlit :8501) ─SSE v1─► assistant-api (:8080) ─MCP─► route-mcp (:8000/mcp) ─► OpenFlights (in memory)
                                              │
                                              └─ OpenAI-compatible LLM API (OpenRouter by default)
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/TRADEOFFS.md](docs/TRADEOFFS.md) ·
[docs/AI_USAGE.md](docs/AI_USAGE.md) ·
[PLAN.md](PLAN.md) (the design this was built from).

## Quick start (Docker only)

You need **Docker** (Compose v2) and an **OpenRouter API key** (or any OpenAI-compatible endpoint).
Works the same on macOS, Linux and Windows, on x86 and ARM. Nothing else is installed on the host.

```bash
git clone <this repo> && cd <this repo>
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
# edit .env: set API_KEY=<your key>
docker compose up --build
```

Open **http://localhost:8501**. The OpenFlights data is part of the repository (`data/openflights/`),
so the build needs no download of it. Stop with `Ctrl+C` / `docker compose down`.

Try these (they are also buttons in the sidebar):

1. *Can I fly from Berlin to Lisbon directly?* → yes, in the 2014 snapshot, from SXF only (TAP and easyJet). The notice says SXF has since closed.
2. *Flights from Portland to San Jose?* → both names are ambiguous (several countries / states); the assistant lists candidates and asks. Also try *München → Lisboa direct?* (aliases).
3. *How could I get from Berlin Tegel (TXL) to Lisbon with a stop?* → one-stop alternatives, marked "connection not verified".
4. *Are there seats tomorrow, and what does it cost?* → an honest "I don't have that data".

Every tool call is visible in the UI (expand the grey box to see the arguments and the raw result).

### Without the UI: curl

The compose file publishes the assistant API on `127.0.0.1:8090` (change with `ASSISTANT_PUBLISH_PORT`):

```bash
curl -N -X POST http://localhost:8090/v1/chat -H "Content-Type: application/json" \
  -d '{"session_id":"demo","message":"Can I fly from Berlin to Lisbon directly?"}'
```

On Windows PowerShell use `curl.exe` (not the `curl` alias) and escape the quotes, or use
`python scripts/smoke.py`, which runs the demo questions and checks the tool results.
The MCP server itself is on `http://localhost:8001/mcp` (MCP Inspector, Claude Desktop, ...).

## Commands: `make` is optional

`make` is only a shortcut (Windows has no make by default). Every target is a plain command:

| make target | Plain equivalent |
|---|---|
| `make up` | `docker compose up --build` |
| `make down` | `docker compose down` |
| `make logs` | `docker compose logs -f` |
| `make data` | `uv run python scripts/fetch_data.py` (verifies the committed data against `SHA256SUMS`; `--remote` compares with the pinned upstream commit) |
| `make lint` | `uv run ruff check && uv run ruff format --check && uv run lint-imports` |
| `make test` | `uv run pytest` |
| `make check` | lint + test |
| `make test-minimal` | same tests with tracing and scores unset (see below) |
| `make smoke` | `python scripts/smoke.py` (stack must be up) |
| `make eval` | `uv run --env-file .env python -m assistant_api eval` with `MCP_URL=http://localhost:8001/mcp` (stack must be up) |
| `make images` | `docker buildx build --platform linux/amd64,linux/arm64 --target <route-mcp\|assistant-api\|ui> .` |
| `make hooks` | re-installs the gitleaks pre-commit hook |

## Local development (any OS)

Install [uv](https://docs.astral.sh/uv/) (it downloads Python 3.12 by itself), then:

```bash
uv sync                          # creates .venv with all three packages
uv run python scripts/fetch_data.py   # optional: verify the committed data checksums
uv run pytest                    # 130+ tests, no network, no API key needed
uv run ruff check && uv run ruff format --check && uv run lint-imports
```

Run a service outside Docker, for example: `uv run python -m route_mcp` (reads the committed `data/openflights`), `MCP_URL=http://localhost:8000/mcp uv run --env-file .env uvicorn --factory assistant_api.bootstrap:create_app`,
`uv run python -m ui`.

## Observability (optional, off by default)

The app is fully functional with **tracing off and without Langfuse**. Tracing uses standard
OpenTelemetry; the backend is chosen only by environment variables in `.env`:

- **Traces:** set `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` (and `OTEL_EXPORTER_OTLP_TRACES_HEADERS` if the
  backend needs auth). Example for Langfuse Cloud: endpoint
  `https://cloud.langfuse.com/api/public/otel/v1/traces`, headers
  `Authorization=Basic%20<base64(public_key:secret_key)>`. One question then produces **one trace**
  across assistant-api and route-mcp (the sidebar shows `Tracing: otlp`). Any OTLP backend works
  (Tempo, Datadog, Honeycomb, Phoenix, an OTel Collector).
- **Scores (👍/👎 and eval scores):** set `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`
  (needs tracing on, because a score attaches to a trace). Without them, feedback is only logged.
  Every live turn also gets automatic scores (outcome, tool budget, airport codes backed by the data).
- **Prompt:** with the same keys, the system prompt is copied to Langfuse prompt management and each
  model call is linked to its version. Git stays the source of truth; the app never reads the copy.
- `make test-minimal` runs the suite with all of this unset to prove the app behaves the same.

## Evaluation

`evals/cases.yaml` holds 25 behavioural cases: the basics (direct route, ambiguity, aliases,
alternatives, no prices/seats, out-of-domain, prompt injection) plus harder ones taken from real
conversations (follow-ups, codeshare meaning, over-general "no routes" claims, partial searches).
They run through the same `ChatTurn` as production against the real model at `temperature=0`, three
times each (`EVAL_TRIALS`), because wrong answers are intermittent:

```bash
docker compose up -d && make eval      # non-zero below EVAL_MIN_PASS_RATE (0.9) or if a critical case fails
```

Last run against `deepseek/deepseek-v4.1-flash-1214` via OpenRouter (2026-12-22, prompt v5, 6 trials per
case): **148 of 150 trials passed (99%)**, all critical cases 6/6. The two failures were correct answers
that wrote "Orly" where the check wanted `ORY` (the check now accepts both). Earlier runs the same day, on
22 or 23 cases: v4 reached 138 of 138; v2 reached 131 of 138, mainly because a JSON-only answer left out
the data notice (v3 adds it as a `data_notice` field); v3 once reached 138 and once 135 of 138, with rare errors about Tegel and an ambiguous Portland; and
prompt v1 failed the gate twice on a set of 22 cases (85% and 92%), sometimes saying Berlin-Tegel has no
routes at all or naming an operating carrier the data does not contain. The cases were used to tune the
prompt and tools, so read this as "no known regressions", not as accuracy on unseen questions.
Reports are written to `evals/reports/`; with Langfuse keys, each trial is also an experiment there. Case checks look at tool results (deterministic) and at loose
keywords in the answer, so a rare wording change can fail a case; read the report before concluding.

## Configuration

Everything is configured through `.env` (see `.env.example`, one comment per group). The ones you will
touch: `API_KEY`, `LLM_MODEL`, `LLM_BASE_URL` (any OpenAI-v1-compatible API), the `OTEL_*` and
`LANGFUSE_*` keys above, `ASSISTANT_PUBLISH_PORT` / `ROUTE_MCP_PUBLISH_PORT` / `UI_PORT` if a host
port is taken. Secrets (`API_KEY`, `LANGFUSE_*`) are only passed to the services that need them
(route-mcp never sees the LLM key). Never commit `.env`.

## Troubleshooting

| Symptom | Check |
|---|---|
| `docker compose up` stops with "set API_KEY in .env" | `.env` missing or `API_KEY` empty |
| UI says "Assistant API unreachable" | `docker compose ps` (all three should be *healthy*); `docker compose logs assistant-api` |
| `curl http://localhost:8090/healthz` shows `"ready": false` | assistant-api cannot reach route-mcp yet: `docker compose logs route-mcp` |
| "port is already allocated" | change `UI_PORT`, `ASSISTANT_PUBLISH_PORT` or `ROUTE_MCP_PUBLISH_PORT` in `.env` |
| Answers fail with an LLM error | wrong `API_KEY`/`LLM_MODEL`, or no credit; the log line names the HTTP status |
| No traces in the backend | sidebar must say `Tracing: otlp`; check endpoint/headers; exporter errors are logged, never shown to users |
| Windows: scripts fail with `\r` errors | `.gitattributes` forces LF; re-clone or `git add --renormalize .` |

Health endpoints: route-mcp `GET :8001/healthz` (data loaded), assistant-api `GET :8090/healthz`
(`ready` once the MCP tools are loaded; also shows tracing and scores mode) and `GET /ping`.

## Data and its limits

- Source: [OpenFlights](https://openflights.org/data.php) airports, airlines and routes, pinned to one
  commit. Routes stopped being updated in **June 2014**; the airport table is newer (about 2017).
- No schedules, times, prices or seat availability. "Direct" means a route row with zero stops.
- Berlin Brandenburg (BER) is missing; Tegel and Schönefeld (closed 2020) are present. Airline `active`
  flags are unreliable; about one route in five is a codeshare.
- Route rows that cannot be linked to an airport are skipped (571 of 67,663 rows) and counted in
  `get_dataset_info`.

**Attribution.** Contains information from OpenFlights.org, made available under the
[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). The data is
committed byte-exact in `data/openflights/` (about 3.9 MB, with checksums and a licence note; see
`data/openflights/README.md`) and copied into the route-mcp image only. The ODbL applies to that
directory (attribution and share-alike if you redistribute or adapt the database); the code stays MIT.

## Repository layout

```
packages/route_mcp/      MCP server: domain, use cases, OpenFlights loader, fastmcp adapter
packages/assistant_api/  assistant service: ChatTurn use case, LangChain/OTel/Langfuse/HTTP adapters
packages/ui/             Streamlit client (no domain logic)
docs/  evals/  scripts/  research/ (recorded LLM streams, data analysis)  Dockerfile  docker-compose.yml
```

Code is licensed under MIT (see `LICENSE`); `data/openflights/` keeps its ODbL 1.0 licence.
