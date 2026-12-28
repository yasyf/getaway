# CLI map

| Group | Purpose |
|---|---|
| `prefs` | Durable preferences: `show`, `status`, `set` (JSON patch on stdin), `set-balance`, `set-status`, `instrument-add` (JSON on stdin)/`instrument-list`/`instrument-remove` |
| `trip` | Per-trip memory: `new`, `set` (patch on stdin), `show`, `list`, `log`, `profile`, `resume`, `status`, `current`, `done`, `compile`/`explain` (the node graph), `phase-check`/`phase-done`, `artifact read`/`write`/`list`, `finalize` |
| `options` | The fast path: one direction's expanded award options, funding lines, and a per-date calendar in one call |
| `search`, `availability`, `routes` | Raw seats.aero calls; `search` and `availability` ingest into the cache |
| `sweep` | Leg sweeps derived from the plan: `sweep plan <slug>`, `sweep run <slug> <key>` — keys are `<leg-id>[:<label>]` (e.g. `outbound:asia`, `hop`, `return`) |
| `shortlist` | Shortlist over a leg's sweep rows: `shortlist run <slug> --leg <leg-id>`, `shortlist onward <slug> --leg <leg-id>` |
| `expand` | Journey composition: `expand run <slug>` (expand candidates, pair legs, write journeys), `expand detail <id> --cabin <c>` (one live trip) |
| `bridge` | Cash-leg pricing through the hardened fli driver: `bridge <slug> --leg <leg-id>` |
| `cash` | One direction's cash fares with no trip, through the same driver: `cash --origin <codes> --dest <codes> --date <date> --cabin <cabins>` |
| `stays` | rooms.aero lodging: `stays intervals <slug>` (the per-journey worklist), `stays ingest <slug>` (normalized rows on stdin) |
| `rank`, `afford`, `quality` | Lane-based rank over assess verdicts, transfer-first affordability, seat-quality classification |
| `enhance` | Background enhancer primitives: `targets <slug> <verify\|seat-advice>` (the enumerated worklist), `merge <slug> <verify\|seat-advice>` (concurrency-safe result upsert, JSON array on stdin) |
| `registry` | Packaged reference data: `programs [--kind airline\|hotel]`, `banks`, `hosts` (browser-read host list with auth classes), `transfer-partners`, `card-products`, `regions`, `factors`, `status-earning`, `points-pricing`, `cabins`, `continents` |
| `learnings` | Append-only planning learnings: `add --scope <api\|prefs\|general>`, `list` |
| `quota` | Quota report from recorded call headers; the floor enforces at the client — every API-spending command takes `--quota-floor N` |
| `cache` | Zero-quota queries over cached availability: `query`, `stats`, `prune` |
