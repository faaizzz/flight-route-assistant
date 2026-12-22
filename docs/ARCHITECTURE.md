# Architecture

Three small deployables and two wire contracts. Python code is split per service in a **minimal
hexagonal** layout; nothing is shared between services except the two contracts.

## 1. System view

```mermaid
flowchart LR
    B[Browser] --> UI
    subgraph ui[ui: Streamlit :8501]
      UI[thin SSE client<br/>no domain logic]
    end
    subgraph aa[assistant-api :8080]
      HTTP[http_api<br/>FastAPI + SSE]
      CT[ChatTurn use case]
      AG[langchain_agent<br/>create_agent + ChatOpenAI + MCP client]
      HTTP --> CT --> AG
    end
    subgraph rm[route-mcp :8000/mcp]
      MS[mcp_server<br/>fastmcp 4]
      UC[RouteDiscovery use cases]
      OF[openflights adapter<br/>in-memory indexes]
      MS --> UC --> OF
    end
    UI -- "SSE v1 (contract 2)<br/>POST /v1/chat" --> HTTP
    AG -- "MCP streamable HTTP, stateless<br/>(contract 1)" --> MS
    AG -- "OpenAI-compatible<br/>/chat/completions (stream)" --> LLM[(OpenRouter<br/>DeepSeek v4.1 flash)]
    AG -. "OTLP traces (optional)" .-> OT[(any OTLP backend<br/>Langfuse by default)]
    MS -. "OTLP traces (optional)" .-> OT
    HTTP -. "scores (optional)" .-> OT
```

- **Why three services:** Streamlit re-runs its script on every interaction, which does not fit a
  long-lived MCP session or a stream. A separate agent service can be called by curl and by the evals,
  and scaled on its own.
- **The assistant cannot touch the data.** The dataset (committed byte-exact in `data/openflights/`, ODbL, pinned commit with `SHA256SUMS`) is copied from the build context only into the `route-mcp` image, so builds need no network for data. The
  assistant has no file, dataset or external-system access except the LLM API and the MCP tools.
- **Contract 1, MCP:** five typed tools with output schemas (`list_tools` is snapshot-tested).
- **Contract 2, SSE v1:** `token`, `tool_call`, `tool_result`, `final`, `error`; every payload has
  `"v": 1`. A hand-written transcript is in `docs/sse-v1-transcript.jsonl` and is validated against the
  wire models in a test.

## 2. Hexagon per service

Rule: `adapters -> application -> domain`; nothing points outward. Enforced by **import-linter**
(`include_external_packages = true`) with 7 contracts: layers, "the core uses the stdlib only",
"adapters do not import each other" (per service), and "services share no Python code".

```mermaid
flowchart TB
    subgraph route-mcp
      direction TB
      A1[adapters: mcp_server, openflights, otel] --> U1[use_cases: RouteDiscovery, envelope]
      U1 --> P1[ports: RouteData]
      U1 --> D1[domain: normalise, aliases, PlaceIndex, one-stop, distances]
    end
    subgraph assistant-api
      direction TB
      A2[adapters: http_api, langchain_agent, otel_telemetry, langfuse_scores, langfuse_datasets, eval_cli] --> U2[use_cases: ChatTurn, RecordFeedback, RunEvaluation]
      U2 --> P2[ports: AgentRuntime, Telemetry]
      U2 --> D2[domain: Message, TurnEvent]
    end
```

Each framework lives in exactly one adapter file: fastmcp in `mcp_server.py`; LangChain, LangGraph and
the MCP client in `langchain_agent.py`; OpenTelemetry in `otel_telemetry.py` / `otel.py`; the Langfuse
scores API in `langfuse_scores.py`. Ports are `typing.Protocol`s, with no DI framework;
`bootstrap.py` is the composition root.

**Why the port is `AgentRuntime`** (not "language model" plus "tool gateway"): the agent loop is what
LangGraph will own and grow (routing, subgraphs, checkpoints, interrupts). Behind one port, the use
cases, the SSE contract, the UI and the evals do not change when the graph does. The core still
decides turn timeout, cancellation, error policy, telemetry scope and scoring.

## 3. One turn

```mermaid
sequenceDiagram
    participant UI
    participant API as assistant-api (ChatTurn)
    participant AG as langchain_agent
    participant LLM
    participant MCP as route-mcp
    UI->>API: POST /v1/chat {message, history}
    API->>AG: stream(history, message)  [inside chat_turn span, turn timeout]
    AG->>LLM: messages + tool schemas (stream)
    LLM-->>AG: tokens, then tool_call find_direct_routes
    AG-->>UI: token... , tool_call
    AG->>MCP: tools/call (traceparent in _meta, 5 s timeout)
    MCP-->>AG: envelope {status, results, data_notice, ...}
    AG-->>UI: tool_result (ok, summary, latency, data)
    AG->>LLM: messages + tool result
    LLM-->>AG: answer tokens
    AG-->>UI: token... then final {trace_id, usage}
```

- Tokens are mapped only from `AIMessageChunk`s of the `model` node: tool output, middleware messages
  and reasoning are never streamed as answer text.
- Limits: 6 model calls and 10 tool calls per turn (LangChain middleware, `exit_behavior="error"`, so
  a limit becomes an `error` event, not English text posing as an answer), 5 s per tool, 60 s per turn.
- Failures after tokens were sent become a retryable `error` event; the UI shows a Retry button.
- Ambiguity and "not found" are **normal tool results** (`status: ambiguous | not_found` with
  candidates), so the model and the UI both see the candidates. Tool errors are only for invalid input.

## 4. The tool envelope (route-mcp)

Every tool returns `{status, results, result_count, truncated, data_notice, dataset_version,
snapshot, warnings, candidates?, resolved?, totals?}`. Only `list_destinations` sets `totals`.

| Tool | Purpose |
|---|---|
| `find_airports(query?, country?, limit)` | by IATA/ICAO, city, name or country; ranked by match type, then traffic |
| `find_direct_routes(origin, destination, airline?, limit, origin_country?, destination_country?)` | direct routes; a city expands to its airports; grouped per airport pair with airlines, codeshare flag and a confidence note |
| `list_destinations(origin, countries?, airline?, limit, origin_country?)` | every direct destination airport of an origin, without naming one ("where can I fly from X", "X to South America" via `countries`, "how many destinations"); one row per destination airport with the origin airports and airlines serving it (codeshare-only listed apart); `totals` (destination count, country count, count per country) is exact even when `truncated`; limit up to 300 |
| `suggest_alternative_routes(origin, destination, max_results, ...)` | one stop via a hub, ranked by detour ratio then airline count; "connection not verified" |
| `get_dataset_info()` | source, ODbL license, snapshot dates, load counts, limitations |

Place resolution (pure domain code): normalise (accents, `ß ø æ ł`, `St.`), IATA code, curated aliases
(native names, the data's odd spellings such as `Duesseldorf`, metro groups, false friends such as the
data's Australian "Roma"), exact city, airport-name match, then a `difflib` fuzzy fallback that
returns candidates and never auto-picks. A city name that matches several **places** (grouped by
country and a 100 km metro radius) is `ambiguous` unless one place has at least 20 times the
traffic of the next (London beats London, Ontario; Portland, Oregon does not beat Portland, Maine).

Data loading joins route endpoints by **airport id first**, then IATA, then ICAO. This matters: the
2014 routes say `IST` for Atatürk, which the newer airport table files under `ISL`, while it gives `IST`
to the new airport with no routes. Joining by IATA alone would silently attach 719 Istanbul routes to
the wrong airport.

## 5. Observability (OpenTelemetry first)

```mermaid
flowchart LR
    R[POST /v1/chat span<br/>FastAPI] --> T[chat_turn span<br/>session, input, output]
    T --> G[LangGraph / model / tool spans<br/>opentelemetry-instrumentation-langchain, gen_ai.*]
    G --> C[MCP client span<br/>traceparent in _meta]
    C --> S[route-mcp server span<br/>fastmcp native telemetry]
```

- One trace across both services; the `chat_turn` trace id is the `trace_id` in the SSE `final` event
  and what a 👍/👎 attaches its score to.
- Backend = `OTEL_*` environment variables (Langfuse by default; any OTLP backend works).
- Scores, eval datasets and the prompt copy are the only vendor-specific parts (OTel has none of these):
  three small optional adapters post to Langfuse's public REST API. There is no `langfuse` package.
- Every live turn gets cheap scores computed in code from its events (`TURN_SCORERS`), sent in a
  background task after the stream ends: `turn_outcome`, `tool_budget_exhausted`, `codes_grounded`
  (airport codes in the answer appear in the tools, the history or the question) and `preamble_leak`.
  A 👎 can add a reason as the score comment. Score ids are stable, so a resend updates the score.
- `make eval` runs through the same `ChatTurn`, in environment `evaluation`. Cases are synced to a
  Langfuse dataset, and each trial is one experiment, linked through `langfuse.experiment.*` span
  attributes, so prompt and model versions can be compared.
- The system prompt is copied to Langfuse prompt management at startup (label = environment), and each
  generation span carries its prompt name and version. Git stays the source of truth: the app never
  reads the copy, and a failed sync only logs a warning.
- No endpoint configured: no SDK provider is installed, spans are no-ops, nothing changes for users.
- Export is batched and asynchronous; exporter errors are logged and never fail or slow a turn.

## 6. Reliability and scaling (what is built)

Both backends are stateless between requests (the client sends the history), so several copies can run.
Startup order via healthchecks (`python -c`, no curl in slim images); SSE keep-alive ping every 15 s;
uvicorn graceful shutdown (75 s) so streams finish on SIGTERM; a per-instance concurrency limit that
answers 429; non-root images with a read-only root filesystem; multi-arch images.

## 7. Deployment paths (designed for, not built)

Same images everywhere; see [PLAN.md §15a/§15b](../PLAN.md) for the full mapping.

- **Kubernetes:** one Deployment and Service per backend; probes `/ping` and `/healthz`; HPA on
  in-flight turns (not CPU) for assistant-api; ingress with buffering off and a long read timeout;
  NetworkPolicy so only assistant-api reaches route-mcp; OTel Collector for fan-out.
- **AWS Bedrock AgentCore Runtime:** route-mcp already speaks the MCP-runtime contract (port 8000,
  `/mcp`, stateless); assistant-api already has port 8080 and `/ping`, and needs one small
  `/invocations` adapter; ARM64 images are built by `make images`; secrets move to a vault through
  `SECRETS_SOURCE`.
