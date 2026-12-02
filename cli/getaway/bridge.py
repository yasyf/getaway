"""Cash pricing through fli's library API (Google Flights): ``getaway bridge`` and ``getaway cash``.

``getaway bridge <slug>`` prices each onward cash hop of a trip (gateway -> onward_dest, on the
gateway-arrival date); ``getaway cash`` quotes one direction with no trip at all. Both run one
search path, and five hardenings from recorded papercuts are codified in it:

* **OKA Airport-enum alias.** ``fli.models.Airport`` keys members by IATA code but values them by
  airport name; OKA (Naha, Okinawa) shares the value "Naha Airport" with NAH (Tahuna, Indonesia),
  so ``Airport['OKA']`` is a silent alias of ``Airport.NAH``. Every OKA query then goes to Google
  as NAH (zero flights, no error) and every response row citing "OKA" fails to decode. The fix
  patches both paths: the encoded request rewrites the aliased ``NAH`` token back to ``OKA``, and
  the decode cache learns ``OKA`` -> the shared member.
* **Origin-local "today".** A JST departure date can already be past while it is still evening in
  the Pacific; Google then returns zero itineraries silently. A pair whose date is past in the
  gateway's local day is a non-retryable ``failed`` state, never a priced quote.
* **Zero is a failure, not "no fare".** Zero results for a viable route surface as
  ``failed{retryability}`` — never as a "no cash fare" quote we can't actually stand behind.
* **429 is a block, not a retry.** Google answers a flagged client with HTTP 429 (behind its
  /sorry CAPTCHA), which fli surfaces as ``SearchHTTPError``. That pair is a non-retryable
  ``blocked`` state, and after three consecutive blocked responses the run stops asking fli: every
  remaining pair is ``blocked`` unless SerpApi, when a key is on file, prices it. Any other fli
  response resets the streak.
* **A page that is not Flights data is a block too.** A flagged client can also get a non-error
  response whose body is an HTML page (the /sorry CAPTCHA, or the ``302 Moved`` page pointing at
  it) instead of the ``)]}'``-prefixed Flights wire format. fli's wire parser drops such a body and
  reports no flights, so the bridge patches that parser to raise instead: the pair is ``blocked``
  like a 429 and counts toward the same streak, while a real empty answer (the wire format with no
  flight rows) stays "no results returned".
* **An empty answer after a block is the block again.** Once any pair in a run is ``blocked``, a
  later fli reply with no priced rows is ``blocked`` too and counts toward the streak: a flagged
  client also gets well-formed empty answers. With no earlier block, it stays "no results
  returned".

Spends no seats.aero quota. The cabin a cash leg is quoted in is the planner's per-leg call,
recorded as the leg's ``cabin``: one cabin, or a list whose cabins compete as distinct quotes. Each
pair is quoted in exactly what the leg declares, or in the trip's preferred cabin when it declares
none, and every quote and failure row names its cabin. ``getaway cash`` takes its cabins from
``--cabin`` and refuses a call over ``MAX_CASH_SEARCHES`` searches.
"""

import datetime as dt
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any

import click

from getaway import airports, fit, prefs, serp, trips
from getaway.constants import EXIT_NO_DATA
from getaway.paths import UsageError, emit, map_errors, utcnow

Row = dict[str, Any]

# The OKA alias serializes to the shared member name "NAH"; the fix rewrites it back in ``format``'s
# request structure (encoding-independent), where an airport code is the only bare "NAH" string.
_ALIAS_FROM = "NAH"
_ALIAS_TO = "OKA"
_TOP_N = 5
_HTTP_TOO_MANY_REQUESTS = 429
_FLI_STOP_AFTER_BLOCKED = 3
_EMPTY_AFTER_BLOCK = "blocked: fli returned no results after a block earlier in this run"
MAX_CASH_SEARCHES = 24
DEFAULT_CASH_TOP = 3
_DATE = click.DateTime(formats=["%Y-%m-%d"])
_SEAT_TYPES = {
    "economy": "ECONOMY",
    "premium": "PREMIUM_ECONOMY",
    "business": "BUSINESS",
    "first": "FIRST",
}

_fli_patched = False


@dataclass(frozen=True)
class _SearchOutcome:
    results: list | None
    source: str
    failure_detail: str | None = None
    blocked: bool = False


class _SoftBlockError(Exception):
    """Google answered a Flights search with a page that is not Flights data."""


def _rewrite_alias(obj: Any) -> Any:
    # A bare "NAH" string in the request structure is only ever the OKA-aliased airport code.
    if obj == _ALIAS_FROM:
        return _ALIAS_TO
    if isinstance(obj, list):
        return [_rewrite_alias(item) for item in obj]
    return obj


def _patch_fli() -> None:
    global _fli_patched
    if _fli_patched:
        return
    from fli.models.airport import Airport
    from fli.models.google_flights import flights as flights_model
    from fli.search import _decoders, _wire
    from fli.search import flights as flights_search

    _decoders._AIRPORT_BY_CODE.setdefault("OKA", Airport["NAH"])
    original_format = flights_model.FlightSearchFilters.format
    original_parse = flights_search.parse_first_wrb_payload

    def format(self: Any) -> list:  # rewrite the aliased NAH code so Google receives OKA
        return _rewrite_alias(original_format(self))

    def parse_first_wrb_payload(body: str | bytes) -> Any:  # fli reads a block page as no flights
        raw = body.encode() if isinstance(body, str) else body
        if not raw.lstrip().startswith(_wire._PREFIX):
            raise _SoftBlockError("Google Flights answered with a page that is not flights data")
        return original_parse(body)

    flights_model.FlightSearchFilters.format = format
    flights_search.parse_first_wrb_payload = parse_first_wrb_payload  # ty: ignore[invalid-assignment]
    _fli_patched = True


def _search_flights(origin: str, dest: str, date: str, cabin: str) -> list | None:
    _patch_fli()
    from fli.models import (
        Airport,
        FlightSearchFilters,
        FlightSegment,
        MaxStops,
        PassengerInfo,
        SeatType,
        SortBy,
        TripType,
    )
    from fli.search import SearchFlights

    segment = FlightSegment(
        departure_airport=[[Airport[origin], 0]],
        arrival_airport=[[Airport[dest], 0]],
        travel_date=date,
    )
    filters = FlightSearchFilters(
        trip_type=TripType.ONE_WAY,
        passenger_info=PassengerInfo(adults=1),
        flight_segments=[segment],
        seat_type=SeatType[_SEAT_TYPES[cabin]],
        stops=MaxStops.ANY,
        sort_by=SortBy.CHEAPEST,
    )
    return SearchFlights().search(filters, top_n=_TOP_N)


def _priced(results: list | None) -> list:
    return [result for result in (results or []) if result.price is not None]


def _fallback(
    origin: str, dest: str, date: str, cabin: str, fli_failure: str, blocked: bool
) -> _SearchOutcome:
    api_key = serp.resolve_api_key_if_available()
    if api_key is None:
        return _SearchOutcome(None, "fli", f"{fli_failure}; fallback: no serpapi key", blocked)
    return _SearchOutcome(
        serp.search(origin, dest, date, cabin, api_key=api_key),
        "serpapi",
    )


def _block_reason(err: Exception) -> str | None:
    from fli.search import SearchHTTPError

    if isinstance(err, _SoftBlockError):
        return f"blocked: {err}"
    if isinstance(err, SearchHTTPError) and err.status_code == _HTTP_TOO_MANY_REQUESTS:
        return f"blocked: fli HTTP {_HTTP_TOO_MANY_REQUESTS} from Google Flights"
    return None


class _FallbackSearch:
    def __init__(self) -> None:
        self.blocked_streak = 0
        self.seen_block = False

    def __call__(self, origin: str, dest: str, date: str, cabin: str) -> _SearchOutcome:
        if self.blocked_streak >= _FLI_STOP_AFTER_BLOCKED:
            skipped = (
                f"blocked: fli skipped after {_FLI_STOP_AFTER_BLOCKED} consecutive "
                "blocked responses"
            )
            return _fallback(origin, dest, date, cabin, skipped, blocked=True)
        try:
            results = _search_flights(origin, dest, date, cabin)
        except Exception as err:
            blocked = _block_reason(err)
            self.blocked_streak = self.blocked_streak + 1 if blocked else 0
            self.seen_block = self.seen_block or blocked is not None
            reason = blocked or f"search error: {err}"
            return _fallback(origin, dest, date, cabin, reason, blocked is not None)
        if _priced(results):
            self.blocked_streak = 0
            return _SearchOutcome(results, "fli")
        if self.seen_block:
            self.blocked_streak += 1
            return _fallback(origin, dest, date, cabin, _EMPTY_AFTER_BLOCK, blocked=True)
        self.blocked_streak = 0
        return _fallback(origin, dest, date, cabin, "no results returned", blocked=False)


def _local(value: dt.datetime) -> str:
    # Google Flights times are the airport's local wall clock — match the seats.aero naive shape.
    return value.replace(tzinfo=None).isoformat(timespec="minutes")


def _iata(airport: Any) -> str:
    # fli enum members give the IATA code via ``.name`` (raw string for serp); ``_rewrite_alias``
    # maps an OKA connection back off the aliased "NAH" member (upstream punitarani/fli#131).
    return _rewrite_alias(airport.name if isinstance(airport, Enum) else airport)


def _fare(result: Any, source: str) -> Row:
    first, last = result.legs[0], result.legs[-1]
    return {
        "source": source,
        "price": result.price,
        "currency": result.currency or "USD",
        "duration_minutes": result.duration,
        "stops": result.stops,
        "connections": [_iata(leg.arrival_airport) for leg in result.legs[:-1]],
        "airline": first.airline.name,
        "flight_number": first.flight_number,
        "departs_local": _local(first.departure_datetime),
        "arrives_local": _local(last.arrival_datetime),
    }


def _price(
    origin: str, dest: str, date: str, cabin: str, now: Callable[[], dt.datetime], search: Callable
) -> Row:
    if dt.date.fromisoformat(date) < airports.local_today(origin, now()):
        return {
            "state": "failed",
            "reason": "departure date past in origin-local time",
            "retryable": False,
        }
    try:
        searched = search(origin, dest, date, cabin)
    except Exception as err:  # Search backends surface HTTP/timeout/parse failures as exceptions.
        return {"state": "failed", "reason": f"search error: {err}", "retryable": True}
    outcome = searched if isinstance(searched, _SearchOutcome) else _SearchOutcome(searched, "fli")
    priced = sorted(_priced(outcome.results), key=lambda result: (result.price, result.duration))
    if not priced:
        return {
            "state": "blocked" if outcome.blocked else "failed",
            "reason": outcome.failure_detail or "no results returned",
            "retryable": not outcome.blocked,
        }
    return {"state": "quoted", "fares": [_fare(result, outcome.source) for result in priced]}


def _price_all(
    searches: Iterable[tuple[str, str, str, str]],
    endpoint_keys: tuple[str, str],
    now: Callable[[], dt.datetime],
    search: Callable,
) -> tuple[list[tuple[Row, list[Row]]], list[Row]]:
    """Price each ``(origin, dest, date, cabin)`` search, naming its endpoints ``endpoint_keys``.

    Returns the quoted searches, each its row keys beside its fares cheapest first (then
    shortest), and one failure row per unpriced search.
    """
    origin_key, dest_key = endpoint_keys
    quoted: list[tuple[Row, list[Row]]] = []
    failures: list[Row] = []
    for origin, dest, date, cabin in searches:
        where = {origin_key: origin, dest_key: dest, "date": date, "cabin": cabin}
        priced = _price(origin, dest, date, cabin, now, search)
        if priced["state"] == "quoted":
            quoted.append((where, priced["fares"]))
        else:
            failures.append({**where, "reason": priced["reason"], "retryable": priced["retryable"]})
    return quoted, failures


def _quoted_cabins(trip: dict, leg_id: str) -> list[str]:
    intent = next(entry for entry in trip["plan"]["legs"] if entry["id"] == leg_id)
    cabin = intent.get("cabin", fit.preferred_cabin(trip))
    return [cabin] if isinstance(cabin, str) else cabin


def run(
    slug: str,
    leg: str,
    now: Callable[[], dt.datetime] = utcnow,
    search: Callable | None = None,
) -> dict:
    search = search or _FallbackSearch()
    trip = trips.show(slug)
    prefs_doc = prefs.show()
    node_id = f"bridge:{leg}"
    inputs_fp = trips.capture_inputs_fp(trip, prefs_doc, node_id)
    onward = json.loads(trips.artifact_read(slug, f"legs/{leg}/onward.json"))
    cabins = _quoted_cabins(trip, leg)
    searches = [
        (pair["gateway"], pair["onward_dest"], pair["date"], cabin)
        for pair in onward["bridge_pairs"]
        for cabin in cabins
    ]
    quoted, failures = _price_all(searches, ("gateway", "onward_dest"), now, search)
    quotes = [{**where, **fares[0]} for where, fares in quoted]
    doc = {"quotes": quotes, "failures": failures}
    trips.artifact_write(slug, f"legs/{leg}/bridge.json", json.dumps(doc, separators=(",", ":")))
    trips.phase_done(slug, node_id, inputs_fp=inputs_fp, now=now)
    return {"quotes": len(quotes), "failures": len(failures)}


def _airport_codes(_ctx: click.Context, _param: click.Parameter, value: str) -> list[str]:
    codes = list(dict.fromkeys(code.strip() for code in value.split(",")))
    for code in codes:
        try:
            airports.zone(code)
        except airports.UnknownAirportError as err:
            raise click.BadParameter(f"{code!r} is not a known IATA airport code") from err
    return codes


def _cabins(_ctx: click.Context, _param: click.Parameter, value: str) -> list[str]:
    cabins = list(dict.fromkeys(cabin.strip() for cabin in value.split(",")))
    unknown = [cabin for cabin in cabins if cabin not in _SEAT_TYPES]
    if unknown:
        raise click.BadParameter(f"{', '.join(unknown)} not among {', '.join(_SEAT_TYPES)}")
    return cabins


def _quote_dates(
    dates: tuple[dt.datetime, ...], start: dt.datetime | None, end: dt.datetime | None
) -> list[str]:
    if dates:
        if start or end:
            raise UsageError("pass repeated --date or a --start/--end range, not both")
        return sorted({date.date().isoformat() for date in dates})
    if start is None or end is None:
        raise UsageError("pass repeated --date or both --start and --end")
    if end < start:
        raise UsageError("--end is before --start")
    span = (end - start).days
    return [(start + dt.timedelta(days=offset)).date().isoformat() for offset in range(span + 1)]


def cash(
    origins: list[str],
    dests: list[str],
    dates: list[str],
    cabins: list[str],
    top: int = DEFAULT_CASH_TOP,
    now: Callable[[], dt.datetime] = utcnow,
    search: Callable | None = None,
) -> dict:
    """Quote one direction in cash with no trip: every origin to every other dest, date, and cabin.

    Each quoted search keeps its ``top`` fares, cheapest first, then shortest; every unpriced one
    is a failure row with its typed reason. A request over ``MAX_CASH_SEARCHES`` searches is a
    usage error before any search runs.
    """
    searches = [
        (origin, dest, date, cabin)
        for origin in origins
        for dest in dests
        if origin != dest
        for date in dates
        for cabin in cabins
    ]
    if not searches:
        raise UsageError("--origin and --dest name the same one airport: no pair to quote")
    if len(searches) > MAX_CASH_SEARCHES:
        raise UsageError(
            f"{len(searches)} searches (pairs x dates x cabins) is over the cap of "
            f"{MAX_CASH_SEARCHES}: narrow --origin, --dest, the dates, or --cabin"
        )
    quoted, failures = _price_all(searches, ("origin", "dest"), now, search or _FallbackSearch())
    quotes = [{**where, "fares": fares[:top]} for where, fares in quoted]
    return {"quotes": quotes, "failures": failures}


@click.command("bridge")
@click.argument("slug")
@click.option("--leg", required=True)
@map_errors
def bridge_cmd(slug: str, leg: str) -> None:
    emit(run(slug, leg))


@click.command("cash")
@click.option(
    "--origin",
    "origins",
    required=True,
    callback=_airport_codes,
    help="Comma-listed origin IATA codes.",
)
@click.option(
    "--dest", "dests", required=True, callback=_airport_codes, help="Comma-listed dest IATA codes."
)
@click.option(
    "--date", "dates", type=_DATE, multiple=True, metavar="YYYY-MM-DD", help="Repeatable."
)
@click.option("--start", type=_DATE, metavar="YYYY-MM-DD", help="Range start, with --end.")
@click.option("--end", type=_DATE, metavar="YYYY-MM-DD", help="Range end, with --start.")
@click.option(
    "--cabin",
    "cabins",
    required=True,
    callback=_cabins,
    help="The cabin the traveller would sit in; comma-list cabins to let them compete.",
)
@click.option(
    "--top",
    type=click.IntRange(min=1),
    default=DEFAULT_CASH_TOP,
    show_default=True,
    help="Fares kept per pair, date, and cabin.",
)
@map_errors
def cash_cmd(
    origins: list[str],
    dests: list[str],
    dates: tuple[dt.datetime, ...],
    start: dt.datetime | None,
    end: dt.datetime | None,
    cabins: list[str],
    top: int,
) -> None:
    """Cash fares for one direction, no trip needed: fli, then SerpApi when a key is on file.

    Searches every origin against every other dest on each date (repeated --date, or a
    --start/--end range) in each --cabin, and prints the --top fares per search plus a failure row
    per unpriced one; a Google block is a non-retryable "blocked" failure, as is an empty answer
    after one, and three in a row stop fli for the rest of the call. Refuses more than 24
    searches (pairs x dates x cabins). Exits 4
    after printing the document when nothing priced.
    """
    doc = cash(origins, dests, _quote_dates(dates, start, end), cabins, top=top)
    emit(doc)
    if not doc["quotes"]:
        raise SystemExit(EXIT_NO_DATA)
