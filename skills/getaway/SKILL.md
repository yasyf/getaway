---
name: getaway
description: Plans award trips with judgment — flights across 28 mileage programs via seats.aero, hotel award stays via rooms.aero. Triggers on a concrete ask with named places and dates — "need to get to geneva this weekend... SFO → zurich/geneva in business, same on the way back" — on the dense trip ask — "I want to go away for roughly a week... warm, beachy, cheap points tickets for business class... avoid the common places we always go" — and whenever the user wants award options each way, a flight or trip on points or miles, award availability across a region ("west coast to Asia"), a round trip or open jaw, creative routings (lie flat on points to a hub with a cash hop onward, two awards stitched), hotel award nights, a cash positioning flight, mileage programs compared for a route, booking links or taxes for an award, or to resume a trip — or mentions seats.aero or rooms.aero. Needs a seats.aero Pro API key, from SEATS_AERO_API_KEY or a 1Password reference in ~/.getaway/preferences.json.
allowed-tools: Bash(uv:*), Bash(op:*), Agent, Workflow
---

# getaway

Plan award trips as a travel agent with judgment, not a search box. An ask with concrete endpoints gets real options in chat within a couple of minutes, one CLI call per direction ("Answer first"). An open-ended ask takes the deep path, which sweeps seats.aero and composes whole journeys (outbound, return, cash hops, hotel nights). It weighs what the user weighs, with per-trip emphasis: balances, seat quality, layover length and how interesting the layover city is, cash-fare anomalies, expiring instruments. The engine is the bundled Python CLI:

```bash
CLI="uv run --project $CLAUDE_PLUGIN_ROOT/cli getaway"
$CLI prefs status
```

Run that `prefs status` once at the main level before anything fans out: the first invocation builds `cli/.venv`, and a cold build inside a subagent looks like a hung agent. Subagent and workflow briefs carry the expanded invocation with the absolute project path (`uv run --project <plugin-root>/cli getaway ...`); `CLAUDE_PLUGIN_ROOT` is not guaranteed in their shells.

## Auth

The CLI resolves the seats.aero Pro key itself: the `SEATS_AERO_API_KEY` environment variable wins when set; otherwise it reads the `op_ref` preference — a 1Password reference like `op://Vault/item/field` — with `op read`, once. The key it reads is cached in the macOS login Keychain under that reference, so later calls skip the 1Password prompt; parallel calls on a cold cache wait on a file lock and prompt once. Exit 2 means no key resolved: relay the printed remedy and stop, since nothing works without one.

`prefs status` prints `{"configured": false}` (exit 1) when no balances are on file. That never gates an answer: show the options first, then add a one-line footnote pointing at `/getaway:onboard` ([../onboard/SKILL.md](../onboard/SKILL.md)) so the next answer can say which transfers the user's balances cover.

## Read before acting

Read [references/answer-first.md](references/answer-first.md) before answering any ask with concrete endpoints, ahead of any board or question. Read [references/deep-path.md](references/deep-path.md) for an open-ended ask, or when a fast-path answer leads into whole journeys. Read [references/shapes.md](references/shapes.md) before parsing an ask into `plan.legs`.

## CLI map

`--help` on any group is the canonical command reference; this table only routes to the right group.

Read [references/cli.md](references/cli.md) for the group table.

Exit codes: 0 ok, 1 negative predicate (`prefs status`, `trip phase-check`) or a quota-floor stop on an API-spending command, 2 auth, 3 state conflict, 4 no data, 64 usage.

## Trip memory

Read [references/trip-memory.md](references/trip-memory.md) before reading or editing a trip's files or checkpoints.

`trip resume <slug>` is the session-start move on any existing trip: one brief with the trip doc, per-node freshness, finalists so far, expiring instruments, and recent api-scope learnings.

## Orchestration

Read [references/orchestration.md](references/orchestration.md) for the rung ladder and per-node model routing.

Invariants on every rung:

- One writer for durable state. `prefs set`/`set-balance`/`set-status`/`instrument-add`, `trip set`, and `trip log` run at the main level only. Workflow agents and subagents write nothing under `~/.getaway` except their own artifact via `trip artifact write` (`stays ingest` for the walk, `enhance merge` for background verifiers). Cross-session races are the CLI's flock problem, not yours.
- Interactive surfaces stay at the main level: cc-present boards and `AskUserQuestion`. One artifact per trip: the intake, finalist, head-to-head, and booking phases are rounds on a single board, never a second artifact mid-trip (see [references/boards.md](references/boards.md)).
- Fan-out adds zero API calls: parallelize only calls you'd make anyway.

## Quota

Pro keys get 1,000 calls per day, resetting at midnight UTC. The floor enforces at the client: every API call reserves a unit before the request and reconciles the response header after, so parallel fan-outs cannot jointly cross it. `--quota-floor N` rides every API-spending command (default 100; `0` is a deliberate spend-down), and a floor stop exits 1 with the work recorded as `not_run` — distinct from a data failure, and resumable once quota returns. One page with a big `--take` beats `--pages`, since each page is a separate call. Answer follow-ups from `cache query` — zero quota; a new call needs a question the cache cannot answer. Stays spend zero seats.aero quota. When the engine starts refusing at the floor, tell the user rather than lowering it.

## References

- [references/planning.md](references/planning.md) — parsing the ask, origin expansion, region sweeps, season awareness, affordability, journeys, routing shapes, hotels, and the board flow.
- [references/boards.md](references/boards.md) — the four board shapes: envelopes, blocks, id namespaces, and the phase-transition recipe.
- [references/workflows.md](references/workflows.md) — authoring an ad-hoc walker over the compiled graph.
- [references/enhancers.md](references/enhancers.md) — fire-and-forget background enhancers (`verify` and `seat-advice`): the contract, auth lanes, and the fold.
- [references/doctrine.md](references/doctrine.md) — the settled rulings the whole pipeline obeys.
- [docs/seats-aero-api.md](../../docs/seats-aero-api.md) — the raw Partner API surface, shapes, and program coverage.
