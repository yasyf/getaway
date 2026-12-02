"""Cash-leg pricing for hybrid positioning hops (``getaway bridge <slug>``).

Prices each onward cash hop (gateway -> onward_dest, on the gateway-arrival date) through fli's
library API (Google Flights). Four hardenings from recorded papercuts are codified here:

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
  ``blocked`` state, and after three consecutive 429s the run stops asking fli: every remaining
  pair is ``blocked`` unless SerpApi, when a key is on file, prices it. Any other fli response
  resets the streak.

Spends no seats.aero quota. The cabin a cash leg is quoted in is the planner's per-leg call,
recorded as the leg's ``cabin``: one cabin, or a list whose cabins compete as distinct quotes. Each
pair is quoted in exactly what the leg declares, or in the trip's preferred cabin when it declares
none, and every quote and failure row names its cabin.
"""

import datetime as dt
import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

import click

from getaway import airports, fit, prefs, serp, trips
from getaway.paths import emit, map_errors, utcnow

Row = dict[str, Any]

# The OKA alias serializes to the shared member name "NAH"; the fix rewrites it back in ``format``'s
# request structure (encoding-independent), where an airport code is the only bare "NAH" string.
_ALIAS_FROM = "NAH"
_ALIAS_TO = "OKA"
_TOP_N = 5
_HTTP_TOO_MANY_REQUESTS = 429
_FLI_STOP_AFTER_BLOCKED = 3
_SEAT_TYPES = {
    "economy": "ECONOMY",
    "premium": "PREMIUM_ECONOMY",
    "business": "BUSINESS",
    "first": "FIRST",
}

_oka_installed = False


@dataclass(frozen=True)
class _SearchOutcome:
    results: list | None
    source: str
    failure_detail: str | None = None
    blocked: bool = False


def _rewrite_alias(obj: Any) -> Any:
    # A bare "NAH" string in the request structure is only ever the OKA-aliased airport code.
    if obj == _ALIAS_FROM:
        return _ALIAS_TO
    if isinstance(obj, list):
        return [_rewrite_alias(item) for item in obj]
    return obj


def _install_oka_fix() -> None:
    global _oka_installed
    if _oka_installed:
        return
    from fli.models.airport import Airport
    from fli.models.google_flights import flights as flights_model
    from fli.search import _decoders

    _decoders._AIRPORT_BY_CODE.setdefault("OKA", Airport["NAH"])
    original_format = flights_model.FlightSearchFilters.format

    def format(self: Any) -> list:  # rewrite the aliased NAH code so Google receives OKA
        return _rewrite_alias(original_format(self))

    flights_model.FlightSearchFilters.format = format
    _oka_installed = True


def _search_flights(origin: str, dest: str, date: str, cabin: str) -> list | None:
    _install_oka_fix()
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


class _FallbackSearch:
    def __init__(self) -> None:
        self.blocked_streak = 0

    def __call__(self, origin: str, dest: str, date: str, cabin: str) -> _SearchOutcome:
        from fli.search import SearchHTTPError

        if self.blocked_streak >= _FLI_STOP_AFTER_BLOCKED:
            skipped = (
                f"blocked: fli skipped after {_FLI_STOP_AFTER_BLOCKED} consecutive "
                f"HTTP {_HTTP_TOO_MANY_REQUESTS} responses"
            )
            return _fallback(origin, dest, date, cabin, skipped, blocked=True)
        try:
            results = _search_flights(origin, dest, date, cabin)
        except Exception as err:
            blocked = (
                isinstance(err, SearchHTTPError) and err.status_code == _HTTP_TOO_MANY_REQUESTS
            )
            self.blocked_streak = self.blocked_streak + 1 if blocked else 0
            reason = (
                f"blocked: fli HTTP {_HTTP_TOO_MANY_REQUESTS} from Google Flights"
                if blocked
                else f"search error: {err}"
            )
            return _fallback(origin, dest, date, cabin, reason, blocked)
        self.blocked_streak = 0
        if _priced(results):
            return _SearchOutcome(results, "fli")
        return _fallback(origin, dest, date, cabin, "no results returned", blocked=False)


def _local(value: dt.datetime) -> str:
    # Google Flights times are the airport's local wall clock — match the seats.aero naive shape.
    return value.replace(tzinfo=None).isoformat(timespec="minutes")


def _iata(airport: Any) -> str:
    # fli enum members give the IATA code via ``.name`` (raw string for serp); ``_rewrite_alias``
    # maps an OKA connection back off the aliased "NAH" member (upstream punitarani/fli#131).
    return _rewrite_alias(airport.name if isinstance(airport, Enum) else airport)


def _quote(gateway: str, dest: str, date: str, cabin: str, result: Any, source: str) -> dict:
    first, last = result.legs[0], result.legs[-1]
    return {
        "gateway": gateway,
        "onward_dest": dest,
        "date": date,
        "cabin": cabin,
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


def _price_pair(pair: Row, cabin: str, now: Callable[[], dt.datetime], search: Callable) -> dict:
    gateway, dest, date = pair["gateway"], pair["onward_dest"], pair["date"]
    base = {"gateway": gateway, "onward_dest": dest, "date": date, "cabin": cabin}
    local_today = airports.local_today(gateway, now())
    if dt.date.fromisoformat(date) < local_today:
        return {
            "state": "failed",
            **base,
            "reason": "departure date past in origin-local time",
            "retryable": False,
        }
    try:
        searched = search(gateway, dest, date, cabin)
    except Exception as err:  # Search backends surface HTTP/timeout/parse failures as exceptions.
        return {"state": "failed", **base, "reason": f"search error: {err}", "retryable": True}
    outcome = searched if isinstance(searched, _SearchOutcome) else _SearchOutcome(searched, "fli")
    priced = _priced(outcome.results)
    if not priced:
        # A viable positioning route with zero priced results reads as a failure to verify, never
        # as a confirmed absence of cash fares.
        return {
            "state": "blocked" if outcome.blocked else "failed",
            **base,
            "reason": outcome.failure_detail or "no results returned",
            "retryable": not outcome.blocked,
        }
    quote = _quote(gateway, dest, date, cabin, priced[0], outcome.source)
    return {"state": "quoted", "quote": quote}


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
    quotes: list[dict] = []
    failures: list[dict] = []
    for pair in onward["bridge_pairs"]:
        for cabin in cabins:
            priced = _price_pair(pair, cabin, now, search)
            if priced["state"] == "quoted":
                quotes.append(priced["quote"])
            else:
                failures.append({k: v for k, v in priced.items() if k != "state"})
    doc = {"quotes": quotes, "failures": failures}
    trips.artifact_write(slug, f"legs/{leg}/bridge.json", json.dumps(doc, separators=(",", ":")))
    trips.phase_done(slug, node_id, inputs_fp=inputs_fp, now=now)
    return {"quotes": len(quotes), "failures": len(failures)}


@click.command("bridge")
@click.argument("slug")
@click.option("--leg", required=True)
@map_errors
def bridge_cmd(slug: str, leg: str) -> None:
    emit(run(slug, leg))
