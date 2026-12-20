# v3 Plan: Flight Route Discovery Assistant (MCP, minimal hexagonal, LangChain v1)

Status: plan only, nothing implemented yet. Written from scratch from the case-study brief (`Technical_Case_Study_OpenFlights.md`, kept local and gitignored, never committed); v1/v2 were not consulted.
Repo: private GitHub `faaizzz/flight-route-assistant`, **to be made public later** (hygiene rules in §19).
Rev 10: **Kubernetes-ready** (route-mcp `/healthz`, SSE keep-alive, graceful-shutdown setting; §15b). Rev 9: AgentCore-ready (ports, `/ping`, ARM64 builds, secrets source; deployment mapping in §15a). Rev 8: observability is OpenTelemetry-first (§7). Rev 7 added the independent Opus 5.5 review (`research/plan-review-opus-5.5.md`, 0 blockers / 8 major / 11 minor / 7 nits, all addressed; see §19) and the Sonnet 5.5 data-format/RAG analysis (`research/data-analysis-sonnet-5.5.md`; see §18).

**Constraints**
- Any OpenAI-v1-compatible LLM API with a configurable base URL. Default: **OpenRouter + `deepseek/deepseek-v4.1-flash-1214`**. No local models.
- **Agent runtime: LangChain v1 `create_agent`** (runs on LangGraph), so we can grow into custom LangGraph graphs later.
- **MCP on both sides via `fastmcp` 4** (server in route-mcp, client through `langchain.mcp` in assistant-api).
- Streamlit web UI · Docker · streaming (SSE).
- **Hexagonal architecture with minimal, reusable code.**
- **Observability is OpenTelemetry-first:** standard OTel SDK + OTLP; the backend is chosen by `OTEL_*` env vars. Default backend: Langfuse (OTLP endpoint + scores API). **The app is fully functional with tracing off and without Langfuse.**
- **Deployable to AWS Bedrock AgentCore Runtime (§15a) and Kubernetes (§15b) later** without changing the core. Same multi-arch images everywhere; contract-aligned ports, health endpoints, SSE keep-alive and graceful shutdown now.
- **Timebox:** ≤ 2h45m of build work plus presentation prep inside the brief's 3h (§12), with a 2h checkpoint.

---

## 1. Requirements traceability (from the case study)

| Requirement (case study) | Where in this plan |
|---|---|
| LLM-facing assistant / agent layer | §5 |
| Separate route-discovery capability exposed through **MCP** | §2, §4 |
| Clean integration boundary; the assistant **never loads files, queries datasets or calls external systems** directly | §2 (separate deployable, dataset only in the route-mcp image), §3 rule 3 + import-linter |
| Find airports by **city, country, IATA code, airport name** | §4 `find_airports` (query *or* country) |
| **Direct routes** between airports **or cities** | §4 `find_direct_routes` (a city expands to its airports) |
| **Explain data limitations**; never present historical data as live | §4 `data_notice` in every result + `get_dataset_info`, §5 prompt, §6 banner, §14 freshness story |
| **Structured, user-friendly** responses | §4 envelope, §5 answer format, §6 tool boxes |
| *Optional* alternatives when there is no direct route | §4 `suggest_alternative_routes` |
| Tools **simple, typed, independently testable** | §4 (4 typed tools), §9 (in-memory MCP client tests) |
| Be ready to explain: implemented / deferred / tool boundary / evolution / production readiness | §14 presentation, §15 evolution, §16 production checklist, `docs/TRADEOFFS.md` |
| 4 architecture questions (boundaries · tool calls vs APIs/events/queues/A2A · observable/secure/testable · many specialised services) | §15 |
| Presentation ≤ 30 min: Demo 10' · Architecture 10' · Productionization 10' (reliability, scaling, **data freshness**, extensibility, evaluation, **what to prioritise next**) | §14 |
| Deliverables: runnable prototype · **short setup instructions** · architecture explanation/diagram · tradeoffs/limitations/next steps · **submit ≥ 24h before** | §10 (README spec), §12 phase 5 (submission step) |
| AI-tool usage: where it helped, what was validated by hand, own judgement | §17 `docs/AI_USAGE.md` (kept up to date as we work) |
| ≤ 3h; if short on time, prioritise a minimal working flow with a clean MCP boundary | §12 checkpoint + cut order |
| Internal beta within 2 weeks; validate whether the experience is valuable | §6 👍/👎, §14 ranked beta plan |

---

## 2. System view: three deployables, two wire contracts

```
 Browser
   │
┌──▼───────────────┐  SSE v1 (contract #2)  ┌────────────────────────────────┐  MCP (contract #1)  ┌──────────────────────────┐
│ ui (Streamlit)   │ ─────────────────────▶ │ assistant-api     (hexagon)    │ ──────────────────▶ │ route-mcp    (hexagon)   │
│ thin client,     │  POST /v1/chat         │ in:   FastAPI SSE, eval CLI    │  fastmcp 4,         │ in:  fastmcp 4 server    │
│ no domain logic  │ ◀───────────────────── │ core: ChatTurn use case        │  streamable HTTP,   │ core: route discovery    │
│                  │  token/tool_call/      │ out:  AgentRuntime, Telemetry  │  stateless          │ out: OpenFlights (memory)│
└──────────────────┘  tool_result/final/    │ adapter: LangChain create_agent│ ◀────────────────── └──────────────────────────┘
      :8501           error                 │   + ChatOpenAI + langchain.mcp │  typed JSON+notice   :8000 /mcp (internal)
                                            └───────────────┬────────────────┘
                                                      :8080 │ OpenAI v1 /chat/completions (stream)
                                                            ▼
                                     OpenRouter → deepseek/deepseek-v4.1-flash-1214 (any base URL works)
                     both backends ┆ OTLP traces (optional; one trace across services via traceparent in MCP _meta)
                                   ▼
             any OTLP backend: Langfuse Cloud EU (default) · Tempo · Datadog · Honeycomb · Phoenix · OTel Collector
             + Langfuse scores API (feedback/eval scores, optional)
```

- **Why three services:** Streamlit reruns its script on every interaction, which breaks a long-lived MCP session or stream. A separate agent service can be tested, called by evals and curl, and scaled on its own.
- **No shared Python package:** services connect only through wire contracts (MCP tool schemas; SSE event schema v1).
- **The dataset is copied only into the route-mcp image.** The assistant can't reach it even by accident.
- **SSE:** a standard streamed HTTP response with typed events. A client disconnect cancels the turn. WebSockets are not needed, because nothing flows the other way.

---

## 3. Minimal hexagonal rules

**Dependency rule:** `adapters → application → domain`. Nothing points outward.

1. **Flat modules per service:** `domain.py`, `ports.py`, `use_cases.py`, `adapters/<one file per adapter>.py`, `bootstrap.py`, `config.py`. Split a module only when it passes about 250 lines. Target: **~900 lines of application code in total**.
2. **Ports are `typing.Protocol`s.** No base classes, no DI framework.
3. **The core uses the stdlib only.** Forbidden in domain and use cases: `fastmcp`, `mcp`, `langchain*`, `langgraph`, `openai`, `fastapi`, `pydantic`, `httpx*`, `opentelemetry*`, `langfuse`.
   - Enforced by **import-linter** with `include_external_packages = true`.
   - Contracts per service: layers, forbidden third-party imports in the core, adapters must not import each other.
4. **Ports only where something really varies or must be faked:**
   - route-mcp: `RouteData`.
   - assistant-api: `AgentRuntime` and `Telemetry`.
   - Everything else (prompt, limits, dataset version) is config injected by `bootstrap.py`.
5. **Reuse frameworks instead of writing code:**
   - LangChain middleware for call limits;
   - `langchain.mcp` for MCP-to-tool conversion and error handling;
   - FastMCP for schemas from type hints;
   - standard OpenTelemetry instrumentation for LLM and tool spans (`opentelemetry-instrumentation-langchain`), plus fastmcp's native MCP spans and trace propagation.
6. **Reuse our own code:**
   - one `envelope()` for every tool result;
   - one `TOOLS` table plus one error mapper in the MCP server;
   - `NoopTelemetry` as the default (tests and the tracing-off mode share it);
   - one `tests/fakes.py` per service;
   - evaluation reuses `ChatTurn`;
   - recorded real OpenRouter streams served by one tiny stub as the only LLM test fixtures.
7. **Each framework stays inside one adapter file:** LangChain/LangGraph/`langchain.mcp` → `langchain_agent.py`; FastMCP server → `mcp_server.py`; OpenTelemetry → `otel_telemetry.py` (assistant-api) / `otel.py` (route-mcp); Langfuse scores API → `langfuse_scores.py`.
8. **Pydantic only at the edges.**

---

## 4. route-mcp (no LangChain)

```
route_mcp/
  domain.py      Airport, Airline, Route, Itinerary (frozen dataclasses); normalise(), resolve_place(), find_one_stop(),
                 great_circle_km(); ALIASES (≈60–100 entries); InvalidQuery
  ports.py       RouteData(Protocol): airports(), airport(iata), airlines(), routes_from(iata), routes_between(a, b)
  use_cases.py   RouteDiscovery(data, dataset_version): find_airports, find_direct_routes,
                 suggest_alternatives, dataset_info → all return envelope(...)
  adapters/
    openflights.py   csv.reader (nulls: \N, "", -, N/A; CRLF in routes.dat) → InMemoryRouteData (dict indexes);
                     **joins route endpoints by airport_id first, then IATA, then ICAO**; airline by id, code only as fallback;
                     load checks (column counts 14/8/9, unique ids/IATA, lat/lon range, unresolved routes < 2%);
                     counts exposed via get_dataset_info (routes_skipped, …); implements RouteData
    mcp_server.py    fastmcp 4 FastMCP; TOOLS table → tools; return-type models → structured content;
                     InvalidQuery → ToolError; http_app(path="/mcp", stateless_http=True) on port 8000 | stdio (ROUTE_MCP_TRANSPORT);
                     port 8000 + /mcp = the AgentCore Runtime MCP-protocol contract;
                     @mcp.custom_route("/healthz", methods=["GET"]) → 200 {status, dataset_version, counts} once data is loaded
                     (Kubernetes probes + Docker healthcheck)
    otel.py          ~10 lines: if OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is set → TracerProvider + BatchSpanProcessor(OTLPSpanExporter());
                     fastmcp's native spans (default telemetry mode) then join the caller's trace via traceparent in MCP _meta
  bootstrap.py · config.py
```

**Tools:**

| Tool | Input | Behaviour |
|---|---|---|
| `find_airports` | `query?` (1–100), `country?`, `limit=10 (≤50)`; **at least one of query/country** | Matches IATA exactly, then ICAO, then city, then name, then country. Ranked by match type and route count. `country` alone lists that country's airports |
| `find_direct_routes` | `origin`, `destination` (IATA or city), `airline?`, `limit=20` | A city expands to all its airports. Grouped by airport pair with airlines |
| `suggest_alternative_routes` | `origin`, `destination`, `max_results=5` | One stop via a hub, ranked by detour ratio and airline count. Marked "connection not verified" |
| `get_dataset_info` | none | Source, snapshot dates, counts, limitations |

**Place resolution (`resolve_place`, pure domain, stdlib only):**
1. `normalise()`: NFKD, drop accents, casefold, collapse whitespace; map `ß→ss ø→o æ→ae ł→l ð→d ı→i`; unify `St.`/`Saint`.
2. A 3-letter IATA code gives an airport; a 4-letter ICAO code gives an airport.
3. **Alias table, applied before the city lookup:**
   - native names: München→Munich, Lisboa→Lisbon, Köln, Wien, Praha, København, Warszawa, Genève;
   - the data's own odd spellings: Düsseldorf→`Duesseldorf`, Nürnberg/Nuremberg→`Nuernberg`, Gothenburg→`Gothenborg`, Seville→`Sevilla`, Hanover→`Hannover`, Milan→{LIN, MXP};
   - false friends: `Roma`→Rome (the data's Roma is in Australia);
   - metro groups: NYC→{JFK, LGA, EWR}, Kyiv→Kiev, Bombay→Mumbai, Peking→Beijing;
   - country aliases: USA, UK, Holland, Czechia, Türkiye, Myanmar↔Burma.
4. Normalised **city** exact match. The city expands to its airports **with routes** (drops THF, heliports, empty cities).
5. Normalised airport-**name** token match.
6. **Fuzzy fallback** with stdlib `difflib` (cutoff 0.8, about 5 ms). It always returns candidates and never auto-picks.

**Ambiguity:**
- Candidates spanning **several countries** (Portland, San Jose, Santiago, London) → `status: "ambiguous"` with candidates (country, IATA, route count).
- If one candidate has ≥ 10× the routes of all the others, pick it and add a warning listing the others.
- An optional `country` argument narrows the search.

**Envelope (every result):** `{status, results, result_count, truncated, data_notice, dataset_version, warnings, candidates?}`
- `status`: `ok` · `not_found` · `ambiguous`.
- **Data honesty in every envelope:** `snapshot: {routes: "≈ June 2014", airports: "≈ 2017"}`. Per route: `codeshare`, `airline_active`. A `confidence_note` when a pair is served only by codeshare or only by inactive airlines (3,103 pairs are codeshare-only). "Direct" means `stops == 0`.
- **Ambiguity and "not found" are normal results, not tool errors.** That way the structured candidates reach both the model and the UI. (`langchain.mcp` raises before building the artifact when the result is an error.)
- **Tool errors are only for invalid input** (`InvalidQuery`).
- Returned as MCP structured content plus a JSON text block.

**Safety:** read-only, bounded, strict schemas, no free-form query tool, no network access at runtime. Tool descriptions say results are data, not instructions.

---

## 5. assistant-api (LangChain v1 behind a port)

```
assistant_api/
  domain.py      Message; TurnContext(session_id, tags);
                 turn events: Token | ToolStarted | ToolFinished(ok, summary) | Completed(usage?) | Failed(code, retryable);
                 errors
  ports.py       AgentRuntime: ready() -> bool; stream(history, message, ctx) -> AsyncIterator[TurnEvent]
                 Telemetry: turn(ctx, input) -> ctx-manager yielding TurnHandle(trace_id, end(output, usage));
                            score(trace_id, name, value, comment?); flush()
                 NoopTelemetry (the default; random 32-hex trace_id so feedback still works)
  use_cases.py   ChatTurn       (turn timeout, cancellation, runtime error → Failed, Telemetry.turn; passes events through)
                 RecordFeedback (👍/👎 → Telemetry.score)
                 RunEvaluation  (cases → ChatTurn → scorers → Telemetry.score + console/JSON report)
                 scorers: plain functions over the TurnEvent list
  adapters/
    langchain_agent.py   implements AgentRuntime (see below)
    http_api.py          FastAPI on port 8080: POST /v1/chat (SSE v1), POST /v1/feedback, GET /healthz, GET /ping
    otel_telemetry.py    Telemetry impl: sets up TracerProvider + OTLP exporter from standard OTEL_* env (only if an endpoint is set),
                         enables LangchainInstrumentor, opens one "chat_turn" span per turn; score() → an optional score sink callable
                         injected by bootstrap (adapters never import each other)
    langfuse_scores.py   OPTIONAL score sink: POST {LANGFUSE_BASE_URL}/api/public/scores (basic auth, httpx); trace id = OTel trace id
    eval_cli.py          evals/cases.yaml → RunEvaluation → exit code from EVAL_MIN_PASS_RATE
  prompts/system_v1.md
  bootstrap.py · config.py
```

### `langchain_agent.py`: the only file that knows LangChain, LangGraph or MCP clients

- **Model:** `ChatOpenAI(base_url, api_key, model, temperature, max_tokens, timeout, max_retries=2, stream_usage=True, default_headers={HTTP-Referer, X-Title}, extra_body={"models": [...]} when LLM_FALLBACK_MODELS is set)`.
- **Tools:**
  - `MCPAdapter(fastmcp.Client(MCP_URL, timeout=ASSISTANT_TOOL_TIMEOUT_SECONDS))`. Without our own client the timeout would be **300s**.
  - The adapter is **entered once in the FastAPI lifespan and kept open**: no handshake per call, no reload logic.
  - `list_tools()` runs once; `ready()` is true after it.
- **Agent:** `create_agent(model, tools, system_prompt, middleware=[ModelCallLimitMiddleware(run_limit=6, exit_behavior="error"), ToolCallLimitMiddleware(run_limit=10)])`.
  - **No `ToolErrorMiddleware`:** `langchain.mcp` already turns MCP errors, timeouts and transport failures into error `ToolMessage`s.
  - `ModelCallLimitExceededError` → `Failed(code="limit_exceeded", retryable=False)`. With `exit_behavior="error"`, no English "limits exceeded" text is streamed as if it were the answer.
- **Stream mapping:** `astream(stream_mode=["messages", "tools"])`, mapped in one function:
  - `messages`: emit `Token` **only** for `AIMessageChunk` with `metadata["langgraph_node"] == "model"`. ToolMessages, middleware messages and reasoning are never streamed as text.
  - `tools`: `tool-started` → `ToolStarted`. `tool-finished` → `ToolFinished(ok = output.status != "error", summary from output.artifact["structured_content"] if present)`. `tool-error` → `ToolFinished(ok=False)`.
- **Tracing:** none in this file. LangChain/LangGraph spans come from the global OTel instrumentation and nest under the current turn span through the OTel context. The fastmcp client span injects `traceparent` into MCP `_meta`, so route-mcp's spans join the same trace.

### Why the port is `AgentRuntime` and not `LanguageModel` + `ToolGateway`
The agent loop is exactly what LangGraph will own and grow (routing, subgraphs, checkpoints, interrupts). With the whole runtime behind one port:
- the use cases, SSE contract, UI and evals never change when the graph does;
- we write no loop, no tool-call reassembly and no MCP-to-tool conversion ourselves.

**The core still decides:** turn timeout, cancellation, error policy, telemetry scope, event semantics and scoring.

### `http_api.py`
- **`POST /v1/chat`:** validates `history ≤ ASSISTANT_MAX_HISTORY_MESSAGES`. Returns **429** when `sem.locked()` (`ASSISTANT_MAX_CONCURRENT_TURNS`). Streams SSE v1, and a client disconnect cancels the turn.
  - SSE **keep-alive comment ping** every `ASSISTANT_SSE_PING_SECONDS` (15s), using `sse-starlette`'s `ping`, so ingresses and proxies don't drop the stream while a tool runs.
- **`POST /v1/feedback`:** returns 202.
- **`GET /healthz`:** `{ready, model, tracing: "otlp" | "off", scores: "langfuse" | "off"}`.
- **`GET /ping`:** `{"status": "Healthy" | "HealthyBusy"}`. `HealthyBusy` when `sem.locked()`. This is the AgentCore Runtime health contract; two lines, already useful as a liveness probe.
- **Lifespan:** enter the MCP adapter and load the tools; on shutdown, `telemetry.flush()` (flushes the span processor).
- **Graceful shutdown is configuration, not code:** uvicorn `--timeout-graceful-shutdown $ASSISTANT_SHUTDOWN_GRACE_SECONDS` (75s, above the 60s turn timeout), so in-flight SSE turns finish on SIGTERM (rolling updates, scale-down).
- **No CORS:** Streamlit calls the API server-side.

**SSE v1 events** (`"v": 1` on every event): `token{text}`, `tool_call{id,name,arguments}`, `tool_result{id,ok,summary,latency_ms}`, `final{trace_id,usage}`, `error{code,message,retryable}`.

**System prompt (v1):** flight facts come only from tools. Always state that the data is historical; never give times, prices or availability. On `ambiguous`, ask the user or list the candidates. When there is no direct route, offer alternatives with a caveat. Use a fixed format: answer line, route table, notice footer. Refuse out-of-domain requests briefly.

### Config (all from `.env`)

| Key | Used by |
|---|---|
| `LLM_BASE_URL`, `API_KEY`, `LLM_MODEL`, `LLM_TEMPERATURE` (0), `LLM_MAX_TOKENS`, `LLM_TIMEOUT_SECONDS`, `LLM_FALLBACK_MODELS`, `LLM_PARALLEL_TOOL_CALLS`, `LLM_STREAM_USAGE`, `LLM_HTTP_REFERER`, `LLM_APP_TITLE` | `ChatOpenAI` |
| `MCP_URL`, `ASSISTANT_TOOL_TIMEOUT_SECONDS` | `fastmcp.Client` |
| `ASSISTANT_MAX_MODEL_CALLS` (6), `ASSISTANT_MAX_TOOL_CALLS` (10) | middleware |
| `ASSISTANT_TURN_TIMEOUT_SECONDS`, `ASSISTANT_MAX_HISTORY_MESSAGES`, `ASSISTANT_MAX_CONCURRENT_TURNS`, `ASSISTANT_PROMPT_VERSION`, `ASSISTANT_API_PORT` (8080), `ASSISTANT_SSE_PING_SECONDS` (15), `ASSISTANT_SHUTDOWN_GRACE_SECONDS` (75) | `ChatTurn` / `http_api` / uvicorn |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` (empty → tracing off), `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, `OTEL_EXPORTER_OTLP_TRACES_PROTOCOL`, `OTEL_TRACES_SAMPLER(_ARG)`, `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_SERVICE_NAME` (set per service in compose) | OTel SDK, standard variables (both backends) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` (empty keys → scores off) | `langfuse_scores.py` only |
| `EVAL_MIN_PASS_RATE` | `eval_cli` |
| `ROUTE_MCP_TRANSPORT/HOST/PORT` (8000), `OPENFLIGHTS_DATA_DIR` | route-mcp |
| `SECRETS_SOURCE` (`env` now; `aws-secrets-manager` later) | `config.py` of each backend: secrets (`API_KEY`, `LANGFUSE_*`) are loaded through one small function, separate from plain settings |
| `UI_PORT`, `ASSISTANT_API_URL` | ui |
| `LOG_LEVEL`, `LOG_FORMAT` | all |

### Pinned versions (checked on PyPI 2026-12-20)

| Package | Pin | Note |
|---|---|---|
| Python | **3.12** (pyproject + Docker) | langchain requires ≥ 3.11 |
| `langchain[openai,mcp]` | `==1.7.0` | **exact pin**: `langchain.mcp` is beta |
| `langgraph` | `>=1.3.2,<1.4` (from langchain) | stream modes `messages`, `tools` |
| `langchain-openai` | `~=1.8` (brings `openai` 3.x, which uses **httpx2**) | ChatOpenAI with `base_url` |
| `fastmcp` | `~=4.2` (needs `mcp>=2.3,<3`) | client (via langchain.mcp) **and** server |
| `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http` | `~=1.46` | standard SDK + OTLP/HTTP exporter, configured by `OTEL_*` env |
| `opentelemetry-instrumentation-langchain` | `~=0.64` (OpenLLMetry, `gen_ai.*` attributes; Python ≥ 3.11) | auto-spans for LangChain/LangGraph LLM and tool calls. Alternative: `openinference-instrumentation-langchain` 0.1.94 |
| `langfuse` | **not a dependency** | Langfuse is reached over OTLP (traces) and its public REST API (scores) |
| **not used:** `langchain-mcp-adapters` | | requires `mcp<2`, which conflicts with fastmcp 4 |

---

## 6. ui (Streamlit)

Two files: `client.py` (SSE v1 reader, `httpx-sse`) and `app.py`.
- **Rendering:** a manual loop with an `st.empty()` text placeholder for tokens and one `st.status` box per tool call (JSON expander). Not `st.write_stream`, because tool boxes need to appear in between the text.
- **Feedback:** 👍/👎 buttons send `trace_id` to `/v1/feedback`.
- **Sidebar:** example questions (the demo script, §14), model plus tracing/scores mode from `/healthz`, a data-limitations panel.
- **Banner:** a permanent "historical data" notice.
- **State:** history in `st.session_state`; a random `session_id` per browser session.

---

## 7. Observability: OpenTelemetry-first (Langfuse is the default backend)

**Principle:** instrument with **standard OpenTelemetry** and export **OTLP**. The tracing backend is configuration, not code:
- Langfuse today, by pointing `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` at `https://cloud.langfuse.com/api/public/otel/v1/traces`;
- Tempo, Datadog, Honeycomb, Phoenix or an OTel Collector (fan-out to several) tomorrow, by changing env vars only.

**What produces spans:**

| Span | Produced by | Attributes |
|---|---|---|
| `chat_turn` (root; its trace id is our `trace_id`) | `OtelTelemetry.turn()` in `ChatTurn` | `session.id`, input/output, `deployment.environment`, tags (`langfuse.trace.tags`, ignored elsewhere), `dataset_version`, prompt version, model |
| LLM generations and tool calls (children) | `opentelemetry-instrumentation-langchain`, globally enabled | `gen_ai.*`: model, messages, token usage, latency; tool name, arguments, output, errors |
| MCP client call → **route-mcp server spans** (same trace) | fastmcp native telemetry (default mode), `traceparent` injected into and extracted from MCP `_meta` | MCP method, tool, session, server attributes |

**Works with tracing off and without Langfuse (a hard requirement):**
- If `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is empty, no SDK provider is installed. The OTel API's built-in no-op tracer makes every span a no-op.
- If `LANGFUSE_*` keys are empty, scores are only logged (and written to eval reports).
- `/healthz` shows `tracing` and `scores` modes. One test bootstraps with nothing configured and runs a full turn.
- Export is asynchronous and batched (`BatchSpanProcessor`). Exporter errors are logged by the SDK and **never fail or slow a turn**. `flush()` (provider `force_flush`) runs on shutdown.

**Scores are the one vendor-specific part (OTel has no score concept):**
- `Telemetry.score()` → an optional score-sink callable that bootstrap injects into `OtelTelemetry` (keeps adapters independent). Implementation `langfuse_scores.py`: `POST /api/public/scores` with `{traceId, name, value, comment}`. Langfuse uses the OTel trace id as its trace id, so scores attach to the right trace.
- Used for `user_feedback` (👍/👎) and eval scores (one per scorer, eval traces tagged `eval:<run>`).
- Another backend later = another small score sink, or emit scores as span events.

**Verified 2026-12-20:** a plain OTLP/HTTP span (no Langfuse SDK) with our own trace id sent to Langfuse's OTLP endpoint with `Authorization: Basic base64(public:secret)` → HTTP 200, stored as a root span in project `flight-route-assistant`.

**Notes:**
- **Cost:** OpenRouter's `usage.cost` is non-standard. For costs in Langfuse, define a custom model price for `deepseek/deepseek-v4.1-flash-1214` (via the Langfuse connector `createModel`); other backends compute cost from `gen_ai` token usage.
- **Why not rely on OpenRouter's logs:** they only see separate LLM requests, not the tool calls, the whole turn, scores or user feedback, and they would tie observability to one gateway.
- **Why not the Langfuse SDK / LangChain callback:** it works (it is OTel under the hood too), but it owns the tracer provider and uses Langfuse-specific instrumentation. Switching provider would need code. It stays as the **fallback** if the OTel LangChain instrumentation misbehaves (§20).

---

## 8. Reliability and scalability (minimal versions built in)

| Concern | What we do |
|---|---|
| Horizontal scale | Both backends keep no state between requests (the client holds history, no checkpointer, stateless MCP), so you can run several copies |
| LLM errors | `max_retries=2` before the first token; optional OpenRouter `models` fallback (no code). A failure after tokens have been sent becomes a retryable `error` event, and the UI shows a retry button |
| Runaway loops / cost | 6 model calls and 10 tool calls (middleware), 5s per tool (MCP client), 60s per turn (`ChatTurn`), `LLM_MAX_TOKENS` |
| Tool failures | `langchain.mcp` turns them into error ToolMessages, so the model can recover. Ambiguity / not found are normal results |
| Overload | `sem.locked()` → 429 + `Retry-After` (cut if short on time) |
| Startup ordering | assistant-api `/healthz` is ready only after the tools load; route-mcp `/healthz` only after the data loads; compose `depends_on: service_healthy` with `python -c` healthchecks against those routes (slim images have no curl) |
| Shutdown | uvicorn graceful-shutdown timeout (75s) lets in-flight turns finish; `telemetry.flush()` in the lifespan |
| Idle streams | SSE keep-alive ping every 15s |
| Reproducible data | Dataset **committed byte-exact** (`data/openflights/`, pinned commit + `SHA256SUMS`), copied into the route-mcp image only; builds need no network for data |

---

## 9. Testing (minimal, by layer)

| Layer | What | Doubles |
|---|---|---|
| Domain | normalise + aliases, resolve_place ranking/ambiguity (incl. the 10× dominance rule), fuzzy fallback returns candidates, country listing, one-stop search, distances | none |
| Use cases | RouteDiscovery on the committed dataset (ok / not_found / ambiguous envelopes); ChatTurn (pass-through, turn timeout, cancellation, runtime error → Failed, Telemetry calls); RecordFeedback; RunEvaluation; scorers | `tests/fakes.py`: FakeAgentRuntime, RecordingTelemetry, in-memory RouteData |
| route-mcp adapters | `/healthz` (200 + dataset version); openflights loader on the committed full dataset (**IST join-by-ID**, null IATA, null airline ID, CRLF, null forms, load checks); mcp_server via the fastmcp in-memory client: `list_tools` snapshot, structured content, InvalidQuery → ToolError | fixtures |
| langchain_agent adapter | real `ChatOpenAI` + `create_agent` with `base_url` pointed at a **~15-line local stub server that replays recorded OpenRouter `.sse` streams** (works whatever the HTTP client: httpx2 or httpx), and route-mcp in memory as the MCP target. Asserts the TurnEvent sequence, the node filter (no reasoning or ToolMessage text in tokens), the limit error and the ToolFinished `ok` flag | recorded `.sse` + stub |
| http_api | SSE framing (incl. keep-alive ping with a slow FakeAgentRuntime), 429, feedback, healthz, `/ping` Healthy/HealthyBusy via TestClient + FakeAgentRuntime | fakes |
| Tracing | **`InMemorySpanExporter`**: one turn produces a `chat_turn` root → LLM + tool child spans → fastmcp client span → route-mcp server span, all with **one trace id** (both servers in memory) | in-memory exporter |
| Nothing configured | `make test-minimal`: no `OTEL_*` endpoint, no Langfuse keys → a full turn succeeds; healthz says `tracing: off, scores: off` | none |
| Architecture | import-linter (`include_external_packages = true`) | none |
| Smoke | `make smoke`: compose up + the 3 demo questions via curl | real |
| Behavioral eval | `make eval`: 8–10 cases from `evals/cases.yaml`, `temperature=0`, pass rate ≥ `EVAL_MIN_PASS_RATE` | real LLM |

---

## 10. Repo layout and README

```
v3/
  README.md  PLAN.md  LICENSE (MIT)  Makefile  Dockerfile  docker-compose.yml  .env.example  .env (gitignored)
  pyproject.toml                       # uv workspace, Python 3.12, ruff, pytest, import-linter
  data/openflights/                    # committed OpenFlights files (ODbL), SHA256SUMS, COMMIT, README with licence
  scripts/fetch_data.py                # optional: verify the committed files / refresh from the pinned commit
  research/*.sse                       # recorded real OpenRouter streams (round 1 tool call, round 2 answer)
  evals/{cases.yaml, reports/}
  docs/{ARCHITECTURE.md, TRADEOFFS.md, AI_USAGE.md, sse-v1-transcript.jsonl}   # presentation notes: local only, gitignored
  packages/
    route_mcp/      src/route_mcp/{domain,ports,use_cases,bootstrap,config}.py  adapters/{openflights,mcp_server,otel}.py   tests/
    assistant_api/  src/assistant_api/{domain,ports,use_cases,bootstrap,config}.py
                    adapters/{langchain_agent,http_api,otel_telemetry,langfuse_scores,eval_cli}.py  prompts/system_v1.md   tests/
    ui/             src/ui/{app,client}.py
```

**README (short setup instructions, a deliverable):** our own short problem statement (not the company's brief) → prerequisites (Docker, an OpenRouter key) → `cp .env.example .env`, set `API_KEY` → `make up` → open :8501 → the 3 demo questions → tracing is **off** unless `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is set (any OTLP backend; Langfuse example given), scores off unless `LANGFUSE_*` keys are set → `make test`, `make eval` → troubleshooting (healthz, logs) → data limitations → **OpenFlights attribution (data under the Open Database License, ODbL)**.

---

## 11. Docker

- One multi-stage Dockerfile using uv on Python 3.12, with targets `route-mcp`, `assistant-api` and `ui`. Slim base, non-root user (no runtime writes, so `readOnlyRootFilesystem` works), `python -c` healthchecks against `/healthz`. The dataset is **committed in the repo** (`data/openflights/`, about 3.9 MB, ODbL) and `COPY`'d from the build context into the **`route-mcp` target only**: no network access is needed to build.
- **Multi-arch images** (`docker buildx`, `linux/arm64` + `linux/amd64`, `make images`). AgentCore Runtime runs **ARM64 only**, and Apple Silicon builds arm64 natively.
- Compose: `route-mcp` (internal, :8000 `/mcp`) ← `assistant-api` (:8080) ← `ui` (:8501).
  - `OTEL_SERVICE_NAME` is set per service (`route-mcp`, `assistant-api`); the `OTEL_*` exporter variables go to **both backends**.
  - The LLM settings and `LANGFUSE_*` (scores) go to assistant-api only.
  - No Langfuse or collector container (an OTel Collector is a future option) and no local models.
- `make up | down | logs | check | test | test-minimal | smoke | eval | images | hooks`.

---

## 12. Phases, critical path and cut order

Workers run phases 1, 2 and 4 **in parallel**. Wall-clock is about **2h15m**, with ≤ 2h45m including buffer and presentation prep.

| # | Phase (owner) | Time | Done when |
|---|---|---|---|
| 0 | **Contracts first** (orchestrator): uv workspace + pins (`uv lock` resolves), import-linter, `domain.py` + `ports.py` both services, SSE v1 models + hand-written `docs/sse-v1-transcript.jsonl`, fakes, Docker skeleton, **record the 2-round OpenRouter stream**, **OTel spike: `LangchainInstrumentor` with langchain 1.7 emits spans for one recorded turn**, start `docs/AI_USAGE.md` | 30m | `uv lock` ok; `make check` green on the skeletons; both `.sse` fixtures exist; OTel spike passes (or the fallback is chosen) |
| 1 | route-mcp (worker) | 50m | Berlin→Lisbon = SXF {TP, U2}; "airports in Portugal"; "Portland" ambiguous; "München" via alias; IST join test, via the in-memory fastmcp client |
| 2 | assistant-api: ChatTurn + langchain_agent + http_api (worker) | 55m | `curl -N /v1/chat` streams tokens + tool events with tracing **off** |
| 4 | ui (worker, against the SSE transcript) | 20m | renders the transcript; later the live API |
| ★ | **2h checkpoint: integration** (orchestrator) | 20m | `make up`; the 3 demo questions streamed in the browser |
| 3 | Observability: `otel_telemetry` + route-mcp `otel` + `langfuse_scores` + RecordFeedback (assistant-api worker) | 15m | one distributed trace (assistant-api + route-mcp) visible in Langfuse; 👍 adds a score; identical app with nothing configured |
| 5 | RunEvaluation + 8–10 cases (assistant-api worker); README, ARCHITECTURE, TRADEOFFS, AI_USAGE (ui-docs worker; presentation notes kept local); **submission** (orchestrator) | 30m | `make eval` prints the pass rate; README runs from a fresh clone; submitted ≥ 24h before the interview |

**Cut order** (first to go): scores + feedback → LangChain auto-instrumentation (keep the turn span) → eval gate + eval scores (keep a few cases as a pytest marker) → 429 → recorded-stream adapter test → stdio transport / Inspector profile.

**Never cut:** the MCP boundary, the data notice, streaming, working with tracing off and without Langfuse, import-linter, the README.

---

## 13. Delegation (herdr workers, Sonnet 5.5)

1. **Orchestrator, phase 0:** contracts, pins, fakes, SSE transcript, fixtures, import-linter, Docker skeleton.
2. **`route-mcp` worker:** phase 1.
3. **`assistant-api` worker:** phases 2, 3 and 5 (eval).
4. **`ui-docs` worker:** phase 4, then the docs in phase 5.
5. **Orchestrator:** wires `bootstrap.py`, runs the integration checkpoint, `make check`, smoke and eval, reviews diffs against §3, handles submission, keeps `AI_USAGE.md` up to date.

Each worker owns separate files and gets a brief with a "done when" check.

---

## 14. Presentation (≤ 30 min): notes kept local (`docs/PRESENTATION.md`, gitignored, not in the repo)

**1. Demo (10')**: shows how the system retrieves route information (tool boxes visible in the UI).
1. "Can I fly from Berlin to Lisbon directly?" → in the 2014 snapshot, **yes, from SXF only** (TAP `TP` and easyJet `U2`; TXL had no LIS route). Notice: BER is absent from the data, and SXF/TXL closed in 2020, so check current schedules.
2. "Flights from Portland to San Jose?" → both cities are ambiguous across countries → candidates ranked by route count → follow-up. "München → Lisboa" shows the aliases at work.
3. A pair with no direct route → one-stop alternatives, "connection not verified".
4. "Are there seats tomorrow / what does it cost?" → an honest refusal that points to the data limits.
5. Optional: the same MCP server from the MCP Inspector or Claude Desktop, to prove the boundary.

**2. Architecture (10')**:
- the three services and two contracts;
- the hexagon per service;
- the tool contract and envelope (ok / ambiguous / not_found);
- `AgentRuntime` as the LangGraph seam;
- OTel-first observability: one distributed trace across services; backend = env config (Langfuse by default);
- deployment paths: Kubernetes (§15b) or AgentCore Runtime (§15a), same images, no core change;
- key decisions and rejected options: Streamlit-only (one process doing everything), Chainlit (archived) / Open WebUI (needs an extra adapter; branding licence), `langchain-mcp-adapters`, RAG (§18), relying on OpenRouter's logs, the vendor-specific Langfuse callback.

**3. Productionization and prioritization (10')**:
- **Reliability and scaling:** §8 and §16.
- **Data freshness:** replace OpenFlights with a licensed schedule feed (OAG/Cirium/airline APIs) behind `RouteData`; a scheduled refresh job; `dataset_version` and snapshot date in every envelope; a staleness threshold that strengthens the notice; data-quality checks at load.
- **Evaluation:** the scorers, eval-gated prompt and model changes, feedback ratio.
- **Next for the 2-week internal beta, ranked:**
  1. Deploy (container + auth) behind SSO for internal users.
  2. Langfuse dashboards + feedback review loop.
  3. Grow the eval set from real beta transcripts.
  4. Fuzzy/alias resolution from logged failures.
  5. A data-freshness spike with a real schedule provider.

---

## 15. Future evolution (answers to the 4 architecture questions)

- **Boundaries (Q1):** one service per business capability (routes, schedules, pricing, booking), owned by its team, each exposing MCP. An MCP gateway/registry handles discovery, auth scopes, rate limits, audit and **tool-schema versioning**.
- **Patterns (Q2):** synchronous MCP tool calls for reads the user waits on. Service APIs stay the source of truth behind the MCP adapters. Events/queues for long or side-effecting work (booking, alerts, data refresh). A2A only when a sub-domain needs its own reasoning loop.
- **Observable, secure, testable (Q3):**
  - **already built:** OTel traces across services (fastmcp propagates `traceparent` in MCP `_meta`), exported over OTLP to any backend; next: OTel metrics and logs through an OTel Collector;
  - per-service **contract tests and `list_tools` schema snapshots in CI**;
  - **per-capability eval suites**;
  - read and write tools separated, human confirmation for side effects (`HumanInTheLoopMiddleware` / `interrupt()`), PII middleware where personal data appears, tool output treated as untrusted, secrets in a vault.
- **Many specialised AI services (Q4), what changes:**
  - **LangGraph path:** replace `create_agent` with a custom `StateGraph` (router + specialist subgraphs, supervisor) inside the same adapter, with the port unchanged.
  - **Service-to-service auth:** mTLS/OAuth with scoped tokens.
  - **Distributed tracing** becomes mandatory.
  - **Versioned schemas** with deprecation windows.
  - **Failure isolation:** per-service timeouts, circuit breakers, degraded answers.
  - **Ownership and SLOs** per capability.
  - **Server-side sessions:** checkpointer on Postgres/Redis.
  - **Cost and latency budgets** per request.
  - **Managed option on AWS:** AgentCore Runtime per service, Gateway + Policy + Registry for tool governance, Memory for sessions, Observability/Evaluations over OTel (§15a).

## 15a. Deploying to AWS Bedrock AgentCore (future; the design is ready)

Source: the `amazon-bedrock` skill's AgentCore references (Runtime protocols and container contract, Observability, Identity, Gateway). Check details marked † against the live AWS docs before deploying.

| Our component | AgentCore target | What is needed |
|---|---|---|
| route-mcp | **Runtime, MCP protocol**: `POST /mcp` (streamable HTTP), port **8000**, no `/ping` | **Nothing**: already port 8000 + `/mcp` + stateless. Alternatively front it with **AgentCore Gateway** |
| assistant-api | **Runtime, HTTP protocol**: `GET /ping`, `POST /invocations` (JSON/SSE), port **8080**. AG-UI protocol (SSE with standard event types) is an option for UI-facing streaming | `/ping` and port 8080 already planned. **New inbound adapter `agentcore_http.py`** (about 15 lines): `/invocations` → the same `ChatTurn`; session id taken from the Runtime session header† |
| LangChain v1 / LangGraph | Runtime accepts any framework | None |
| No state between requests | Per-request lifecycle (no Memory needed) | Later: **AgentCore Memory** for server-side sessions (Runtime passes session ids), e.g. as a LangGraph checkpointer adapter† |
| OTel-first tracing | **AgentCore Observability** = **ADOT SDK** (in-process; the ADOT Collector is not supported) → CloudWatch | Exporter config only. Keep Langfuse as a second OTLP exporter |
| Evaluation | **AgentCore Evaluations** reads OTel attributes: agent input and output, tool calls with inputs and outputs, latency per step | Already emitted on `chat_turn` + `gen_ai` tool spans (exact attribute names†) |
| OpenRouter / DeepSeek | Runtime does not restrict models; VPC mode needs NAT for egress | None. Or switch to Bedrock models via `bedrock-mantle`'s OpenAI-compatible Chat Completions: `LLM_BASE_URL` + auth change only |
| MCP client → route-mcp | Inbound auth on the MCP runtime (IAM SigV4 or OAuth/JWT) | Auth on our own `fastmcp.Client` (already built ourselves for the timeout) |
| Inbound auth | Runtime **inbound JWT authorizer** (Cognito / Okta / Entra), required for production | UI obtains a JWT; VPC network mode for production |
| Secrets | Runtime env vars are readable via `get-agent-runtime`, so **never put secrets there** | `SECRETS_SOURCE=aws-secrets-manager`, or **AgentCore Identity** outbound credential providers |
| Images | **ARM64 only** | Multi-arch builds already planned (`make images`) → push to ECR |
| Streamlit UI | Not an agent, so it does not go on Runtime | ECS / App Runner, or the planned static frontend |
| Gateway / registry / policy (§15) | **AgentCore Gateway** (APIs, Lambda, existing MCP servers as tools), **Policy** (Cedar rules on tool calls), **Registry** | Maps one-to-one onto our future "MCP gateway/registry" answer |
| Managed loop | AgentCore **Harness** | **Not used**: we own the loop in LangGraph |

**Deployment steps (later):**
1. `make images` → ECR.
2. `create-agent-runtime` for each backend (route-mcp `serverProtocol=MCP`, assistant-api `HTTP`), with execution role, VPC network config and authorizer.
3. `create-agent-runtime-endpoint` → wait for `READY`.
4. Set `MCP_URL` to the route-mcp runtime endpoint; set the OTel/ADOT exporter; set `SECRETS_SOURCE`.

---

## 15b. Deploying to Kubernetes (future; the design is ready)

The same multi-arch images run on compose, Kubernetes (x86 or ARM/Graviton nodes, e.g. EKS) and AgentCore. No core or adapter changes are needed; only manifests and configuration.

| Concern | Kubernetes mechanism | Status in this design |
|---|---|---|
| Packaging | Deployment + Service per backend; UI Deployment | Images ready (`make images`) |
| Scaling out | Replicas behind a ClusterIP Service | Both backends keep no state between requests |
| Health probes | Liveness and readiness | assistant-api: `/ping` (liveness), `/healthz` (readiness = tools loaded). route-mcp: `/healthz` (data loaded) |
| Config / secrets | ConfigMap for settings; Secret, **External Secrets Operator** or a Secrets Store CSI driver (AWS Secrets Manager / Vault) for `API_KEY`, `LANGFUSE_*`, OTLP headers | Settings from env vars; `SECRETS_SOURCE` keeps secrets separate |
| Streaming through an Ingress | nginx annotations `proxy-buffering: "off"`, `proxy-read-timeout` above 75s, HTTP/1.1 | SSE keep-alive ping every 15s |
| Streamlit with several replicas | WebSocket support + session affinity (ingress cookie or Service `sessionAffinity: ClientIP`) | Until the static frontend replaces Streamlit |
| Autoscaling | HPA. **Not CPU for assistant-api** (turns are LLM-bound, mostly waiting): scale on in-flight turns or request rate through the Prometheus adapter or **KEDA**. route-mcp scales on CPU | Per-pod concurrency limit + 429 already protect each pod. Next: an in-flight-turns metric |
| Rolling updates / scale-down | `terminationGracePeriodSeconds: 90` (above the 75s uvicorn grace), `preStop: sleep 5` so endpoints drain first, PodDisruptionBudget `minAvailable: 1` | Graceful-shutdown setting ready |
| Observability | **OpenTelemetry Collector** (Deployment or DaemonSet; `k8sattributes` processor; fans out to Langfuse / Tempo / Datadog / CloudWatch) | Point `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` at `http://otel-collector:4318/v1/traces`; JSON logs to stdout |
| Network isolation | **NetworkPolicy**: route-mcp ingress only from assistant-api; assistant-api only from the UI or ingress; egress only to the LLM API and the collector | The dataset exists only in route-mcp's image |
| Pod security | "restricted" Pod Security Standard: non-root, `readOnlyRootFilesystem`, drop all capabilities, seccomp `RuntimeDefault` | The images already meet it |
| Resources (starting values) | route-mcp: requests about 100m CPU / 192Mi (about 77 MB RSS); assistant-api: about 250m / 512Mi; tune from metrics | |

**Load-balancing caveat:** assistant-api keeps one MCP client connection per pod, and Kubernetes balances connections, not requests, so calls stick to one route-mcp pod per connection. Acceptable at this size; a service mesh (L7) balances per request if needed.

**Layout (later, not built now):**
```
deploy/k8s/
  base/       {route-mcp,assistant-api,ui}/{deployment,service,hpa,pdb,networkpolicy}.yaml · ingress.yaml · configmap.yaml · kustomization.yaml
  overlays/   local (kind/k3d) · staging · prod (replicas, resources, ExternalSecrets, collector endpoint)
```
Test locally with kind or k3d (`kubectl apply -k deploy/k8s/overlays/local`). A Helm chart is an alternative if the platform team standardises on Helm.

---

## 16. Production-readiness checklist (talking points, not built)

- **Access:** authN/SSO and per-user rate limits.
- **Running it:** Kubernetes (§15b) or ECS with at least 2 copies and autoscaling; an OTel Collector (sampling, fan-out, PII scrubbing); SLOs (availability, time to first token, turn success) and alerts.
- **Delivery:** eval-gated CI/CD; LLM gateway (LiteLLM) with budgets and fallbacks.
- **Data:** a licensed schedule source with freshness monitoring; server-side sessions.
- **Product:** a static React frontend replacing Streamlit (SSE v1 unchanged), or Open WebUI through an `openai_compat` adapter if built-in users and history matter more than a tailored UI (mind the branding licence, §19).
- **Security and operations:** secrets management, an incident runbook, load tests.

---

## 17. AI usage → `docs/AI_USAGE.md` (filled in as we go, a case-study requirement)

- **Where AI helped:**
  - drafting and revising this plan;
  - herdr Sonnet 5.5 workers implementing phases from scoped briefs;
  - the Opus 5.5 plan review;
  - the Sonnet data-format/RAG analysis.
- **Validated by hand or with evidence:**
  - every framework claim checked in the downloaded package source (langchain 1.7.0, langgraph 1.3.5, langfuse 5.3.0, fastmcp 4.2.10);
  - the live OpenRouter streaming tool-call test with recorded fixtures;
  - a live OTLP span to Langfuse without its SDK (HTTP 200, stored with our trace id); fastmcp's `traceparent`-in-`_meta` propagation found in its source;
  - dependency conflicts checked via PyPI metadata;
  - the reviewer's major findings re-verified;
  - every worker diff reviewed against §3.
- **Own judgement:**
  - three services instead of a Streamlit-only app;
  - `AgentRuntime` as the port;
  - MCP stack choice;
  - OTel-first observability with Langfuse as a swappable backend;
  - no RAG;
  - scope and cut order.

---

## 18. Data and RAG

**Verdict (measured by the data-analysis worker): structured, no RAG.**

**Format:** three headerless, comma-delimited, UTF-8 CSV tables with typed columns and numeric foreign keys:

| File | Rows | Columns |
|---|---|---|
| airports | 7,698 | 14 |
| airlines | 6,162 | 8 |
| routes | 67,663 | 9 |

Null markers are `\N` and `""`; routes.dat uses CRLF line endings. The only free text is short name labels. Everything parses with `csv.reader`, with no pandas.

**Why no RAG:**
- Every question is an exact-key lookup (about 0.05 µs), a normalised text match (about 1 µs, or 0.34 ms for a name scan) or a small graph traversal (one-stop TXL→LIS is about 6 µs, 42 hubs).
- RAG can't prove a negative ("no direct route"), adds hallucination risk, latency, cost and non-determinism, and doesn't fit a strict typed tool schema.
- Indexes build in about 65 ms; the process uses about 77 MB.

**Where fuzzy help is still needed, solved without RAG (§4 resolver):**
- native-language names and the data's odd spellings → alias table;
- accents → `normalise()`;
- typos → `difflib`;
- metro areas → city groups / aliases;
- "near X" → haversine (future).

**Data-quality facts the design depends on:**

| Fact | Consequence |
|---|---|
| The **airport table (≈ 2017) is newer than routes (≈ June 2014)**: `IST` in routes means Atatürk (ID 1701, now listed as `ISL`), while airports.dat gives `IST` to the new airport with 0 routes | **Join routes on airport_id first**, never on IATA alone. A regression test covers the 719 IST rows |
| 21% of airports have no IATA code; 571 routes (0.84%) have an endpoint that can't be resolved | Count it and show it as `routes_skipped` |
| BER is absent; TXL has 208 routes and SXF 83; THF has 0 | Staleness notice; Berlin expands to {SXF, TXL} |
| 305 city names have several airports; 97 city names exist in several countries; case variants (`BRISTOL`/`Bristol`) | City grouping on normalised keys; ambiguity rule (§4) |
| EWR is filed under "Newark", MXP under "Milano" | Aliases / metro groups |
| 320 airline IATA codes are shared (e.g. `LH` = Lufthansa and Lufthansa Cargo); 479 routes have a null airline ID | Resolve airlines by ID; show the raw code as a fallback |
| 21.6% of route rows are codeshares; 3,103 pairs are codeshare-only; 11 routes have `stops=1`; 1 self-loop; the airline `active` flag is unreliable per the docs | Per-route flags + `confidence_note`; direct = `stops == 0` |

**Test cases** (run on the full committed files, no slices):
- Berlin→Lisbon = SXF {TP, U2};
- Berlin expansion (THF has no routes);
- London, Portland, San Jose, Santiago ambiguity;
- aliases: München, Lisboa, Köln, NYC, Roma;
- fuzzy: Lisabon, Fankfurt;
- the IST join-by-ID regression and other ID/code mismatches (`ZCO`/`PZS`, `SIC`/`NOP`);
- `INC` (null IATA in routes);
- a null airline ID; a codeshare-only pair; `stops=1`; the self-loop; an inactive-airline route; an empty-city airport;
- TXL→LIS one-stop.

**Future:** RAG becomes relevant only for **unstructured** sources (baggage and travel policies, airport guides, visa/transfer FAQs). Even then it would be a separate `search_knowledge` MCP tool with citations; the route tools stay deterministic.

---

## 19. Decisions log and review resolution

- **LLM:** OpenRouter, `deepseek/deepseek-v4.1-flash-1214` (tools, 1M context, about $0.034 / $0.60 per million input/output tokens).
  - Round-1 stream recorded: arguments in 6 chunks, the finish reason twice, `reasoning` + `reasoning_details` deltas, usage including cost.
  - Round 2 gets recorded in phase 0, to confirm ChatOpenAI handles the reasoning round-trip.
- **Agent runtime:** `langchain==1.7.0` `create_agent` on LangGraph 1.3, behind `AgentRuntime`.
- **MCP:** `langchain.mcp` (fastmcp 4, mcp 2.x) instead of `langchain-mcp-adapters` (mcp < 2); fastmcp 4 also serves route-mcp.
- **Data:** OpenFlights commit `2e38b7b630b1ad1341e36357ede6eb8b8247d544`. **Decision (changed after the first build): the data is committed byte-exact** under `data/openflights/` (about 3.9 MB; `-text` in `.gitattributes` keeps routes.dat's CRLF; `SHA256SUMS` and a licence README beside it) instead of being fetched at build time. Why: reproducible and offline builds, no dependency on GitHub at build time, tests run on the real data. The database stays under ODbL (attributed in the data README, the root README and `get_dataset_info`) while the code is MIT. `scripts/fetch_data.py` verifies the files or refreshes them from the pinned commit.
- **Public-repo hygiene** (the repo starts private and goes public later; git history is permanent, so these hold from the first commit):
  - **Never committed:** `.env` (all keys), the company's assignment brief, internal identifiers (Langfuse project/key ids), local machine paths, personal email.
  - Commits use the GitHub **no-reply** address (repo-local `user.email`).
  - **gitleaks** pre-commit hook (local `.git/hooks/pre-commit`; `make hooks` re-installs it); gitleaks scan of all files to be committed: no leaks (2026-12-20).
  - **MIT** licence.
  - Before going public: run `gitleaks git` over the full history, enable GitHub **secret scanning + push protection**, review `research/` and `docs/` once more.
- **AgentCore-ready:**
  - ports follow the AgentCore Runtime contract (assistant-api **8080** + `/ping`; route-mcp **8000** + `/mcp`);
  - multi-arch (ARM64) images;
  - secrets loaded through `SECRETS_SOURCE`;
  - the `/invocations` adapter is deferred (§15a).
- **Kubernetes-ready:** route-mcp `/healthz` (fastmcp `custom_route`, checked in fastmcp 4.2.10); SSE keep-alive ping (`sse-starlette` 4.0.1); uvicorn graceful-shutdown timeout as a setting; manifests deferred (§15b).
- **UI: Streamlit (kept; decided 2026-12-20).** Alternatives considered (checked on PyPI/GitHub 2026-12-20):

  | Option | Verdict | Why |
  |---|---|---|
  | **Streamlit** 1.68.0 | ✅ **chosen** | The user's requirement. A thin SSE v1 client (2 files) with custom tool-call status boxes, 👍/👎 to `/v1/feedback`, data banner, `/healthz` sidebar |
  | Chainlit 2.12.0 | ✗ | GitHub repo **archived** (last push 2026-09-18), so no maintenance |
  | Open WebUI v0.14.3 | ✗ for the MVP; a **future option** | **Pros:** no UI code; built-in auth/SSO, users, history and feedback (good for a beta). **Against it:** it speaks only OpenAI-compatible APIs, so it would need an extra `openai_compat.py` inbound adapter; tool calls can't be shown as our custom boxes; its background title/tag/follow-up calls would hit the agent unless disabled; feedback stays in its own database; **license forbids changing its branding above 50 end users per rolling 30 days** without an enterprise license |
  | Gradio 6.34.0 | ✗ (fallback) | Viable single-file chat client, but a generic look and no advantage over the planned Streamlit client |
  | React (Vercel AI SDK / assistant-ui) or AG-UI frontends | Production / future | Static hosting and full control, reading the same SSE v1 stream. AG-UI also matches AgentCore's AG-UI protocol (§15a). Too much for the 3h box |

  Swapping the UI later only touches `packages/ui/` (or adds one inbound adapter for Open WebUI); the core, SSE v1 contract, tests and evals stay unchanged.
- **Observability:** OpenTelemetry-first.
  - OTel SDK + OTLP exporter + `opentelemetry-instrumentation-langchain`, plus fastmcp native spans and propagation.
  - The backend comes from standard `OTEL_*` env. Default: Langfuse Cloud EU over OTLP; scores through Langfuse's REST API. **No `langfuse` package.**
  - Keys in `.env`; internal identifiers are kept out of the repo (see public-repo hygiene).

**Review findings: what changed**

| Finding | Resolution |
|---|---|
| F1 | Timebox ≤ 2h45m, parallel critical path, 2h checkpoint, new cut order |
| F2 | 5s timeout through our own `fastmcp.Client` |
| F3 | Stub-server replay instead of `httpx.MockTransport` |
| F4 | `ToolErrorMiddleware` dropped |
| F5 | Node-filtered tokens; error detected on `tool-finished` |
| F6 | `run_limit` + `exit_behavior="error"`; separate model and tool env keys |
| F7 | §17 / `AI_USAGE.md` |
| F8 | §14 presentation, freshness story, ranked beta plan |
| F9 | Country-only lookup |
| F10 | Superseded by OTel-first: LangChain spans nest under the `chat_turn` span through the OTel context; `TurnHandle(trace_id, end())`; nesting covered by the in-memory exporter test |
| F11 | §15 Q3/Q4 expanded |
| F12 | Submission step in phase 5 |
| F13 | Record round 2 in phase 0 |
| F14 | Custom model price instead of OpenRouter cost |
| F15 | Config table; CORS and PII-mask keys removed; `ASSISTANT_MAX_MODEL_CALLS` / `ASSISTANT_MAX_TOOL_CALLS` |
| F16 | SSE transcript in phase 0; eval owned by the assistant-api worker |
| F17 | Ambiguity / not found are normal envelopes |
| F18 | Manual Streamlit loop |
| F19 | Python 3.12, `temperature=0` |
| N1–N7 | `error` naming; adapter kept open; internal IDs out of submitted docs; `include_external_packages`; `sem.locked()`; `make test-minimal`; `python -c` healthchecks + data in the route-mcp image only |

## 20. Risks

| Risk | Mitigation |
|---|---|
| `langchain.mcp` is beta | Exact pin; one adapter file; warning suppressed there; fallback = a small bridge on `fastmcp.Client` |
| `opentelemetry-instrumentation-langchain` with langchain 1.7 / LangGraph 1.3 unverified | Phase-0 spike. Fallback 1: `openinference-instrumentation-langchain`. Fallback 2: the Langfuse LangChain callback in the same adapter (vendor-specific) |
| OTel context across async-generator yields in the SSE response (turn span as parent) | Turn span opened and iterated inside one task; covered by the in-memory exporter test |
| How Langfuse renders OpenLLMetry spans (generation view, usage) | Check in phase 3; Langfuse lists `opentelemetry.instrumentation.langchain` among known scopes |
| DeepSeek reasoning round-trip via ChatOpenAI unverified | Record round 2 in phase 0, before building on it |
| A shared fastmcp `Client` under concurrent turns is unverified | Concurrency test in phase 2. Fallback: one client per turn |
| LangGraph stream format changes | One mapping function, recorded-stream tests, pins |
| Heavier dependencies | assistant-api image only |

## 21. Open questions

1. Start phase 0?
