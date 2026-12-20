# Review of v3 PLAN.md

## Verdict

The plan is sound in shape. It has a real MCP boundary, three deployables, the data notice in every tool result, and it honours all of the user's fixed decisions. The framework choices hold up against the wheels: `langchain.mcp.MCPAdapter`, `MCPToolArtifact`, the middleware classes, the `messages` + `tools` stream modes, Langfuse `CallbackHandler(trace_context=...)` and fastmcp `http_app(stateless_http=...)` all exist. Where it falls short:
1. **Timebox and scope:** it budgets 3h15m against a 3h limit, and the cut order spares the heavy optional work (Langfuse, feedback, eval CLI, 429 handling).
2. **Wrong API details:** a handful of claims would bite during implementation. The MCP timeout is really 300s unless you pass your own `Client`. `ToolErrorMiddleware` needs `on_error` and is redundant anyway. MCP tool errors arrive as `tool-finished`, not `tool-error`. `ModelCallLimitMiddleware` with the default `exit_behavior="end"` streams an English "limits exceeded" message to the user. The `httpx.MockTransport` test plan does not fit openai 3.x, which uses `httpx2`.
3. **Thin presentation prep:** the deliverables the presenter needs are under-planned: a presentation outline with timing, a data-freshness and prioritization story, and the AI-usage explanation.

No blockers. Fix the 8 majors before phase 0.

---

## Requirements traceability (Technical_Case_Study_OpenFlights.md, line by line)

C = covered, P = partial, M = missing.

| # | Source (quote) | PLAN.md § | Status | Justification |
|---|---|---|---|---|
| R1 | "aims to launch an **internal beta within 2 weeks**" | §8, §14 | P | Deferred items and evolution are listed, but there is no 2-week beta framing (what ships for beta, in what order). |
| R2 | "Other teams … (live schedules, pricing, booking …) are **not available**" | §1, §4 Safety, §5 prompt | C | No such tools. The prompt forbids times, prices and availability. |
| R3 | "validate whether a conversational route-discovery experience is valuable" | §6 👍/👎, §7 `user_feedback` | C | Feedback scores capture whether users find it valuable. |
| R4 | "**avoid assumptions that would make future expansion unnecessarily hard**" | §3, §5 `AgentRuntime`, §14 | C | Ports, separate MCP service, SSE contract kept stable while the graph changes. |
| R5 | "design and implement an **LLM-facing tool layer, preferably using MCP** … **safely and cleanly**" | §4 | C | fastmcp 4 server, typed tools, read-only and bounded, strict schemas. |
| R6 | "Not primarily evaluated: ingestion, data modelling, scraping, pipelines" | §4 openflights.py, §8 | C | In-memory parse of pinned `.dat` files, no pipeline. |
| R7 | "Use the OpenFlights airport, airline, and route datasets" | §4, §15 (pinned commit) | C | |
| R8 | "route dataset is **historical** … must not be treated as live … UX **and production discussion** should make it clear" | §4 envelope `data_notice`, §6 banner, `get_dataset_info`, §5 prompt | P | The UX is covered thoroughly. The production discussion has no data-freshness or "real schedule source" story (§8 only says "pinned"). |
| R9 | "working coded prototype" | §12 | C | |
| R10 | "1. An AI/LLM-facing assistant or agent layer" | §5 | C | |
| R11 | "2. A **separate** route-discovery capability exposed through an MCP server" | §2, §4 | C | Separate service and image. |
| R12 | "3. A **clean integration boundary**" | §2 (two wire contracts), §3 | C | |
| R13 | "assistant itself **must not directly load files, query datasets, or call external systems** … only through the defined tool boundary" | §1, §2, §3 rule 3, §11 | C | Separate deployable, no shared package, dataset only in route-mcp. Make sure the multi-stage Dockerfile copies the data into the `route-mcp` target only (nit, see N7). |
| R14 | "Focus on a strong route-discovery MVP while designing for future extensibility" | §12 cut order | P | The cut order spares the heavy extras, so the MVP is not protected first (F1). |
| R15 | Be ready to explain: "What you implemented" | §12 phase 5 docs | C | |
| R16 | "What you intentionally deferred" | §8 "Deferred" | C | The list is unranked (see R29). |
| R17 | "How your tool boundary works" | §2, §4, docs/ARCHITECTURE.md | C | |
| R18 | "How the design could evolve beyond route search" | §14 | C | |
| R19 | "What would be needed to make this production-ready" | §8, §14 Security | P | Scattered across sections. No consolidated checklist (authN, rate limits, SLOs/alerts, data freshness, eval in CI, cost controls, incident runbook). |
| R20 | "Find airports by **city, country, IATA code, or airport name**" | §4 `find_airports` | P | `query` is required and the match order is "IATA, ICAO, city, name". Country is only an optional filter, so "airports in Portugal" has no clean path (F9). |
| R21 | "Find **direct routes** between **airports or cities**" | §4 `find_direct_routes` | C | A city expands to all its airports. Ambiguity returns candidates. |
| R22 | "**Explain limitations of the data** and avoid presenting historical route data as live availability" | §4, §5 prompt, §6, `get_dataset_info` | C | |
| R23 | "Return **structured, user-friendly responses**" | §4 envelope, §5 prompt (answer line, table, footer), §6 tool status boxes | C | |
| R24 | "*Optionally* suggest simple **alternatives**" | §4 `suggest_alternative_routes` | C | One-stop via a hub, marked "connection not verified". |
| R25 | "tool interface should be **simple, typed where possible, and independently testable**" | §4 (Pydantic I/O, 4 tools), §9 (in-memory fastmcp client, domain tests) | C | |
| R26 | Q1 "What **boundaries** would you introduce between the current route-search capability and future capabilities?" | §14 Capability boundaries | C | One MCP service per capability plus a gateway/registry. |
| R27 | Q2 "Would you use **tool calls, service APIs, events, queues, agent-to-agent** …? Why?" | §14 Patterns | C | Sync MCP for reads, events/queues for long or side-effecting work, A2A only when a domain needs its own loop. |
| R28 | Q3 "How would you keep future extensions **observable, secure, and independently testable**?" | §14 Security, §7, §16 risk 2 | P | Security is covered. Observability across services is deferred (`_meta`/trace propagation). Independent testability of future services (contract tests, schema-snapshot CI, per-service evals) is not discussed (F11). |
| R29 | Q4 "What would need to change … to **multiple specialized AI-enabled services**?" | §14 LangGraph path, A2A, gateway | P | Lists the patterns, but not what *changes*: service-to-service auth, distributed tracing, tool-schema versioning, failure isolation, ownership (F11). |
| R30 | Presentation: "must **not exceed 30 minutes**" with 3 × ~10 min sections | §10 `docs/presentation.md`, §12 phase 5 | M | No outline, no timing, no demo script. Phase 5 gives docs and the presentation 30 min combined (F8). |
| R31 | §1 Demo: "how the system retrieves route information" | §6 tool status + JSON expander | C | Tool calls are visible in the UI, which suits the demo. |
| R32 | §2 Architecture: "boundaries, data access/integration design, orchestration, key decisions" | §2–§5, §15 | C | |
| R33 | §3 "Reliability, scaling, **data freshness**, future extensibility, evaluation, and **what to prioritize next**" | §8, §9, §14 | P | Reliability, scaling and evaluation are covered. Data freshness is missing, and there is no ranked "next" list (F8). |
| R34 | Deliverable: "Runnable code or a working prototype demo" | §11, §12 | C | |
| R35 | Deliverable: "**Short setup instructions**" | §12 phase 5 "README runs from a fresh clone" | P | README content is not specified: prerequisites, `.env` from the example, `make up`, how to run without Langfuse, troubleshooting. Easy to fix. |
| R36 | Deliverable: "Architecture explanation or diagram" | §2 diagram, `docs/ARCHITECTURE.md` | C | |
| R37 | Deliverable: "Brief notes on tradeoffs, limitations, and next steps" | `docs/TRADEOFFS.md`, §8 | C | |
| R38 | "Submit **at least 24 hours before the interview**" | none | M | No submission step or delivery form. v3 is not a git repo yet (F12). |
| R39 | "frameworks … intentionally **not prescribed**"; "reason about **tradeoffs and prioritization**" | §15 decisions log, §5 port rationale | C | |
| R40 | "A fully production-ready system is **not** expected"; "MVP scope vs. future evolution" | §8 "minimal versions", §14 | P | The plan builds many production touches (semaphore/429, graceful drain, PII masking, CI job) that the brief says are not expected (see "Beyond requirements"). |
| R41 | AI tools: "be ready to explain **where they helped**, **which technical decisions you validated yourself**, **which parts reflect your own judgment**" | §13 delegation, §15 "Checked …" notes | M | Nothing is planned to capture this. It matters more here because the build is delegated to Sonnet workers (F7). |
| R42 | "Spend **no more than 3 hours** on implementation **and preparation**" | §12 "about 3h15m" | P | Over budget, and the 3h must also cover presentation prep (F1). |
| R43 | "If you run out of time, prioritize a **minimal working route-discovery flow with a clean MCP tool boundary** over adding more features" | §12 cut order / never-cut | P | Never-cut is right (MCP boundary, notice, streaming). But the cut order only drops small items. Langfuse, feedback, eval CLI, 429, CI and import-linter are never on the list (F1). |

### Plan items beyond the requirements

| Item | Where | Judgement for a 3h box |
|---|---|---|
| Langfuse tracing + scores | §7 | **Justified** (user decision; strong talking point for "observable"). Keep it to the handler + `create_score` and make it the first thing cut. |
| 👍/👎 feedback → score | §5, §6 | **Justified-lite** (serves R3). Cut-able. |
| `RunEvaluation` + eval CLI + `EVAL_MIN_PASS_RATE` gate + Langfuse eval scores | §5, §9 | **Partly creep.** A tiny eval (8–10 cases, plain pytest marker, console report) covers the "evaluation" talking point. The gate and Langfuse scores are extras. |
| import-linter contracts | §3 | **Justified** (cheap, proves the hexagonal claim the user asked for). |
| `get_dataset_info` tool | §4 | **Justified** (data honesty, R22). |
| ICAO match, airline filter, detour-ratio ranking | §4 | Justified (small). |
| SSE `"v":1`, prompt versioning, pinned dataset + sha256 | §5, §8 | Justified (near-free, good talking points). |
| Multi-stage Dockerfile, non-root, healthchecks, `depends_on: service_healthy` | §11 | Justified (cheap, needed for a one-command demo). |
| Recorded-stream adapter test with mock transport | §9 | Justified but costly. Replace with a stub server if the `httpx2` client injection fights back (F3). |
| Concurrency semaphore → 429 + `Retry-After` | §8 | **Scope creep.** Talking point only. |
| Graceful drain ("finish running streams") on shutdown | §8 | **Scope creep.** `telemetry.flush()` is enough. |
| PII masking (`LANGFUSE_MASK_PII`) | §7 | **Scope creep.** There is no PII in this domain. Talking point. |
| CORS origins | `.env.example` | **Scope creep / wrong.** Streamlit calls the API server-side, so CORS is unneeded. |
| `LLM_FALLBACK_MODELS` via `extra_body` | §5, §8 | Justified (no code). |
| stdio transport, MCP Inspector compose profile | §4, §11 | Creep, already first in the cut order. Fine. |
| CI job `test-minimal` | §7 | **Creep.** No CI exists in the layout. Keep `make test-minimal` only. |
| "Reload tools on connection failure" | §8 | **Unneeded:** tools reconnect on every call (see N2). |

---

## Findings (most severe first)

| # | Sev | Section | Finding | Evidence | Fix |
|---|---|---|---|---|---|
| F1 | major | §12, R14/R42/R43 | Over the 3h timebox (25+50+55+15+20+30 = 195 min), and the timebox includes presentation prep. The cut order spares the heavy optional work. | Plan L269 "Phases (about 3h15m)"; L280 cut order lists only scorer/stdio/Inspector. | Target ≤ 2h45m with a **2h checkpoint**: compose up, Berlin→Lisbon streamed in the UI. Cut order: Langfuse → feedback → eval gate/Langfuse scores → 429/drain → adapter mock-stream test → Inspector/stdio. "Works without Langfuse" survives by default. |
| F2 | major | §5, §8 "MCP client timeout (5s)" | `MCPAdapter(url)` builds its own client with a **300 s** timeout. The plan's 5 s is never applied. | `langchain/mcp/adapter.py:82` `_DEFAULT_TIMEOUT_SECONDS = 300`, `:205`; docstring `:161-164` "pass `MCPAdapter(Client(target, timeout=...))`". | `MCPAdapter(fastmcp.Client(MCP_URL, timeout=ASSISTANT_TOOL_TIMEOUT_SECONDS))`. A timeout then becomes an error `ToolMessage` (`tools.py:143-147`). |
| F3 | major | §9 adapter test | `httpx.MockTransport` will not intercept ChatOpenAI: `langchain-openai` 1.8.11 needs `openai>=2.45`, latest openai is 3.74.1, and it depends on **httpx2**, not httpx. | PyPI: `openai 3.74.1 requires httpx2<3,>=2.12.0`; `langchain-openai 1.8.11 requires openai>=2.45.0`. `langchain/mcp/tools.py:15` also imports `httpx2`. | Inject `http_async_client=httpx2.AsyncClient(transport=httpx2.MockTransport(...))` (**unverified** that langchain-openai accepts an httpx2 client), or pin `openai<3`, or serve the `.sse` from a 15-line local stub and point `base_url` at it (simplest, transport-agnostic). |
| F4 | major | §5 middleware, §8 "Tool failures" | `ToolErrorMiddleware` **requires** `on_error`/`aon_error` (else `ValueError`). It is also redundant: `langchain.mcp` already converts MCP `isError` results, timeouts and transport failures into `ToolMessage(status="error")` inside the tool, so the middleware never sees them. | `middleware/tool_error.py:84-112` ("requires `on_error` and/or `aon_error`"); `mcp/tools.py:166-174, 355-359, 369` `handle_tool_error=_handle_mcp_tool_error`. | Drop `ToolErrorMiddleware`. Let anything that still escapes become `Failed` in `ChatTurn`. Fix the §8 sentence. |
| F5 | major | §5 `astream` → TurnEvent mapping | (a) An MCP tool error arrives as a **`tool-finished`** event whose `output` is a `ToolMessage` with `status="error"` and `artifact=None`, **not** `tool-error`. (b) `messages` mode also emits ToolMessages and middleware-injected AIMessages, not only LLM tokens. | `langchain_core/tools/base.py:1253-1266` (handled error → `on_tool_end`); `langgraph/pregel/_tools.py:163-200`; `pregel/_messages.py:250-277` (emits messages found in node outputs); `mcp/tools.py:231-237` (error → no artifact). | Map `tool-finished` to `ToolFinished(ok = output.status != "error")`, with the summary from `output.artifact["structured_content"]` when present. Emit `Token` only for `AIMessageChunk` where `metadata["langgraph_node"] == "model"`. |
| F6 | major | §8 limits, `.env` | `ModelCallLimitMiddleware(6)` doesn't say whether that is `thread_limit` or `run_limit`. With the default `exit_behavior="end"`, it appends `AIMessage("Model call limits exceeded: run limit (6/6)")`, which streams to the user as the answer. | `middleware/model_call_limit.py:126-131` (init), `:199-205` (AIMessage on end); `tool_call_limit.py:202-208` (keyword-only; default `"continue"`). | `ModelCallLimitMiddleware(run_limit=6, exit_behavior="error")`, then map `ModelCallLimitExceededError` to `error{code:"limit_exceeded", retryable:false}`. `ToolCallLimitMiddleware(run_limit=10)` (default `continue` is fine). Add an env key for 10. Note: 6 model calls is 5 tool rounds, while the env key is named `ASSISTANT_MAX_TOOL_ROUNDS`. |
| F7 | major | R41, §13/§15 | The AI-usage explanation the assignment asks for is not planned, even though the build is delegated to AI workers. | Case study: "be ready to explain where they helped, which technical decisions you validated yourself …". PLAN has no item. | Add `docs/AI_USAGE.md` (or a TRADEOFFS section), filled as you go: worker briefs, what was checked by hand (wheel inspection, live OpenRouter stream, the findings here), and your own decisions (three services, port choice, MCP stack). |
| F8 | major | R30/R33/R19/R1, §10 `presentation.md` | No presentation outline or timing, no demo script, no data-freshness story, no ranked "next" list, no 2-week beta path. 30 min of phase 5 is shared with docs and eval. | Plan L278; §8 "Reproducible data" only. | Add a §-outline now: Demo 10' (3 scripted questions: direct, city→city ambiguous, no-direct → alternatives), Architecture 10', Productionization 10'. Add freshness (licensed schedule source, refresh job + `dataset_version`, staleness in the notice) and a ranked top-5 for the beta. |
| F9 | minor | R20, §4 `find_airports` | Country lookup is only a filter, and `query` is required, so "airports in Portugal" is awkward. | Plan L103 "`query (1–100)`, `country?` … Matches IATA …, ICAO, city, name". | Make `query` optional when `country` is given, or add country to the match order. Add one test. |
| F10 | minor | §5/§7 Langfuse nesting | `CallbackHandler` takes `trace_context` per **instance** (so it is built per turn). Passing only `trace_id` makes the LangChain root a sibling of the turn span, not nested under it. Relying on the current OTel context instead is fragile across async-generator yields in an SSE response (**unverified**). The `Telemetry.turn()` protocol also has no way to set the turn's output. | `langfuse/langchain/CallbackHandler.py:128-150` (`trace_context={"trace_id", "parent_span_id"}`), `:279-285` (explicit context wins; otherwise current span). | `callbacks_for(ctx) -> list` factory from the Langfuse adapter, using `trace_context={"trace_id": ctx.trace_id, "parent_span_id": <turn span id>}`. Let `turn()` yield a handle with `end(output, usage)`. |
| F11 | minor | R28/R29, §14 | Q3 and Q4 are only half answered: no contract or schema-snapshot tests per future MCP service, cross-service tracing deferred, nothing on what changes with multiple services (service auth, schema versioning, failure isolation, ownership). | §14 bullets; §16 risk 2. | Add 4–5 bullets to §14 with exactly these. |
| F12 | minor | R38 | No submission step (24 h before) and no delivery form. v3 is not a git repo. | Assignment Deliverables; environment: not a git repo. | Phase 5: `git init`, clean history, push or zip, and a deadline reminder. |
| F13 | minor | Risk: reasoning model round-trip | The fixture covers only round 1 (reasoning + tool call). It is **unverified** whether DeepSeek via OpenRouter needs `reasoning`/`reasoning_details` echoed back on round 2, and whether ChatOpenAI drops `delta.reasoning` (no langchain-openai wheel to inspect). | `research/…sse`: 9 `"reasoning"` deltas, 8 `"reasoning_details"`, `finish_reason:"tool_calls"` twice. | Record the full 2-round stream in **phase 0** (5 min). It confirms ChatOpenAI is enough before the worker builds on it. |
| F14 | minor | §7 table "cost (from OpenRouter)" | OpenRouter's `usage.cost` is a non-standard field. The Langfuse callback records token usage, and cost needs a Langfuse model price (**unverified** that ChatOpenAI keeps `cost`). | `.sse` final chunk `"usage":{…,"cost":0.0000684,…}`. | Drop the claim, or define a custom model price in Langfuse. `final.usage` also needs `ChatOpenAI(stream_usage=True)` (`LLM_STREAM_USAGE`). |
| F15 | minor | Config consistency | Several `.env` keys have no home in the plan: `LLM_PARALLEL_TOOL_CALLS`, `LLM_STREAM_USAGE`, `LLM_HTTP_REFERER`/`LLM_APP_TITLE` (→ `default_headers`), `LLM_TIMEOUT_SECONDS`, `ASSISTANT_MAX_HISTORY_MESSAGES`, `ASSISTANT_CORS_ORIGINS` (unneeded), `LANGFUSE_MASK_PII` (not a Langfuse env var; needs a custom `mask=` fn), `ROUTE_MCP_TRANSPORT`, plus the missing tool-call limit (10). | `.env.example`; `langfuse/_client/client.py:223` (`mask` param). | Add a config table to §5, drop CORS, add `ASSISTANT_MAX_TOOL_CALLS=10`. |
| F16 | minor | §12 vs §13 | The phase table sums sequentially, but delegation runs phases 1, 2 and 4 in parallel. `RunEvaluation`/`eval_cli` has no owner. The UI worker codes "against recorded SSE fixtures" that only exist after phase 2. | Plan L273-278, L286-290. | State the wall-clock critical path. Produce a hand-written SSE v1 transcript in phase 0. Assign `RunEvaluation` to the assistant-api worker. |
| F17 | minor | §4 ambiguity as tool error | `AmbiguousLocation` → tool error → `isError`, so `langchain.mcp` raises before building the artifact. The structured candidates never reach the UI. | `mcp/tools.py:231-232`. | Return ambiguity as a normal envelope (`status:"ambiguous"`, `candidates`). Keep tool errors for invalid input only. |
| F18 | minor | §6 Streamlit | Interleaving `st.status` boxes inside `st.write_stream` is **unverified**. `write_stream` expects a generator of text and objects. | Plan L177. | Use a manual loop with an `st.empty()` text placeholder plus `st.status` per tool event, without `write_stream`. |
| F19 | minor | Determinism / runtime | No Python version is pinned (langchain needs ≥3.11). No `temperature`, so the eval pass rate will wobble. | `langchain-1.7.0 METADATA`: `Requires-Python >=3.11`. | Pin Python 3.12 in `pyproject`/Docker. Use `temperature=0` for eval runs. |
| N1 | nit | §2 vs §5 | The SSE event is named `err` in the diagram and `error` in §5. | Plan L36 vs L157. | Use `error`. |
| N2 | nit | §8 "reload tools on connection failure" | Each tool reconnects on every call (`async with client`), so reloading is unnecessary. Without an outer connection held open, each call also does a fresh MCP handshake. | `mcp/tools.py:349`; `adapter.py:245` ("tools stay callable after this adapter's context exits"). | Enter the adapter in the FastAPI lifespan, keep it open, and drop "reload". |
| N3 | nit | §15 | The Langfuse project id and key name are in a document that will be submitted. | Plan L318. | Remove them before submission. |
| N4 | nit | §3 rule 3 | import-linter only forbids third-party packages with `include_external_packages = true`. | Plan L61. | Set it in the config. |
| N5 | nit | §8 429 | `asyncio.Semaphore` has no non-blocking acquire. | Plan L217. | Check `sem.locked()` and return 429, or cut the feature (F1). |
| N6 | nit | §7 "CI job `test-minimal`" | No CI in the layout. | Plan L193 vs §10. | Say `make test-minimal`. |
| N7 | nit | §11 | Slim images have no `curl` for healthchecks. The dataset must be copied only into the `route-mcp` target (R13). | Plan L263. | Use `python -c` healthchecks. Copy the data in the route-mcp stage only. |

---

## Verified OK

- `langchain.mcp` exports `MCPAdapter`, `MCPToolArtifact`, `as_langchain_tool` and emits a `LangChainBetaWarning` on import (`mcp/__init__.py:19-38`). `MCPAdapter(target)` accepts an http(s) URL string or a prebuilt `fastmcp.Client`. `list_tools()` returns async `StructuredTool`s with `response_format="content_and_artifact"` (`adapter.py:181-249`, `tools.py:362-370`).
- The artifact is `MCPToolArtifact{structured_content}` (`tools.py:83-93, 234-237`) and reaches the `ToolMessage.artifact` (`langchain_core/tools/base.py:1391-1425`).
- §16 claim: tools are called **without per-call `_meta`**: `client.call_tool(tool.name, arguments, raise_on_error=False)` (`tools.py:354`).
- MCP errors, timeouts and transport failures become error `ToolMessage`s the model can recover from (`tools.py:128-174`).
- `create_agent(model, tools, *, system_prompt, middleware, checkpointer, …)` signature (`agents/factory.py:838-855`).
- `ModelCallLimitMiddleware`, `ToolCallLimitMiddleware`, `ToolErrorMiddleware`, `HumanInTheLoopMiddleware`, `PIIMiddleware`, `ModelFallbackMiddleware`, `ModelRetryMiddleware` all exist (`middleware/__init__.py`).
- LangGraph `StreamMode` includes `"messages"` and `"tools"` (`langgraph/types.py:133-147`). `tools` emits `tool-started` / `tool-output-delta` / `tool-finished` / `tool-error` keyed by `tool_call_id` (`pregel/_tools.py:154-200`). Combining modes in one `astream` call attaches both handlers (`pregel/main.py:2983-2998`).
- `langfuse.langchain.CallbackHandler` exists in 5.3.0, and `trace_context={"trace_id", "parent_span_id"}` sets a custom trace id and parent (`CallbackHandler.py:128-150`). Session and tags go through `metadata` keys `langfuse_session_id` / `langfuse_tags` (`:478-502`). `create_score`, `flush`, `shutdown`, `create_trace_id` and `sample_rate`/`LANGFUSE_BASE_URL` env all exist (`_client/client.py`). `cloud.langfuse.com` is the EU default.
- fastmcp 4.2.10: `http_app(path, …, stateless_http=…, transport="http")` (`server/mixins/transport.py:428-444`). `ToolError` exists, and `mask_error_details` is a server option (`server/server.py:518, 1950`). `output_schema` derived from the return type gives structured content (`tools/function_tool.py:391-415`). Host/Origin protection defaults to off for non-loopback binds, so Docker service names work (`settings.py:282`, `transport.py:69`).
- Dependencies: `langchain 1.7.0` → `langgraph>=1.3.2,<1.4`, `langchain-core>=1.9.4`, `[mcp]` → `fastmcp>=4.0.11`, `[openai]` → `langchain-openai`. `fastmcp 4.2.10` = `fastmcp-slim[client,server]` → `mcp>=2.3,<3` (latest mcp 2.4.0). `langchain-mcp-adapters 0.3.2` requires `mcp<2`, so the plan's reason to avoid it holds. `langchain-openai` 1.8.11 exists (`~=1.8` OK).
- The recorded stream matches §15: tool-call arguments in chunks, `finish_reason:"tool_calls"` twice, usage with `cost` and `reasoning_tokens`.
- **Unverified** (no wheel or not run): ChatOpenAI `extra_body`/`stream_usage`/handling of `delta.reasoning`, its acceptance of an httpx2 client, OpenRouter `models` fallback, Streamlit `write_stream` + `st.status` interleaving, OTel context propagation fastmcp → route-mcp, Starlette 1.x `TestClient` transport, whether a shared fastmcp `Client` is safe under concurrent turns.
