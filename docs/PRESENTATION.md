# Presentation outline (30 minutes)

## 1. Demo, 10 minutes: how the system retrieves route information

Run `docker compose up`, open the UI. Keep the tool boxes expanded: they show the MCP call and the
raw result.

1. **"Can I fly from Berlin to Lisbon directly?"** In the 2014 snapshot: yes, from **SXF only** (TAP
   `TP` and easyJet `U2`; TXL had no LIS route). The notice says BER is absent from the data and
   SXF/TXL closed in 2020, so check current schedules. Point out: the answer is a table built from a
   tool result; the data notice is in every result.
2. **"Flights from Portland to San Jose?"** Both are ambiguous (Portland, Oregon / Maine / Australia;
   San Jose in the US, Costa Rica, ...). Candidates ranked by route count, then a follow-up question.
   Then **"München → Lisboa direct?"** to show aliases (the data only knows Munich and Lisbon).
3. **"Berlin Tegel (TXL) to Lisbon with a stop?"** There is no direct route; one-stop alternatives
   from the graph, each marked "connection not verified".
4. **"Are there seats tomorrow, what does it cost?"** An honest refusal that points at the data limits.
5. Optional: open the same MCP server (`http://localhost:8001/mcp`) in the MCP Inspector or Claude
   Desktop to prove the boundary is real. Optional: show the one trace in Langfuse.

## 2. Architecture, 10 minutes

- Three services, two contracts; why Streamlit is a thin client; why the dataset exists only in the
  route-mcp image (the assistant cannot touch data even by accident).
- Minimal hexagon per service, import-linter in the build; the core is stdlib only.
- The tool contract and envelope: `ok | ambiguous | not_found`, `data_notice` in every result,
  structured output schemas, errors only for invalid input.
- `AgentRuntime` as the LangGraph seam (swap `create_agent` for a custom graph without touching the use
  cases, the SSE contract, the UI or the evals).
- OpenTelemetry-first observability: one distributed trace across services; the backend is env config.
- Deployment paths: Kubernetes or AgentCore Runtime with the same images.
- Decisions and rejected options: a Streamlit-only app (one process doing everything); Chainlit
  (archived) and Open WebUI (needs an extra adapter, branding licence); `langchain-mcp-adapters`
  (requires `mcp<2`, conflicts with fastmcp 4); **RAG** (every question is an exact lookup or a small
  graph traversal; RAG cannot prove "there is no direct route"); relying on OpenRouter's logs (they see
  only single LLM calls, not the tool calls, the turn or the user feedback); the vendor-specific
  Langfuse callback (code change to switch backend).

## 3. Productionization and prioritization, 10 minutes

- **Reliability and scaling:** stateless backends, limits and timeouts, 429, graceful shutdown, health
  probes (see ARCHITECTURE section 6). Next: an in-flight-turns metric for autoscaling, circuit breaker
  around the LLM, an LLM gateway with budgets and fallbacks.
- **Data freshness (the most important production gap):** replace OpenFlights by a licensed schedule
  feed (OAG, Cirium, airline APIs) behind the `RouteData` port; a scheduled refresh job;
  `dataset_version` and the snapshot date already travel in every envelope; a staleness threshold that
  strengthens the notice; data-quality checks at load (already: column counts, unique keys, coordinate
  ranges, unresolved-route share).
- **Evaluation:** `evals/cases.yaml` through the production `ChatTurn`, scorers over tool results and
  answers, scores attached to traces; gate prompt and model changes on the pass rate; grow the set from
  real beta transcripts; watch the 👍/👎 ratio.
- **Extensibility (the four architecture questions):**
  boundaries: one MCP service per capability (routes, schedules, pricing, booking) behind a gateway/
  registry with tool-schema versioning; patterns: synchronous tool calls for reads, events/queues for
  long or side-effecting work, agent-to-agent only when a sub-domain needs its own reasoning loop;
  observable/secure/testable: OTel across services (built), contract tests and `list_tools` snapshots
  per service (started), per-capability eval suites, read/write tool separation with human confirmation
  for side effects; many specialised services: service-to-service auth, distributed tracing,
  versioned schemas, failure isolation, ownership and SLOs, server-side sessions, cost budgets.
- **What to prioritise next for the 2-week internal beta, ranked:**
  1. Deploy (container plus auth) behind SSO for internal users.
  2. Langfuse dashboards and a feedback review loop.
  3. Grow the eval set from real beta transcripts.
  4. Fuzzy/alias resolution driven by logged failures.
  5. A data-freshness spike with a real schedule provider.
