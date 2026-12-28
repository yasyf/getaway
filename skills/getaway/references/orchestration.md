# Orchestration

Climb one rung at a time, only when the rung below cannot express the work:

1. Batch into one call. Comma-list destinations — one `options` answers a whole direction, one `search` covers a whole bucket. Call count beats latency; parallelism buys latency, never extra calls.
2. Parallel subagents (the Agent tool, one message, N calls) for independent one-off lookups: per-destination WebSearch enrichment, a one-off cash quote. Each brief carries the absolute CLI invocation and the exact commands.
3. The Workflow tool for the deep path. The CLI is the toolbox and `trip compile <slug>` is the contract: it derives the trip's node graph — per-node ready-made commands, artifact dependencies, freshness, quota costs, `requires`, and model routing — and `trip explain <slug>` prints it. The shipped `plan-trip.js` is the codified reference walker for the canonical ask, well-fought but not mandatory; a non-canonical ask (multi-city, positioning-led, a partial refresh) authors its own walker per [references/workflows.md](workflows.md).

Routing is enforced, not suggested: every compiled node carries `{model, effort}`, and a walker passes it into each `agent()` call. Mechanical node-runners — emitted commands, JSON shaping — run sonnet at low effort; single-fact labeling runs haiku; research and judgment — the evidence collectors, assess, the stays browser walk — run opus at xhigh, or gpt-5.6-terra through the `codex:codex-wrapper` agent type (`researchLane: "terra"`). Fable never runs a trip-planning subagent.
