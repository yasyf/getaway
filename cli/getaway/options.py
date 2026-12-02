"""The answer-first fast path (``getaway options``): one direction, one process, one key resolve.

One padded ``/search`` over every origin and dest (all cabins, through the sweep path so each
endpoint carries its honest search state), a pick in the preferred cabin or above that covers
each of the stated window's dates before any date's second pick, spreads programs within a date,
and puts the padding last, ``/trips``
expansion of only the top picks (cache-first, through the journey expander), and a funding line
per option from the transfer registry plus, when balances are on file, the afford position. The
ordering is a retrieval ordering for a first look — in-window, then nonstop, then fewest
connections, then miles, with same-currency taxes breaking a tie inside the mileage band — never
the rank lanes. No date before today is searched.
"""

import datetime as dt
from collections.abc import Callable, Iterable
from itertools import groupby, zip_longest
from typing import Any

import click

from getaway import afford, prefs, registry
from getaway.constants import (
    CABIN_PREFIX,
    DEFAULT_QUOTA_FLOOR,
    GENERATION_CUTTING_COMPLETENESS,
    MILEAGE_BAND,
    PRESENTATION_LIMIT,
    cabin_rank,
)
from getaway.fit import _seat_sufficiency
from getaway.journeys import _Expander
from getaway.paths import UsageError, cache_db, emit, utcnow
from getaway.seats import _map_errors, _quota_remaining, cabin_rows
from getaway.shortlist import _dates_between
from getaway.store import NO_GENERATION, QuotaFloorError, connect, search_scope
from getaway.sweeps import _shift_date, _sweep_leg

DEFAULT_PAD_DAYS = 3
EXPANSION_ATTEMPTS_PER_OPTION = 2

Row = dict[str, Any]


def _codes(_ctx: click.Context, _param: click.Parameter, value: str) -> list[str]:
    return [code.strip() for code in value.split(",")]


def _iso_date(_ctx: click.Context, _param: click.Parameter, value: str) -> str:
    try:
        return dt.date.fromisoformat(value).isoformat()
    except ValueError as err:
        raise click.BadParameter(f"{value!r} is not a YYYY-MM-DD date") from err


def _interleave[T](groups: Iterable[list[T]]) -> list[T]:
    return [item for rank in zip_longest(*groups) for item in rank if item is not None]


def _candidates(rows: list[Row], letter: str, party: int, hard_avoid: set[str]) -> list[Row]:
    """Available rows in ``letter`` or any cabin above it, minus rows a known seat count rules out
    for the party (zero reads as unknown and stays) and rows flown only by hard-avoided carriers."""
    floor = cabin_rank(letter)
    candidates = []
    for row in rows:
        for cabin in cabin_rows(row):
            if not cabin["available"] or cabin_rank(cabin["cabin"]) < floor:
                continue
            seats = cabin["remaining_seats"]
            if seats and seats < party:
                continue
            airlines = [code for code in cabin["airlines"].split(", ") if code]
            if airlines and all(code in hard_avoid for code in airlines):
                continue
            candidates.append(
                {
                    "id": row["ID"],
                    "cabin": cabin["cabin"],
                    "date": row["Date"],
                    "source": row["Source"],
                    "origin": row["Route"]["OriginAirport"],
                    "dest": row["Route"]["DestinationAirport"],
                    "mileage": cabin["mileage_cost"],
                    "direct": cabin["direct"],
                    "updated_at": row["UpdatedAt"],
                }
            )
    return candidates


def _in_window(date: str, window: tuple[str, str]) -> bool:
    return window[0] <= date <= window[1]


def _endpoint_rank(codes: list[str], airport: str) -> int:
    return codes.index(airport) if airport in codes else len(codes)


def _interleaved(candidates: list[Row], origins: list[str], dests: list[str]) -> list[Row]:
    by_date: dict[str, dict[str, list[Row]]] = {}
    ordered = sorted(
        candidates,
        key=lambda c: (
            not c["direct"],
            c["mileage"],
            _endpoint_rank(origins, c["origin"]),
            _endpoint_rank(dests, c["dest"]),
            c["date"],
            c["id"],
            c["cabin"],
        ),
    )
    for cand in ordered:
        by_date.setdefault(cand["date"], {}).setdefault(cand["source"], []).append(cand)
    return _interleave(_interleave(by_program.values()) for by_program in by_date.values())


def _diversified(
    candidates: list[Row], window: tuple[str, str], origins: list[str], dests: list[str]
) -> list[Row]:
    """Every in-window candidate ahead of every padded one. Within each, candidates order nonstop
    first, then by miles, then by how early their origin and dest sit in the caller's lists (an
    airport reached only through a region code ranks after every named one), and interleave so
    each date's best leads before any date's second pick, and within a date each program's best
    leads before any program's second."""
    inside = [cand for cand in candidates if _in_window(cand["date"], window)]
    padded = [cand for cand in candidates if not _in_window(cand["date"], window)]
    return _interleaved(inside, origins, dests) + _interleaved(padded, origins, dests)


def _funding(program: str, miles_needed: int, prefs_doc: dict, balances_known: bool) -> Row:
    """Transfer paths into ``program`` sized for ``miles_needed``; with balances on file, the
    afford position (balance, shortfall, per-path coverage) rides along, else balances read
    ``unknown`` and each path is sized for the whole award."""
    position = afford.afford(program, miles_needed, prefs_doc)
    banks = registry.banks()
    paths = []
    for path in position["transfer_paths"]:
        line = {
            "bank": path["bank"],
            "currency": banks[path["bank"]]["currency"],
            "ratio": path["ratio"],
            "points_required": path["points_required"],
            "card_access": path["card_access"],
            "note": path["note"],
        }
        if balances_known:
            line |= {"bank_balance": path["bank_balance"], "covers": path["covers"]}
        paths.append(line)
    funding = {
        "program": program,
        "miles_needed": miles_needed,
        "bank_transferable": bool(paths),
        "transfer_paths": paths,
    }
    if not balances_known:
        return funding | {"balances": "unknown"}
    return funding | {
        "balances": "on_file",
        "balance": position["balance"],
        "covered": position["covered"],
        "shortfall": position["shortfall"],
    }


def _taxes(program: str, detail: Row) -> Row:
    """Per-person taxes in minor units with their currency. A program that reports no currency
    gets no amount, only a note, so a unitless number never reads as a price."""
    if detail["taxes_currency"] is None:
        return {
            "taxes_per_person": None,
            "taxes_note": f"{program} does not report a taxes currency",
        }
    return {
        "taxes_per_person": {
            "amount_minor": detail["total_taxes"],
            "currency": detail["taxes_currency"],
        }
    }


def _option(cand: Row, detail: Row, fetched_at: str, seats: Row, window: tuple[str, str]) -> Row:
    segments = detail["segments"]
    return {
        "id": cand["id"],
        "program": cand["source"],
        "cabin": cand["cabin"],
        "date": cand["date"],
        "in_window": _in_window(cand["date"], window),
        "origin": segments[0]["origin"],
        "dest": segments[-1]["dest"],
        "miles_per_person": detail["mileage"],
        **_taxes(cand["source"], detail),
        "connections": len(segments) - 1,
        "departs_local": segments[0]["departs_local"],
        "arrives_local": segments[-1]["arrives_local"],
        "total_duration_minutes": detail["total_duration"],
        "layovers_minutes": detail["layovers"],
        "segments": segments,
        "seats": seats,
        "booking_links": detail["booking_links"],
        "fetched_at": fetched_at,
        "availability_updated_at": cand["updated_at"],
    }


def _in_window_cut(
    ordered: list[Row], outcomes: dict[tuple[str, str], str], window: tuple[str, str]
) -> Row:
    """How the in-window candidates fared: considered, kept, and the count left out per reason —
    ``not_expanded`` for one never attempted (slots filled, attempts or quota exhausted)."""
    inside = [cand for cand in ordered if _in_window(cand["date"], window)]
    cut: Row = {"considered": len(inside), "kept": 0}
    for cand in inside:
        outcome = outcomes.get((cand["id"], cand["cabin"]), "not_expanded")
        if outcome == "kept":
            cut["kept"] += 1
        else:
            cut[outcome] = cut.get(outcome, 0) + 1
    return cut


def _band_clusters(tier: list[Row]) -> list[list[Row]]:
    clusters: list[list[Row]] = []
    for option in tier:
        ceiling = clusters[-1][0]["miles_per_person"] * (1 + MILEAGE_BAND) if clusters else 0
        if option["miles_per_person"] <= ceiling:
            clusters[-1].append(option)
        else:
            clusters.append([option])
    return clusters


def _by_fee(cluster: list[Row]) -> list[Row]:
    slots_by_currency: dict[str, list[int]] = {}
    for slot, option in enumerate(cluster):
        if option["taxes_per_person"] is not None:
            currency = option["taxes_per_person"]["currency"]
            slots_by_currency.setdefault(currency, []).append(slot)
    ordered = list(cluster)
    for slots in slots_by_currency.values():
        by_fee = sorted(
            (cluster[slot] for slot in slots),
            key=lambda o: o["taxes_per_person"]["amount_minor"],
        )
        for slot, option in zip(slots, by_fee, strict=True):
            ordered[slot] = option
    return ordered


def _ordered(picked: list[Row]) -> list[Row]:
    """In-window first, then connections, then miles. Within one in-window and connections tier,
    options whose miles sit inside ``MILEAGE_BAND`` of their cluster's cheapest are tied, and tied
    options sharing a taxes currency order by taxes; an unreported or different currency keeps
    its miles-order slot. Nothing converts cash to miles."""
    by_miles = sorted(
        picked,
        key=lambda o: (
            not o["in_window"],
            o["connections"],
            o["miles_per_person"],
            o["date"],
            o["id"],
        ),
    )
    ordered: list[Row] = []
    for _, tier in groupby(by_miles, key=lambda o: (o["in_window"], o["connections"])):
        for cluster in _band_clusters(list(tier)):
            ordered.extend(_by_fee(cluster))
    return ordered


def _expand(
    expander: _Expander, ordered: list[Row], top: int, party: int, window: tuple[str, str]
) -> tuple[list[Row], Row, Row]:
    """Expand down the diversified order until ``top`` options land, backfilling a pick with no
    itinerary in its cabin or a known seat shortfall, within a bounded number of attempts. The
    picks come back in :func:`_ordered` order with the in-window tally beside them."""
    picked: list[Row] = []
    outcomes: dict[tuple[str, str], str] = {}
    stats = {"attempted": 0, "no_itinerary": 0, "insufficient_seats": 0, "quota_stopped": False}
    for cand in ordered[: top * EXPANSION_ATTEMPTS_PER_OPTION]:
        if len(picked) == top:
            break
        try:
            expanded = expander.expand(cand["id"], cand["cabin"])
        except QuotaFloorError:
            stats["quota_stopped"] = True
            break
        stats["attempted"] += 1
        if expanded is None:
            stats["no_itinerary"] += 1
            outcomes[cand["id"], cand["cabin"]] = "no_itinerary"
            continue
        detail, fetched_at = expanded
        seats = _seat_sufficiency(detail, party)
        if seats["state"] == "insufficient":
            stats["insufficient_seats"] += 1
            outcomes[cand["id"], cand["cabin"]] = "insufficient_seats"
            continue
        outcomes[cand["id"], cand["cabin"]] = "kept"
        picked.append(_option(cand, detail, fetched_at, seats, window))
    return _ordered(picked), stats, _in_window_cut(ordered, outcomes, window)


def _calendar(
    rows: list[Row], letter: str, searched: list[Row], window: tuple[str, str]
) -> list[Row]:
    """Per searched date, each program's cheapest available ``letter`` row, plus its cheapest
    nonstop when the cheapest connects. A date with no row is an empty ``programs`` map, and an
    unsearched span has no days at all."""
    if not searched:
        return []
    cells: dict[str, dict[str, list[Row]]] = {}
    for row in rows:
        for cabin in cabin_rows(row):
            if cabin["cabin"] != letter or not cabin["available"]:
                continue
            route = f"{row['Route']['OriginAirport']}-{row['Route']['DestinationAirport']}"
            cell = {
                "miles": cabin["mileage_cost"],
                "direct": cabin["direct"],
                "seats": cabin["remaining_seats"],
                "route": route,
            }
            cells.setdefault(row["Date"], {}).setdefault(row["Source"], []).append(cell)
    start = min(span["start"] for span in searched)
    end = max(span["end"] for span in searched)
    days = []
    for date in sorted(_dates_between(start, end)):
        programs: dict[str, Row] = {}
        for program, program_cells in cells.get(date, {}).items():
            best = min(program_cells, key=lambda c: (c["miles"], not c["direct"], c["route"]))
            nonstops = [c for c in program_cells if c["direct"]]
            if not best["direct"] and nonstops:
                nonstop = min(nonstops, key=lambda c: (c["miles"], c["route"]))
                best = best | {"nonstop": {k: nonstop[k] for k in ("miles", "seats", "route")}}
            programs[program] = best
        days.append(
            {
                "date": date,
                "in_window": window[0] <= date <= window[1],
                "programs": dict(sorted(programs.items(), key=lambda kv: (kv[1]["miles"], kv[0]))),
            }
        )
    return days


def options(
    origins: list[str],
    dests: list[str],
    start: str,
    end: str,
    cabin: str,
    party: int = 1,
    top: int = PRESENTATION_LIMIT,
    pad: int = DEFAULT_PAD_DAYS,
    trip: str | None = None,
    label: str | None = None,
    quota_floor: int = DEFAULT_QUOTA_FLOOR,
    now: Callable[[], dt.datetime] = utcnow,
) -> Row:
    """Answer one direction: ranked expanded options with funding lines, a per-date calendar over
    the padded window, and the search's honest states. ``trip`` and ``label`` together ingest the
    rows under that trip's sweep label, as ``getaway search`` does."""
    if start > end:
        raise UsageError(f"--start {start} is after --end {end}")
    today = now().date().isoformat()
    if end < today:
        raise UsageError(f"--end {end} is before today {today}")
    if (trip is None) != (label is None):
        raise UsageError("--trip and --label go together")
    letter = CABIN_PREFIX[cabin]
    window = (start, end)
    store = connect(cache_db(), now=now)
    base_generation = (
        store.pin_generation(trip, label)
        if trip is not None and label is not None
        else NO_GENERATION
    )
    watermark = store.global_watermark()
    expander = _Expander(store, quota_floor)
    leg = {
        "kind": "search",
        "path": "/search",
        "origins": origins,
        "dests": dests,
        "endpoints": dests,
        "endpoint_field": "dest",
        "window": (_shift_date(start, -pad), _shift_date(end, pad)),
    }
    swept = _sweep_leg(expander._seats_client(), leg, {}, earliest=today)
    sweep = (
        {
            "trip_slug": trip,
            "label": label,
            "kind": "search",
            "params": {"origins": origins, "dests": dests},
            "started_at": now().isoformat(),
        }
        if trip is not None
        else None
    )
    store.ingest(
        swept["rows"],
        sweep=sweep,
        complete=swept["completeness"] in GENERATION_CUTTING_COMPLETENESS,
        base_generation=base_generation,
        scope=search_scope(origins, dests, swept["rows"], swept["searched"]),
        watermark=watermark,
    )
    prefs_doc = prefs.load_or_empty()
    hard_avoid = {
        entry["code"]
        for entry in prefs_doc.get("avoid_airlines", [])
        if entry["strength"] == "hard"
    }
    ordered = _diversified(
        _candidates(swept["rows"], letter, party, hard_avoid), window, origins, dests
    )
    picked, expansion, in_window = _expand(expander, ordered, top, party, window)
    balances_known = prefs.configured()
    for rank, option in enumerate(picked, start=1):
        option["rank"] = rank
        option["funding"] = _funding(
            option["program"], option["miles_per_person"] * party, prefs_doc, balances_known
        )
    search_quota_stopped = any(
        state.get("reason") == "quota_budget" for state in swept["search_states"].values()
    )
    doc = {
        "query": {
            "origins": origins,
            "dests": dests,
            "window": {"start": start, "end": end},
            "cabin": cabin,
            "party": party,
        },
        "options": picked,
        "calendar": _calendar(swept["rows"], letter, swept["searched"], window),
        "search_state": swept["completeness"],
        "search_states": swept["search_states"],
        "searched": swept["searched"],
        "rows": len(swept["rows"]),
        "candidates": len(ordered),
        "expansion": expansion,
        "fetched_at": now().isoformat(),
        "quota_stopped": search_quota_stopped or expansion["quota_stopped"],
        "quota_remaining": _quota_remaining(store),
    }
    if in_window["kept"] < in_window["considered"]:
        doc["truncation"] = {"in_window": in_window}
    return doc


@click.command("options")
@click.option(
    "--origin", "origins", required=True, callback=_codes, help="Comma list: IATA or region codes."
)
@click.option(
    "--dest", "dests", required=True, callback=_codes, help="Comma list: IATA or region codes."
)
@click.option(
    "--start",
    required=True,
    callback=_iso_date,
    help="First date of the stated window (YYYY-MM-DD).",
)
@click.option(
    "--end", required=True, callback=_iso_date, help="Last date of the stated window (YYYY-MM-DD)."
)
@click.option(
    "--cabin",
    required=True,
    type=click.Choice(list(CABIN_PREFIX)),
    help="Preferred cabin; higher cabins compete, every cabin is fetched.",
)
@click.option("--party", type=click.IntRange(min=1), default=1, show_default=True)
@click.option(
    "--top",
    type=click.IntRange(min=1),
    default=PRESENTATION_LIMIT,
    show_default=True,
    help="Options to expand.",
)
@click.option(
    "--pad",
    type=click.IntRange(min=0),
    default=DEFAULT_PAD_DAYS,
    show_default=True,
    help="Days searched either side of the window.",
)
@click.option("--trip", help="Ingest rows under this trip slug (with --label).")
@click.option("--label", help="Sweep label for --trip, e.g. outbound or return.")
@click.option("--quota-floor", type=int, default=DEFAULT_QUOTA_FLOOR, show_default=True)
@_map_errors
def options_cmd(
    origins: list[str],
    dests: list[str],
    start: str,
    end: str,
    cabin: str,
    party: int,
    top: int,
    pad: int,
    trip: str | None,
    label: str | None,
    quota_floor: int,
) -> None:
    """One direction's award options in one call: search, pick, expand, fund.

    Searches every origin and dest over the window padded by --pad days, never before today, picks
    up to --top rows in --cabin or above (every window date with a row before any date's second
    pick, programs spread within a date, padded dates filling the rest; each pick nonstop first,
    then miles, then the earlier-listed --origin and --dest), expands each to its real itinerary,
    and attaches the transfer paths that fund it. Options print in-window first, then fewest
    connections, then miles, with same-currency taxes breaking a tie inside the mileage band. An
    in-window row left out is counted under truncation. The order is a retrieval ordering for a
    first look, not the rank lanes. Exits 1 after printing the document when the quota floor
    stopped the search or an expansion.
    """
    doc = options(
        origins,
        dests,
        start,
        end,
        cabin,
        party=party,
        top=top,
        pad=pad,
        trip=trip,
        label=label,
        quota_floor=quota_floor,
        now=utcnow,
    )
    emit(doc)
    if doc["quota_stopped"]:
        raise QuotaFloorError(
            f"seats.aero quota floor {quota_floor} reached: printed a partial answer"
        )
