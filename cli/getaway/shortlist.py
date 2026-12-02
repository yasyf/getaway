import datetime as dt
import json
from collections.abc import Callable
from itertools import zip_longest
from typing import Any

import click

from getaway import prefs, registry, trips
from getaway.constants import (
    CABIN_PREFIX,
    EXPANSION_BUDGET_PER_ENDPOINT,
    RETURN_EXPANSION_BUDGET_PER_ENDPOINT,
)
from getaway.paths import UsageError, cache_db, emit, map_errors, utcnow
from getaway.store import NoData, connect

DAY_TOKENS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
ARRIVAL_OFFSET_DAYS = {"min": -1, "max": 2}

Row = dict[str, Any]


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


def _landing_departures(slug: str, source: dict) -> dict[str, set[str]]:
    """A chain or skip source's landing airports keyed to the departure dates of the predecessor
    candidates reaching them: its ``from`` shortlist rows on their ``field`` landing and its cash
    predecessor's bridge pairs (``pairs``) on their onward dest. Every carried ``union`` airport
    resolves, departure-less when that predecessor priced no pair to it; an absent ``pairs``
    artifact is a predecessor whose own gateways resolved empty."""
    departures: dict[str, set[str]] = {airport: set() for airport in source.get("union", [])}
    if "from" in source:
        for cand in json.loads(trips.artifact_read(slug, source["from"]))["candidates"]:
            departures.setdefault(cand[source["field"]], set()).add(cand["date"])
    if "pairs" in source and trips._artifact_path(slug, source["pairs"]).exists():
        for pair in json.loads(trips.artifact_read(slug, source["pairs"]))["bridge_pairs"]:
            departures.setdefault(pair["onward_dest"], set()).add(pair["date"])
    return departures


def _successor_dates(
    departures: set[str], stay: dict | None, bounds: tuple[str | None, str | None]
) -> set[str]:
    """The dates a successor can depart after predecessor departures: each lands within
    ``ARRIVAL_OFFSET_DAYS`` of its departure date (an eastbound dateline crossing lands the day
    before, an overnight connection up to two days after), a declared stay pushes that landing
    ``[min .. max]`` nights on, and the result clamps to the leg's :func:`_hard_bounds`."""
    from getaway.sweeps import _stay_shift

    start, end = bounds
    return {
        date
        for date in _stay_shift(_stay_shift(departures, ARRIVAL_OFFSET_DAYS), stay)
        if (start is None or date >= start) and (end is None or date <= end)
    }


def _gateway_dates(
    slug: str, node: dict, leg: dict, trip: dict, predecessor: dict | None
) -> dict[str, set[str]]:
    """A cash/either leg's departure gateways keyed to their candidate departure dates, each bounded
    off the predecessor candidates that reach it (:func:`_successor_dates`) inside the leg's
    :func:`_hard_bounds`; a gateway with no predecessor departs across the leg's
    :func:`_window_dates`.

    Gateways resolve in one fixed order from the compiled pairs node's ``endpoint_source``:

    1. explicit ``override`` origins REPLACE the chain — each departs off every predecessor
       candidate, whatever it reached (an open jaw departs where the chain didn't land);
    2. the chain's ``from`` shortlist landings and carried cash-reachable ``union`` dests depart off
       the candidates reaching them, stay-shifted when the predecessor marks a stop;
    3. each skip source resolves the same way off its pre-boundary's candidates and stay, save the
       home union of a skip run reaching leg 0, whose variant opens on this leg over its window;
    4. no ``endpoint_source`` (a first-position cash leg) departs its own materialized origins over
       that window.

    A gateway the bound leaves no date keeps an empty set. An empty chained resolution is a data
    condition raised loud — bridge prices nothing on no gateways — mirroring the sweep lane's
    empty-gateway guard."""
    endpoint_source = node["endpoint_source"]
    window = _window_dates(trip, leg)
    if endpoint_source is None:
        return {airport: set(window) for airport in leg["origins"]}
    bounds = _hard_bounds(trip, leg)
    stay = predecessor.get("stay_nights") if predecessor is not None else None
    chain = _landing_departures(slug, endpoint_source)
    override = endpoint_source.get("override") or {}
    if override.get("origins"):
        anchor = _successor_dates(set().union(*chain.values()), stay, bounds)
        return {airport: set(anchor) for airport in override["origins"]}
    dates = {airport: _successor_dates(days, stay, bounds) for airport, days in chain.items()}
    for src in endpoint_source.get("skip_sources", []):
        if "from" in src or "pairs" in src:
            reached = {
                airport: _successor_dates(days, src.get("stay_nights"), bounds)
                for airport, days in _landing_departures(slug, src).items()
            }
        else:
            reached = {airport: set(window) for airport in src["union"]}
        for airport, days in reached.items():
            dates.setdefault(airport, set()).update(days)
    if not dates:
        source = endpoint_source.get("from") or "carried union"
        raise NoData(f"cash pairs {node['id']!r} in {slug!r} has no gateways: {source} empty")
    return dates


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

    pair_keys = sorted(
        {
            (gateway, dest, date)
            for gateway, dates in gateway_dates.items()
            for dest in onward_dests
            if dest != gateway
            for date in dates
        }
    )
    bridge_pairs = [{"gateway": g, "onward_dest": d, "date": date} for g, d, date in pair_keys]
    envelope = _window_dates(trip, leg_intent)
    considered = len(
        set(pair_keys)
        | {
            (gateway, dest, date)
            for gateway in gateway_dates
            for dest in onward_dests
            if dest != gateway
            for date in envelope
        }
    )
    truncation: dict = {}
    if len(bridge_pairs) < considered:
        truncation["date_bound"] = {
            "offset_days": ARRIVAL_OFFSET_DAYS,
            "envelope": {"start": min(envelope), "end": max(envelope)},
            "considered": considered,
            "kept": len(bridge_pairs),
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
