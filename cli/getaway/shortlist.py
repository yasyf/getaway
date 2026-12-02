import datetime as dt
import json
import math
from collections.abc import Callable
from itertools import zip_longest
from typing import Any

import click

from getaway import airports, prefs, registry, trips
from getaway.constants import (
    CABIN_PREFIX,
    EXPANSION_BUDGET_PER_ENDPOINT,
    RETURN_EXPANSION_BUDGET_PER_ENDPOINT,
    tuned,
)
from getaway.paths import UsageError, cache_db, emit, map_errors, utcnow
from getaway.store import NoData, connect

DAY_TOKENS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
ARRIVAL_OFFSET_DAYS = {"min": -1, "max": 2}
QUOTED_CONNECTION_DAYS = {"min": 0, "max": 1}
TERMINAL_SEARCH_STATES = frozenset({"complete", "searched_empty"})
DECLARED_ORIGIN_COST = (0, 0)

Row = dict[str, Any]
Cost = tuple[int, int]
Reach = dict[str, dict[str, Cost]]
PairKey = tuple[str, str, str]


def _weekday_token(date_str: str) -> str:
    return DAY_TOKENS[dt.date.fromisoformat(date_str).weekday()]


def _airlines(row: Row) -> list[str]:
    return [a for a in row["airlines"].split(", ") if a]


def _expanded_origins(tokens: list[str]) -> set[str]:
    """Planned origins expanded to concrete airports; a region with no local airport list (or an
    undocumented pseudo-code) stays a literal — the sweep-observed set covers its expansion."""
    result = set(tokens)
    for token in tokens:
        try:
            result.update(registry.expand_region(token))
        except registry.NoData:
            pass
    return result


def _read_sweep(slug: str, name: str) -> dict | None:
    if name in trips.artifact_list(slug):
        return json.loads(trips.artifact_read(slug, name))
    return None


def _group_best(candidates: list[Row]) -> list[Row]:
    best: dict[tuple[str, str, str, str, str], Row] = {}
    for cand in candidates:
        key = (cand["origin"], cand["dest"], cand["date"], cand["source"], cand["cabin"])
        current = best.get(key)
        if current is None or cand["mileage"] < current["mileage"]:
            best[key] = cand
    return list(best.values())


def _cohort_select(cands: list[Row], budget: int, window_dates: set[str]) -> list[Row]:
    """Round-robin across (date, source, cabin) cohorts, cheapest first, interleaved on two
    diversity axes so no hot date, program, cabin, OR window side fills the per-endpoint budget.

    Window membership — a row's date inside the leg's own window (its absolute ``window`` or the
    trip window, per :func:`_window_dates`; read straight off the trip/leg intent, no
    sweep-provenance parse and no preference lookup) vs a padded soft-date near-miss outside it — is
    the OUTERMOST interleave axis, wrapping the R-I cabin interleave: within each window side cabins
    interleave as before, then the two window sides interleave above them. When both sides are
    present each gets rank-wise slots, so out-of-window padding never crowds out in-window rows (nor
    the reverse) — the padding exists to keep near-misses visible, so it must never vanish either.
    Diversity, not preference: cohorts carry no window- or trip-cabin weight. A pool entirely on one
    window side (all in-window, or all padded) selects byte-identically to the cabin-only interleave
    — the axis is a no-op when single-sided, as the cabin axis is for a single-cabin pool.
    """
    cohorts: dict[tuple[str, str, str], list[Row]] = {}
    for cand in sorted(cands, key=lambda c: c["mileage"]):
        cohorts.setdefault((cand["date"], cand["source"], cand["cabin"]), []).append(cand)
    by_window: dict[bool, dict[str, list[list[Row]]]] = {}
    for (date, _, cabin), queue in cohorts.items():
        by_window.setdefault(date in window_dates, {}).setdefault(cabin, []).append(queue)
    window_lanes = [
        [q for rank in zip_longest(*by_cabin.values()) for q in rank if q is not None]
        for by_cabin in by_window.values()
    ]
    queues = [q for rank in zip_longest(*window_lanes) for q in rank if q is not None]
    selected: list[Row] = []
    while len(selected) < budget:
        progressed = False
        for queue in queues:
            if queue and len(selected) < budget:
                selected.append(queue.pop(0))
                progressed = True
        if not progressed:
            break
    return selected


def _leg_intent(plan: dict, leg_id: str) -> dict:
    leg = next((entry for entry in plan["legs"] if entry["id"] == leg_id), None)
    if leg is None:
        raise UsageError(f"unknown shortlist leg: {leg_id!r}")
    return leg


def _sweep_name(leg_id: str, label: str | None) -> str:
    return f"legs/{leg_id}/sweep.json" if label is None else f"legs/{leg_id}/sweep-{label}.json"


def _leg_spec(leg_id: str, trip: dict, prefs_doc: dict) -> dict:
    from getaway.sweeps import derive_specs

    leg = _leg_intent(trip["plan"], leg_id)
    specs = derive_specs(leg)
    labels = [leg_id if s["label"] is None else f"{leg_id}:{s['label']}" for s in specs]
    sweeps = [_sweep_name(leg_id, s["label"]) for s in specs]
    search = [name for name, s in zip(sweeps, specs) if s["kind"] == "search"]
    if leg.get("dests") == trips.ORIGINS_MARKER:  # flying home: partition by origin, home exempt
        field, veto, budget = "origin", set(), RETURN_EXPANSION_BUDGET_PER_ENDPOINT
    else:
        field = "dest"
        veto = set(prefs_doc["avoid_destinations"]) | set(trip["avoid_final_destinations"])
        budget = EXPANSION_BUDGET_PER_ENDPOINT
    # One per-endpoint expansion knob overrides both directions; each branch keeps its own default.
    budget = trip["plan"].get("tuning", {}).get("expansion_budget_per_endpoint", budget)
    return {
        "labels": labels,
        "endpoint_field": field,
        "sweeps": sweeps,
        "search_sweeps": search,
        "veto": veto,
        "budget": budget,
        "name": f"legs/{leg_id}/shortlist.json",
        "label": leg_id,
    }


def shortlist(slug: str, leg: str = "outbound", now: Callable[[], dt.datetime] = utcnow) -> dict:
    trip = trips.show(slug)
    prefs_doc = prefs.show()
    plan = trip["plan"]
    spec = _leg_spec(leg, trip, prefs_doc)
    leg_intent = _leg_intent(plan, leg)
    node_id = f"shortlist:{leg}"
    inputs_fp = trips.capture_inputs_fp(trip, prefs_doc, node_id)

    search_states: dict = {}
    observed: set[str] = set()
    superseded_rows = 0
    for name in spec["sweeps"]:
        swept = _read_sweep(slug, name)
        if swept is not None:
            search_states.update(swept["search_states"])
            provenance = swept["provenance"]
            if "superseded_rows" in provenance:
                superseded_rows += provenance["superseded_rows"]["count"]
            if name in spec["search_sweeps"]:
                observed.update(provenance["expanded_origins"])

    store = connect(cache_db(), now=now)
    rows = store.query_availability(trip_slug=slug, labels=spec["labels"])
    considered = len({row["id"] for row in rows})

    feasible_origins = _expanded_origins(leg_intent.get("origins", [])) | observed
    hard = {a["code"] for a in prefs_doc["avoid_airlines"] if a["strength"] == "hard"}
    soft = {a["code"] for a in prefs_doc["avoid_airlines"] if a["strength"] == "soft"}
    sources = set(plan["sources"]) if plan.get("sources") else None
    departure_days = set(prefs_doc["departure_days"])
    chained = spec["endpoint_field"] == "origin"  # a leg flying home draws origins from its chain

    candidates: list[Row] = []
    for row in rows:
        if not row["available"]:
            continue
        if not chained and row["origin"] not in feasible_origins:
            continue  # feasibility: departs a planned (server-expanded) origin
        if sources is not None and row["source"] not in sources:
            continue
        if row["dest"] in spec["veto"]:
            continue
        airlines = _airlines(row)
        if airlines and all(a in hard for a in airlines):
            continue
        candidates.append(
            {
                "id": row["id"],
                "cabin": row["cabin"],
                "date": row["date"],
                "origin": row["origin"],
                "dest": row["dest"],
                "source": row["source"],
                "mileage": row["mileage_cost"],
                "seats": row["remaining_seats"],
                "airlines": row["airlines"],
                "direct": row["direct"],
                "soft": any(a in soft for a in airlines),
                "departure_day_match": bool(departure_days)
                and _weekday_token(row["date"]) in departure_days,
            }
        )

    field = spec["endpoint_field"]
    if field == "origin":
        floor_origins: set[str] = set()  # Return endpoints are already partitioned by origin.
    else:
        floor_origins = (
            {prefs_doc["home_airport"]} if prefs_doc["home_airport"] is not None else set()
        ) & feasible_origins

    by_endpoint: dict[str, list[Row]] = {}
    for cand in _group_best(candidates):
        by_endpoint.setdefault(cand[field], []).append(cand)

    window_dates = _window_dates(trip, leg_intent)
    kept: list[Row] = []
    truncation: dict = {}
    for endpoint, cands in by_endpoint.items():
        floor_picks: dict[str, Row] = {}
        for cand in sorted(cands, key=lambda c: c["mileage"]):
            if cand["origin"] in floor_origins:
                floor_picks.setdefault(cand["origin"], cand)

        round_robin = _cohort_select(cands, spec["budget"], window_dates)
        selection_pool = list(floor_picks.values())
        selection_pool.extend(cand for cand in round_robin if cand not in selection_pool)
        selected = selection_pool[: spec["budget"]]
        displaced = sum(cand not in selected for cand in round_robin)
        kept.extend(selected)
        if len(cands) > len(selected):
            truncation[endpoint] = {"considered": len(cands), "kept": len(selected)}
            if displaced:
                truncation[endpoint]["displaced"] = displaced
    kept.sort(key=lambda c: (int(c["soft"]), c["mileage"], 0 if c["departure_day_match"] else 1))

    doc = {
        "candidates": kept,
        "considered": considered,
        "search_states": search_states,
        "leg": spec["label"],
        "truncation": truncation,
    }
    if superseded_rows:
        doc["provenance"] = {"superseded_rows": {"count": superseded_rows}}
    trips.artifact_write(slug, spec["name"], json.dumps(doc, separators=(",", ":")))
    trips.phase_done(slug, node_id, inputs_fp=inputs_fp, now=now)
    return doc


def _pairs_node(slug: str, leg_id: str) -> dict:
    node_id = f"pairs:{leg_id}"
    node = next((n for n in trips.compile_graph(slug)["nodes"] if n["id"] == node_id), None)
    if node is None:
        raise UsageError(f"no pairs node {node_id!r} in the compiled graph")
    return node


def _onward_dests(leg: dict, home_origins: list[str]) -> list[str]:
    """The concrete landings a cash/either leg forwards to bridge: its declared dests, home when it
    targets ``$origins``, or its bucket landings."""
    dests = leg.get("dests")
    if dests == trips.ORIGINS_MARKER:
        return list(home_origins)
    if isinstance(dests, list):
        return [d for d in dests if isinstance(d, str)]
    landings: list[str] = []
    for bucket in leg.get("buckets", []):
        for dest in bucket["dests"]:
            if dest not in landings:
                landings.append(dest)
    return landings


def _dates_between(start: str, end: str) -> set[str]:
    """Every ISO date in the inclusive ``[start, end]`` span."""
    lo = dt.date.fromisoformat(start)
    span = (dt.date.fromisoformat(end) - lo).days
    return {(lo + dt.timedelta(days=offset)).isoformat() for offset in range(span + 1)}


def _window_dates(trip: dict, leg: dict) -> set[str]:
    """Every date in the leg's own window (its absolute ``window`` or the trip window) — the
    window side a shortlist candidate's date falls on (:func:`_cohort_select`)."""
    window = leg["window"] if "window" in leg else trip["window"]
    return _dates_between(window["start"], window["end"])


def _hard_bounds(trip: dict, leg: dict) -> tuple[str | None, str | None]:
    """The hard inclusive bounds a chained bridge pair date clamps to, as in
    :func:`sweeps._leg_window`: the leg's absolute ``window`` and, on a leg flying to ``$origins``,
    the ``return_arrival_by`` cap. The trip window is a soft envelope and never clamps; ``None`` is
    an open side."""
    start, end = (leg["window"]["start"], leg["window"]["end"]) if "window" in leg else (None, None)
    return_cap = trip["plan"].get("constraints", {}).get("return_arrival_by")
    if return_cap and leg.get("dests") == trips.ORIGINS_MARKER:
        cap = return_cap["latest_local_date"]
        end = cap if end is None else min(end, cap)
    return start, end


def _arrival_floor(origin: str, dest: str, date: str) -> int:
    """The earliest local day an award departing ``date`` can land, relative to that date: before it
    only where the destination's clock runs behind the origin's (a dateline crossing), by as many
    days as that gap spans. A code the airport table cannot place keeps the
    :data:`ARRIVAL_OFFSET_DAYS` floor."""
    instant = dt.datetime.combine(dt.date.fromisoformat(date), dt.time(12), tzinfo=dt.UTC)
    try:
        origin_clock, dest_clock = (
            instant.astimezone(airports.zone(code)).replace(tzinfo=None) for code in (origin, dest)
        )
    except airports.UnknownAirportError:
        return ARRIVAL_OFFSET_DAYS["min"]
    return math.floor((dest_clock - origin_clock) / dt.timedelta(days=1))


def _award_arrivals(cand: Row) -> set[str]:
    """The local dates a shortlist candidate, which carries only its departure date, can land:
    from its :func:`_arrival_floor` to ``ARRIVAL_OFFSET_DAYS["max"]`` days after (an overnight
    connection)."""
    from getaway.sweeps import _stay_shift

    floor = _arrival_floor(cand["origin"], cand["dest"], cand["date"])
    return _stay_shift({cand["date"]}, {"min": floor, "max": ARRIVAL_OFFSET_DAYS["max"]})


def _merge_reach(reach: Reach, airport: str, costs: dict[str, Cost]) -> None:
    """Fold ``costs`` into ``airport``'s departure dates, keeping each date's cheapest cost."""
    held = reach.setdefault(airport, {})
    for date, cost in costs.items():
        held[date] = min(held.get(date, cost), cost)


def _source_departures(
    slug: str, source: dict, stay: dict | None, bounds: tuple[str | None, str | None]
) -> Reach:
    """A chain or skip source's landing airports keyed to the dates a successor can depart them,
    each date carrying the cheapest ``(miles, cash cents)`` predecessor candidate reaching it,
    clamped to the leg's :func:`_hard_bounds`. A ``from`` shortlist candidate departs on any day of
    its :func:`_award_arrivals` window; a quote in the cash predecessor's priced ``bridge`` lands on
    its real ``arrives_local`` date and departs that day or the next (an overnight connection). A
    declared ``stay`` replaces both with ``[arrival+min .. arrival+max]`` off the same landings.
    Every carried ``union`` airport resolves, departure-less when no quote reached it; an absent
    ``bridge`` artifact is a predecessor whose own pairs resolved empty."""
    from getaway.sweeps import _stay_shift

    departures: Reach = {airport: {} for airport in source.get("union", [])}
    if "from" in source:
        for cand in json.loads(trips.artifact_read(slug, source["from"]))["candidates"]:
            dates = _stay_shift(_award_arrivals(cand), stay)
            _merge_reach(
                departures, cand[source["field"]], dict.fromkeys(dates, (cand["mileage"], 0))
            )
    if "bridge" in source and trips._artifact_path(slug, source["bridge"]).exists():
        for quote in json.loads(trips.artifact_read(slug, source["bridge"]))["quotes"]:
            dates = _stay_shift({quote["arrives_local"][:10]}, stay or QUOTED_CONNECTION_DAYS)
            cost = (0, round(quote["price"] * 100))
            _merge_reach(departures, quote["onward_dest"], dict.fromkeys(dates, cost))
    start, end = bounds
    return {
        airport: {
            date: cost
            for date, cost in costs.items()
            if (start is None or date >= start) and (end is None or date <= end)
        }
        for airport, costs in departures.items()
    }


def _gateway_dates(
    slug: str, node: dict, leg: dict, trip: dict, predecessor: dict | None
) -> Reach:
    """A cash/either leg's departure gateways keyed to their candidate departure dates, each derived
    from the arrivals of the predecessor candidates that reach it (:func:`_source_departures`)
    inside the leg's :func:`_hard_bounds` and carrying the cheapest such candidate's cost; a gateway
    with no predecessor departs across the leg's :func:`_window_dates` at
    :data:`DECLARED_ORIGIN_COST`.

    Gateways resolve in one fixed order from the compiled pairs node's ``endpoint_source``:

    1. explicit ``override`` origins REPLACE the chain — each departs off every predecessor
       candidate, whatever it reached (an open jaw departs where the chain didn't land);
    2. the chain's ``from`` shortlist landings and its cash predecessor's quoted ``bridge``
       landings depart off the candidates reaching them, stay-shifted when the predecessor marks a
       stop;
    3. each skip source resolves the same way off its pre-boundary's candidates and stay, save the
       home union of a skip run reaching leg 0, whose variant opens on this leg over its window;
    4. no ``endpoint_source`` (a first-position cash leg) departs its own materialized origins over
       that window.

    A gateway the bound leaves no date keeps an empty map. An empty chained resolution is a data
    condition raised loud — bridge prices nothing on no gateways — mirroring the sweep lane's
    empty-gateway guard."""
    endpoint_source = node["endpoint_source"]
    window = _window_dates(trip, leg)
    if endpoint_source is None:
        return {airport: dict.fromkeys(window, DECLARED_ORIGIN_COST) for airport in leg["origins"]}
    bounds = _hard_bounds(trip, leg)
    stay = predecessor.get("stay_nights") if predecessor is not None else None
    chain = _source_departures(slug, endpoint_source, stay, bounds)
    override = endpoint_source.get("override") or {}
    if override.get("origins"):
        anchor = {
            date: min(costs[date] for costs in chain.values() if date in costs)
            for date in set().union(*chain.values())
        }
        return {airport: dict(anchor) for airport in override["origins"]}
    dates = chain
    for src in endpoint_source.get("skip_sources", []):
        if "from" in src or "bridge" in src:
            reached = _source_departures(slug, src, src.get("stay_nights"), bounds)
        else:
            reached = {
                airport: dict.fromkeys(window, DECLARED_ORIGIN_COST) for airport in src["union"]
            }
        for airport, costs in reached.items():
            _merge_reach(dates, airport, costs)
    if not dates:
        source = endpoint_source.get("from") or "carried union"
        raise NoData(f"cash pairs {node['id']!r} in {slug!r} has no gateways: {source} empty")
    return dates


def _stranded_dests(slug: str, plan: dict, leg_id: str, dests: list[str]) -> list[str]:
    """The onward dests no successor can leave: every leg a variant may chain to next
    (:func:`trips.successor_shortlists`) is award-only, swept the dest to a terminal state, and
    shortlisted no candidate departing it. A cash, either, override-anchored, or journey-ending
    successor, an unshortlisted one, or a dest still partial or unswept strands nothing."""
    names = trips.successor_shortlists(plan["legs"], leg_id)
    if names is None or not all(trips._artifact_path(slug, name).exists() for name in names):
        return []
    docs = [json.loads(trips.artifact_read(slug, name)) for name in names]
    return [
        dest
        for dest in dests
        if all(
            doc["search_states"].get(dest, {}).get("state") in TERMINAL_SEARCH_STATES
            and all(cand["origin"] != dest for cand in doc["candidates"])
            for doc in docs
        )
    ]


def _budget_pairs(pair_keys: list[PairKey], reach: Reach, budget: int) -> list[PairKey]:
    """At most ``budget`` of a leg's pairs, sorted. Each gateway queues its pairs by the cheapest
    predecessor candidate reaching it on the pair's date (miles, then cash), then date, then dest;
    the queues are drawn round-robin in the order of their best pair, so one hot gateway cannot
    starve the rest."""
    queues: dict[str, list[PairKey]] = {}
    for key in sorted(pair_keys, key=lambda k: (*reach[k[0]][k[2]], k[2], k[1])):
        queues.setdefault(key[0], []).append(key)
    drawn = [key for turn in zip_longest(*queues.values()) for key in turn if key is not None]
    return sorted(drawn[:budget])


def onward_minima(
    slug: str, leg: str = "outbound", now: Callable[[], dt.datetime] = utcnow
) -> dict:
    from getaway.sweeps import _predecessor

    trip = trips.show(slug)
    prefs_doc = prefs.show()
    plan = trip["plan"]
    leg_intent = _leg_intent(plan, leg)
    node = _pairs_node(slug, leg)
    inputs_fp = trips.capture_inputs_fp(trip, prefs_doc, node["id"])
    gateway_dates = _gateway_dates(slug, node, leg_intent, trip, _predecessor(plan, leg))
    onward_dests = _onward_dests(leg_intent, plan["legs"][0]["origins"])
    letter_to_cabin = {letter: name for name, letter in CABIN_PREFIX.items()}
    hard = {a["code"] for a in prefs_doc["avoid_airlines"] if a["strength"] == "hard"}

    minima: dict[tuple[str, str, str, str], Row] = {}
    if leg_intent["mode"] != "cash":  # an award/either leg's own availability is the award option
        labels = _leg_spec(leg, trip, prefs_doc)["labels"]
        store = connect(cache_db(), now=now)
        for row in store.query_availability(trip_slug=slug, labels=labels):
            if not row["available"]:
                continue
            if not gateway_dates.get(row["origin"]) or row["dest"] not in onward_dests:
                continue
            if row["date"] < min(gateway_dates[row["origin"]]):
                continue
            airlines = _airlines(row)
            if airlines and all(a in hard for a in airlines):
                continue
            cabin = letter_to_cabin[row["cabin"]]
            key = (row["origin"], row["dest"], cabin, row["date"])
            current = minima.get(key)
            if current is None or row["mileage_cost"] < current["mileage"]:
                minima[key] = {
                    "gateway": row["origin"],
                    "onward_dest": row["dest"],
                    "cabin": cabin,
                    "id": row["id"],
                    "date": row["date"],
                    "source": row["source"],
                    "mileage": row["mileage_cost"],
                    "seats": row["remaining_seats"],
                    "airlines": row["airlines"],
                    "direct": row["direct"],
                }

    stranded = _stranded_dests(slug, plan, leg, onward_dests)
    continuing = [dest for dest in onward_dests if dest not in stranded]
    reachable = {
        (gateway, dest, date)
        for gateway, dates in gateway_dates.items()
        for dest in onward_dests
        if dest != gateway
        for date in dates
    }
    pair_keys = sorted(key for key in reachable if key[1] not in stranded)
    budget = tuned(plan, "bridge_pair_budget")
    kept = _budget_pairs(pair_keys, gateway_dates, budget)
    bridge_pairs = [{"gateway": g, "onward_dest": d, "date": date} for g, d, date in kept]
    envelope = _window_dates(trip, leg_intent)
    considered = len(
        set(pair_keys)
        | {
            (gateway, dest, date)
            for gateway in gateway_dates
            for dest in continuing
            if dest != gateway
            for date in envelope
        }
    )
    truncation: dict = {}
    if len(pair_keys) < considered:
        truncation["date_bound"] = {
            "offset_days": ARRIVAL_OFFSET_DAYS,
            "quoted_connection_days": QUOTED_CONNECTION_DAYS,
            "envelope": {"start": min(envelope), "end": max(envelope)},
            "considered": considered,
            "kept": len(pair_keys),
        }
    if stranded:
        truncation["no_successor"] = {"dests": stranded, "cut": len(reachable) - len(pair_keys)}
    if len(kept) < len(pair_keys):
        truncation["budget_cut"] = {
            "budget": budget,
            "considered": len(pair_keys),
            "kept": len(kept),
        }
    doc = {"minima": list(minima.values()), "bridge_pairs": bridge_pairs, "truncation": truncation}
    trips.artifact_write(slug, node["outputs"][0], json.dumps(doc, separators=(",", ":")))
    trips.phase_done(slug, node["id"], inputs_fp=inputs_fp, now=now)
    return doc


shortlist_group = click.Group("shortlist", help="Select leg candidates from swept availability.")


@shortlist_group.command("run")
@click.argument("slug")
@click.option("--leg", default="outbound")
@map_errors
def _run_cmd(slug: str, leg: str) -> None:
    emit(shortlist(slug, leg=leg))


@shortlist_group.command("onward")
@click.argument("slug")
@click.option("--leg", required=True)
@map_errors
def _onward_cmd(slug: str, leg: str) -> None:
    from getaway.constants import EXIT_NO_DATA

    try:
        emit(onward_minima(slug, leg))
    except NoData as err:  # empty chained gateways: no pairs to price, exit for walker backoff
        click.echo(str(err), err=True)
        raise SystemExit(EXIT_NO_DATA) from err
