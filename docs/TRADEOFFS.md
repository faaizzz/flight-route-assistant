# Trade-offs, limitations and deviations

This file is filled in as the work progresses. The final version lists what is implemented, what is
deferred, the known limitations, and every deviation from `PLAN.md`.

## Deviations from plan

| # | Plan said | What happened | Why |
|---|---|---|---|
| D1 | OTel spike: `LangchainInstrumentor` with langchain 1.7 / LangGraph 1.3 | **Works as planned.** One recorded-style turn emits `invoke_agent`, `execute_task`, `ChatOpenAI.chat` and `execute_tool` spans with `gen_ai.*` attributes, all children of our `chat_turn` span (one trace). The `create_agent` span is emitted once at agent construction and belongs to no turn. No fallback needed. | Verified 2026-12-20 against `opentelemetry-instrumentation-langchain` 0.64.1 |
| D2 | DeepSeek reasoning round-trip unverified | **Works.** `ChatOpenAI` does not echo `reasoning` / `reasoning_details` back in round 2 and OpenRouter accepts the request; the round-2 stream is recorded in `research/`. | Recorded with the real model |
