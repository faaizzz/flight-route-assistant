# Trade-offs, limitations and deviations

## Implemented

- **route-mcp:** five typed tools over the OpenFlights data, one result envelope with a data notice in
  every result, place resolution (accents, aliases, ambiguity, fuzzy candidates), one-stop
  alternatives, a loader with load-time checks and an id-first join, `/healthz`, stdio or HTTP transport.
- **assistant-api:** `ChatTurn` use case (timeout, cancellation, error policy), the LangChain agent
  behind the `AgentRuntime` port, SSE v1 with keep-alive, feedback, health, 429, graceful shutdown.
- **ui:** Streamlit client with streaming tokens, a status box per tool call, feedback buttons, example
  questions, a permanent historical-data banner and a data-limits panel.
- **Observability:** OpenTelemetry traces across both services (optional), Langfuse scores (optional),
  identical behaviour with both off.
- **Quality:** 130+ tests (domain, use cases, adapters, the real agent against a replayed LLM stream,
  tracing, nothing-configured mode), import-linter, ruff, a smoke script, a behavioural eval.
- **Packaging:** one multi-stage multi-arch Dockerfile, compose with healthchecks, non-root and
  read-only containers, the dataset only in the route-mcp image.

## Decisions that changed the plan

- **The dataset is committed, not downloaded at build time** (`data/openflights/`, about 3.9 MB). The
  plan first said "fetched at build time, never committed". Committing it gives reproducible, offline
  builds (nothing to fetch from GitHub, the pinned bytes are the bytes in git, with `SHA256SUMS`), and
  lets every test run on the real data instead of a slice. Cost: 3.9 MB in git history. Licence: the
  data stays under ODbL 1.0 (attribution and share-alike if redistributed or adapted) while the code is
  MIT; `data/openflights/README.md` records source, commit, snapshot dates and licence, and `-text` in
  `.gitattributes` keeps `routes.dat` byte-exact (CRLF). `scripts/fetch_data.py` is an optional
  verify/refresh tool.

## Deferred (on purpose, cheapest to add first)

| Item | Why deferred | Where it plugs in |
|---|---|---|
| Authentication, per-user rate limits | internal prototype | ingress/SSO in front of the UI; JWT on the API |
| Live or licensed schedule data | outside the brief | another `RouteData` adapter |
| Server-side sessions | the client holds the history; keeps backends stateless | LangGraph checkpointer in `langchain_agent.py` |
| AgentCore `/invocations` adapter, Kubernetes manifests | designed for, see PLAN §15 | one inbound adapter file; `deploy/k8s/` |
| Secrets manager | `SECRETS_SOURCE` has only `env` (others raise) | `load_secrets()` in `config.py` |
| OTel metrics and logs, Collector | traces were the priority | env config plus a Collector |
| Static frontend replacing Streamlit | Streamlit meets the brief | reads the same SSE v1 stream |
| "Airports near X" (haversine), RAG | not needed for the brief; RAG would only matter for unstructured sources | new tool; a separate `search_knowledge` service |
| Streaming of model reasoning | not useful to users | never forwarded on purpose |

## Next steps (ranked, for a 2-week internal beta)

1. Deploy (container plus auth) behind SSO for internal users.
2. A calibrated LLM judge for groundedness on live turns, checked against human labels before use.
3. Weekly review of 👎 and ungrounded traces; every confirmed failure becomes an eval case.
4. Fuzzy/alias resolution driven by logged failures.
5. A data-freshness spike with a real schedule provider (the most important production gap: a licensed
   feed such as OAG, Cirium or airline APIs behind the `RouteData` port, with a scheduled refresh job).

## Known limitations

- **The data is old.** Routes are from about June 2014. The assistant says so everywhere, but it cannot
  tell what flies today. BER is missing; airline `active` flags are unreliable.
- **LLM behaviour is not deterministic.** Even at `temperature=0` the answers vary, so each eval case
  runs three times and critical cases must pass every time. The checks look at tool results and at
  known wrong phrasings; they do not prove that every sentence is supported. Live answers have
  contained unsupported claims (such as "Tegel has no routes") that an earlier 10-case eval passed.
  The data notice therefore also travels in every tool result and in the UI banner.
- **Ambiguity rule is a heuristic.** A city name is auto-resolved only if one place has 20 times the
  traffic of the next. Names with a dominant place get a warning that lists the others.
- **One stop is not a connection.** Alternatives only mean "both legs existed in the data"; no
  schedules, layover times or minimum connection times.
- **Per-instance limits.** The 429 limit and the shared MCP connection are per process; Kubernetes
  balances connections, not requests, so calls stick to one route-mcp pod per connection.
- **Large tool results.** The model receives the whole envelope (about 1.5k tokens for a typical
  answer); fine at this scale, trim fields if cost matters.
- **Verification scope.** Built and run on macOS (Apple Silicon) with Docker Desktop. The `linux/amd64`
  route-mcp image was built once under emulation (it built; it was not run); Windows and native Linux hosts were not available, so
  the cross-platform claims rest on Docker, uv, `pathlib`/UTF-8 code, `.gitattributes` and no
  shell-only assumptions, not on a test run there.
- **Code size.** The plan targeted about 900 lines of application code. The result is about 1,900
  lines of code (excluding blank lines, comments and docstrings; route-mcp 890, assistant-api 790,
  ui 225), plus about 1,500 lines of tests. A minimalism pass removed duplication (shared match tiers,
  a data module for aliases, table-driven settings), but the feature list in the plan (four tools,
  resolver, loader, SSE API, OTel, scores, eval, UI) did not fit in half of that.

## Deviations from plan

| # | Plan said | What happened | Why |
|---|---|---|---|
| D1 | OTel spike with LangChain 1.7 / LangGraph 1.3 | **Works.** `opentelemetry-instrumentation-langchain` 0.64.1 emits `invoke_agent`, `execute_task`, `ChatOpenAI.chat` and `execute_tool` spans with `gen_ai.*` attributes under our `chat_turn` span. No fallback needed. | Verified 2026-12-20 |
| D2 | DeepSeek reasoning round-trip unverified | **Works.** `ChatOpenAI` does not echo `reasoning` back; OpenRouter accepts round 2; stream recorded in `research/`. Also: `langchain.mcp` sends tool results to the model as a list of text blocks, which the provider accepts. | Recorded with the real model |
| D3 | Ambiguity: a place wins if it has at least 10x the routes of the others | **20x, over places** (country plus 100 km metro radius), not airports. | With the real counts Portland, Oregon (PDX 230) beats Portland, Maine (PWM 20) by 11.5x, which would contradict the acceptance case "Portland is ambiguous". London (UK about 100x Ontario) still resolves. |
| D4 | `find_direct_routes(origin, destination, airline?, limit)` | Added optional `origin_country` / `destination_country` (also on alternatives). The SSE `tool_result` event has an extra optional `data` field (the structured result). | A way out of ambiguity without relying on codes; the UI tool box shows the raw result. |
| D5 | `tests/fakes.py` per service | `route_fakes.py` / `assistant_fakes.py`, pytest in importlib mode with `pythonpath` | Two services' tests run in one pytest process; identical module names collide. |
| D6 | Compose publishes only the UI | Also `127.0.0.1:8090` (assistant-api) and `127.0.0.1:8001` (route-mcp) | curl demo, `make smoke`/`make eval`, MCP Inspector. Host 8080 and 8000 are often taken. |
| D7 | `/healthz` `scores: "langfuse"` when keys are set | Requires keys **and** an OTLP endpoint | A score needs a trace to attach to; without tracing the trace id is random. |
| D8 | `eval_cli` adapter is the entry point | `python -m assistant_api eval` calls `bootstrap.eval_main()`; `eval_cli.py` holds loading and reporting | An adapter may not import the composition root (layers contract). |
| D9 | Trace-level input/output via Langfuse attributes | The installed Langfuse SDK (5.3) defines `langfuse.trace.name`, `session.id`, tags and observation input/output, but no trace-level input/output. We set observation input/output on `chat_turn` and on the HTTP request span (the trace root, created by FastAPI's built-in telemetry). | Checked in the installed package, verified in Langfuse. |
| D10 | n/a | The ~20 `execute_task <X>Middleware.<hook>` spans per turn are dropped by a small span-processor wrapper. | Readable traces. |
| D12 | `.env.example` default tracing on (Langfuse endpoint) | Endpoint empty by default; the Langfuse URL is a comment | A fresh clone with placeholder credentials should not export traces. |
| D13 | n/a | An exact code that names an airport with no routes (the new `IST`) returns a warning and the same city's airports that do have routes. Known single-airport staleness notes (SXF, TXL, ISL) travel with results. | The airport table is newer than the routes. |
| D14 | `ASSISTANT_MAX_TOOL_ROUNDS` (early plan) | `ASSISTANT_MAX_MODEL_CALLS=6` and `ASSISTANT_MAX_TOOL_CALLS=10`, as the plan's later config table says | Reviewer finding F6 |
| D15 | Four tools | A fifth, `list_destinations(origin, countries?, airline?, limit up to 300)`, and an optional `totals` field on the envelope | Every other lookup needs a named destination, so "Lisbon to South America" or "how many destinations does Lisbon have" ran out of tool calls. The count is computed over the whole filtered set before the limit, so it stays exact when the list is truncated. |
