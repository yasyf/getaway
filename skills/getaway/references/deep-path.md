## The deep path

Take the deep path for an open-ended ask: a region or a vibe, hotels in scope, many shapes competing (gateway hybrids, open jaws, stitches), or the user asking for whole journeys compared. It is the intake board plus the compiled workflow, worked in "The canonical walk" below. A fast-path answer can lead into it: `cache query` answers follow-ups over the fast path's rows at zero quota, and the deep path's expand re-uses the fast path's expanded itineraries from the cache for six hours. Its sweeps still make their own `/search` calls.

## The canonical walk

The deep path for the dense canonical ask — warm, beachy, business, avoid the usual — runs end to end below. It is one worked example in conventional ids (`outbound`/`return`), not a mandate: a different shape pins different legs at step 5, and when `plan-trip.js` cannot express the walk, author one per [references/workflows.md](workflows.md).

1. Warm up and check config: `$CLI prefs status` at the main level.
2. Resume before creating: `$CLI trip list`, and when an open trip matches the ask, `$CLI trip resume <slug>` and skip everything it already pins. Otherwise parse the dense ask clause by clause; [references/planning.md](planning.md) works the canonical sentence.
3. `$CLI learnings list --scope api -n 20`: recent API quirks steer source and sweep choices.
4. Gather the ask on the intake board: open the trip artifact's intake round per [references/boards.md](boards.md) — context, destination buckets, window, cabin, party, scope, and constraints as built-in blocks seeded from `prefs show`, drained on submit with the onboard form discipline. A typed hard-constraint field lands in `constraints` with `confirmed: true` in one hop. A hard deadline becomes a `constraints` entry only after the user confirms it — everything else is a preference. Never re-ask a pinned constraint. When the board is down, fall back to one `AskUserQuestion` (at most 4 questions, concrete options each) per [references/planning.md](planning.md), "When the board is down".
5. Create and pin: `$CLI trip new <slug> --ask "<verbatim ask>"` (date-prefixed slug), then patch the trip and its plan in one `trip set`:

   ```bash
   $CLI trip set 2026-09-warm-beachy-week <<'EOF'
   {"window": {"start": "2026-09-06", "end": "2026-09-20", "trip_length_days": null},
    "cabin": "business", "party": 2, "vibe": ["warm", "beachy"],
    "avoid_final_destinations": ["ICN", "GMP", "NRT", "HND"],
    "plan": {"legs": [{"id": "outbound", "origins": ["WST"],
                       "buckets": [{"name": "asia-gateway",
                                    "dests": ["NRT", "HND", "TPE"]}]},
                      {"id": "beach-hop", "mode": "either", "cabin": "economy",
                       "dests": ["OKA", "USM"], "stay_nights": {"min": 6, "max": 8}},
                      {"id": "return", "dests": "$origins"}],
             "preferences": {
               "cabin": {"value": "business", "priority": "primary"},
               "trip_length": {"value": {"days": 7, "basis": "elapsed_door_to_door"},
                               "priority": "secondary"},
               "mileage_target": {"value": {"miles": 110000, "scope": "per_person_per_leg"},
                                  "priority": "primary"}},
             "lodging": {}}}
   EOF
   ```

   `preferences` order and annotate — the model trades them off, and every miss surfaces named on the board. `constraints` gate, and hold only what the user explicitly confirmed (each entry carries `confirmed: true`). `lodging: {}` puts hotel stays in scope; an explicit `checkout` belongs in it on an open jaw.

6. Review the judgment profile: `$CLI trip profile <slug>` derives per-factor tiers from the ask and prefs. Where it disagrees with the user's emphasis, patch through another `trip set` with a `judgment` key — free-text `guidance` plus per-factor `{"priority": "primary"|"secondary"|"note"}`.
7. Compile and inspect: `$CLI trip compile <slug>`, then `$CLI trip explain <slug>` — the node graph, per-node staleness and commands, the quota budget, and any `requires`. When `plan.lodging` is in scope, seed the rooms.aero browser session BEFORE dispatch: one main-level `cookiesync auth` tap — its `--reason` naming rooms.aero plus the cookie-class hosts step 10's verifiers will read, so one informed tap covers both — then `abwc-seed --session rooms rooms.aero seats.aero`. The walker preflights the session and fails loudly without it.
8. Dispatch:

   ```
   Workflow({
     scriptPath: "${CLAUDE_PLUGIN_ROOT}/skills/getaway/plan-trip.js",
     args: {project: "<absolute path to plugin-root>/cli", slug: "2026-09-warm-beachy-week"}
   })
   ```

   `args.project` is the absolute path to the CLI project directory. Optional: `refresh: true` forces stamped sweep nodes to re-run; `quotaFloor` overrides the client gate; `researchLane: "terra"` routes the judgment agents through gpt-5.6-terra. Everything else the walker needs is already on disk — one dispatch covers the outbound, the return, hybrids, and stays.
9. Read finalists from disk, never from the workflow return: `$CLI trip artifact read <slug> finalists.json`.
10. Kick off background enhancers per [references/enhancers.md](enhancers.md): `$CLI enhance targets <slug> verify` enumerates rows worth a live check — unknown seat sufficiency, stale cached reads, unverified empty leads — and `$CLI enhance targets <slug> seat-advice` enumerates the picks' equipment for a seat-map read. When targets exist, group by auth lane, prime the cookie grant only if step 7's tap didn't cover it, spawn both the verifiers and the seat-advice researchers as background subagents (sonnet — mechanical search-and-extract) in one message, and move on: the board never waits for them. On each completion notification, fold — `$CLI rank <slug> && $CLI trip finalize <slug>` — and annotate the live board per [references/planning.md](planning.md), "The board flow": "verified live HH:MM" beside the freshness stamp, live seat picks under the award segment, a prominent gone-on-`<host>` flag on a killed row. The row stays visible, and when it was the user's pick, tell them immediately.
11. Run the board through its phases per [references/boards.md](boards.md): push the **Finalists** round — ranked journeys, notable stretches, unpaired leads, search states, stays, one evidence line per active factor, every preference miss named. On the shortlist submit, drain and transition — two or more picks open a **Head to head** round comparing them side by side while verifiers annotate live, exactly one pick skips straight to the **Booking sheet**. The lock-in submit pushes the content-only booking sheet: every leg, transfer, tax, and seat pick for the journey. Each transition is `outcomes --no-doc`, apply the writes, `round --title`, then one full push; inside a round, only `update-block`/`reply`/`remove-block`.
12. Log every decision as it lands: `$CLI trip log <slug> "picked the CPT stitch; QR over EK for the DOH stop"`. Pin new constraints with `trip set` the moment they're pinned, mid-planning, never at wrap-up. Route always-true facts ("never through IST", a balance correction) to `prefs set`/`set-balance`/`set-status`/`instrument-add` right then, and API quirks to `learnings add --scope api`; the plugin's Stop hook (`hooks/reflect.py`) backstops the sweep at session end per [references/reflect.md](reflect.md). When the user confirms the booking or calls the trip done, close the artifact: `cc-present close --summary "<journey one-liner>; sheet delivered"`.
