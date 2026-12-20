# AI usage

This project was built with heavy AI assistance, and this note says plainly what was AI work, what was
checked, and what was a human decision.

## Where AI helped

- **The plan** (`PLAN.md`) was drafted and revised with an AI assistant, reviewed by a second model
  (`research/plan-review-opus-5.5.md`: no blockers, 8 major findings, all addressed), and the data
  analysis (formats, quality traps, the "no RAG" verdict) was done by another AI worker
  (`research/data-analysis-sonnet-5.5.md`).
- **The implementation** was written by an **AI developer agent** (Claude Sonnet 5.5, started by an
  orchestrating Claude session) following `PLAN.md` phase by phase: contracts, route-mcp, assistant-api,
  UI, integration, observability, eval and these docs. The agent wrote the code and the tests.

## What was verified with evidence (not just asserted)

- Library APIs were read from the installed packages (fastmcp 4.2, `langchain.mcp`, the middleware
  classes, LangGraph stream shapes, the OTel SDK, FastAPI's built-in telemetry, Langfuse SDK attribute
  names) instead of assumed. Several corrections came from that: tool results reach the model as
  content blocks, `_on_ending` is required on span processors, FastAPI emits its own HTTP span.
- **Real model calls:** both OpenRouter streams (tool call and final answer) are recorded in `research/`
  and replayed by the adapter tests; the full stack was also run live (`scripts/smoke.py`,
  `make eval`) and in a browser.
- **Real data:** acceptance checks run on the full OpenFlights files (Berlin to Lisbon is SXF with TP and
  U2; Portland, San Jose and Santiago are ambiguous; "München" resolves through an alias; the `IST`
  join-by-id regression; load counts equal the data analysis: 571 skipped rows, 727 id/code mismatches).
- **Observability:** one question produced one trace spanning both services in Langfuse, and a 👍
  produced a score on that trace (checked through the Langfuse connector), plus an in-memory-exporter
  test of the same property.
- **Architecture rules:** import-linter contracts fail the build when the core imports a framework
  (checked by adding a forbidden import once).
- **Secrets and hygiene:** a gitleaks hook runs on every commit; a grep for local paths, key prefixes
  and internal ids is part of every push.

## What was not verified

- Windows and native Linux runs, and a multi-arch image run on a second architecture (see TRADEOFFS).
- Eval pass rates are one run per change against a non-deterministic model.
- No security review beyond the basics (read-only tools, bounded inputs, non-root containers).

## Human judgement (decisions that were not delegated)

- Three services instead of a Streamlit-only app; the `AgentRuntime` port as the LangGraph seam.
- MCP on both sides with fastmcp 4 and `langchain.mcp` (not `langchain-mcp-adapters`).
- OpenTelemetry-first observability with Langfuse as a swappable default backend.
- Structured lookup tools and no RAG; the data-honesty design (notice in every result, banner, prompt).
- Scope and cut order, the public-repo hygiene rules, and accepting deviations such as the 20x rule.
