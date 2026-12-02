import datetime as dt
import json
import sys
import types
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import CliRunner
from fli.search import SearchHTTPError
from fli.search.client import Client

from getaway import airports, bridge, cli, prefs, trips
from getaway.constants import EXIT_NO_DATA, EXIT_OK, EXIT_USAGE
from getaway.paths import UsageError

FROZEN = dt.datetime(2026, 9, 1, 12, 0, 0, tzinfo=dt.timezone.utc)  # 21:00 in JST
SLUG = "2026-09-warm"
FIXTURES = Path(__file__).parent / "fixtures"


def clock() -> Callable[[], dt.datetime]:
    return lambda: FROZEN


def fake_leg(
    *,
    airline: str = "NH",
    fn: str = "NH1",
    dep_airport: object = "NRT",
    arr_airport: object = "OKA",
    dep: dt.datetime = dt.datetime(2026, 9, 10, 9, 0),
    arr: dt.datetime = dt.datetime(2026, 9, 10, 12, 0),
) -> object:
    return types.SimpleNamespace(
        airline=types.SimpleNamespace(name=airline),
        flight_number=fn,
        departure_airport=dep_airport,
        arrival_airport=arr_airport,
        departure_datetime=dep,
        arrival_datetime=arr,
    )


def fake_result(
    price: float | None,
    *,
    currency: str = "USD",
    duration: int = 180,
    stops: int = 0,
    airline: str = "NH",
    fn: str = "NH1",
    dep: dt.datetime = dt.datetime(2026, 9, 10, 9, 0),
    arr: dt.datetime = dt.datetime(2026, 9, 10, 12, 0),
) -> object:
    leg = fake_leg(airline=airline, fn=fn, dep=dep, arr=arr)
    return types.SimpleNamespace(
        price=price, currency=currency, duration=duration, stops=stops, legs=[leg]
    )


def multi_result(price: float | None, legs: list[object], *, duration: int = 300) -> object:
    return types.SimpleNamespace(
        price=price, currency="USD", duration=duration, stops=len(legs) - 1, legs=legs
    )


def make_trip(
    cabin: str = "economy", leg: dict | None = None, preferences: dict | None = None
) -> None:
    prefs.init()
    trips.new(SLUG, now=clock())
    trips.set_patch(
        SLUG,
        {
            "cabin": cabin,
            "party": 1,
            "window": {"start": "2026-09-01", "end": "2026-09-30", "trip_length_days": 10},
            "plan": {
                "legs": [{"origins": ["SFO"], "mode": "cash", "dests": ["OKA"], **(leg or {})}],
                "preferences": preferences or {},
            },
        },
    )


def write_onward(pairs: list[dict]) -> None:
    trips.artifact_write(
        SLUG, "legs/outbound/onward.json", json.dumps({"minima": [], "bridge_pairs": pairs})
    )


def bridge_out() -> dict:
    return json.loads(trips.artifact_read(SLUG, "legs/outbound/bridge.json"))


PAIR = {"gateway": "NRT", "onward_dest": "OKA", "date": "2026-09-10"}


def valid_quote(**overrides: object) -> dict:
    quote = {
        "gateway": "NRT",
        "onward_dest": "OKA",
        "date": "2026-09-10",
        "cabin": "economy",
        "source": "fli",
        "price": 120.0,
        "currency": "USD",
        "duration_minutes": 180,
        "stops": 1,
        "connections": ["FUK"],
        "airline": "NH",
        "flight_number": "NH1",
        "departs_local": "2026-09-10T07:15",
        "arrives_local": "2026-09-10T12:15",
    }
    quote.update(overrides)
    return quote


def write_bridge(quote: dict) -> None:
    trips.artifact_write(
        SLUG, "legs/outbound/bridge.json", json.dumps({"quotes": [quote], "failures": []})
    )


def test_validator_rejects_missing_connections(getaway_home: Path) -> None:
    make_trip()
    quote = valid_quote()
    del quote["connections"]
    with pytest.raises(UsageError, match="connections"):
        write_bridge(quote)


def test_validator_rejects_non_string_connections(getaway_home: Path) -> None:
    make_trip()
    with pytest.raises(UsageError, match="connections must be a list of strings"):
        write_bridge(valid_quote(connections=[123]))


@pytest.mark.parametrize(
    ("stops", "connections"),
    [(1, []), (0, ["FUK"]), (2, ["FUK"])],
    ids=["too-few", "too-many-for-nonstop", "too-few-for-two-stop"],
)
def test_validator_rejects_connections_length_mismatch(
    getaway_home: Path, stops: int, connections: list[str]
) -> None:
    make_trip()
    with pytest.raises(UsageError, match="one airport per stop"):
        write_bridge(valid_quote(stops=stops, connections=connections))


def test_quotes_the_cheapest_priced_result(getaway_home: Path) -> None:
    make_trip()
    write_onward([PAIR])

    def search(g: str, d: str, date: str, cabin: str) -> list:
        return [fake_result(120.0, airline="NH", fn="NH303"), fake_result(200.0)]

    assert bridge.run(SLUG, "outbound", now=clock(), search=search) == {"quotes": 1, "failures": 0}
    quote = bridge_out()["quotes"][0]
    assert quote == {
        "gateway": "NRT",
        "onward_dest": "OKA",
        "date": "2026-09-10",
        "cabin": "economy",
        "source": "fli",
        "price": 120.0,
        "currency": "USD",
        "duration_minutes": 180,
        "stops": 0,
        "connections": [],
        "airline": "NH",
        "flight_number": "NH303",
        "departs_local": "2026-09-10T09:00",  # real observed Google Flights clock
        "arrives_local": "2026-09-10T12:00",
    }


@pytest.mark.parametrize(
    ("cabin", "leg", "preferences", "expected_cabins"),
    [
        pytest.param("business", {"cabin": "economy"}, {}, ["economy"], id="leg-declares-one"),
        pytest.param(
            "business",
            {"cabin": ["premium", "business"]},
            {},
            ["premium", "business"],
            id="leg-declares-cabins-to-compete",
        ),
        pytest.param("business", {}, {}, ["business"], id="undeclared-quotes-trip-cabin"),
        pytest.param(
            "economy",
            {},
            {"cabin": {"value": "first", "priority": "primary"}},
            ["first"],
            id="undeclared-quotes-cabin-preference",
        ),
    ],
)
def test_bridge_quotes_exactly_the_declared_cabins(
    getaway_home: Path, cabin: str, leg: dict, preferences: dict, expected_cabins: list[str]
) -> None:
    make_trip(cabin, leg, preferences)
    write_onward([PAIR])
    calls: list[tuple[str, str, str, str]] = []

    def search(g: str, d: str, date: str, cabin: str) -> list:
        calls.append((g, d, date, cabin))
        return [fake_result(120.0)]

    assert bridge.run(SLUG, "outbound", now=clock(), search=search) == {
        "quotes": len(expected_cabins),
        "failures": 0,
    }
    assert calls == [("NRT", "OKA", "2026-09-10", c) for c in expected_cabins]
    assert [q["cabin"] for q in bridge_out()["quotes"]] == expected_cabins


def test_failure_row_names_the_cabin_it_failed_for(getaway_home: Path) -> None:
    make_trip("business", {"cabin": ["economy", "business"]})
    write_onward([PAIR])

    def search(g: str, d: str, date: str, cabin: str) -> list | None:
        return [fake_result(120.0)] if cabin == "economy" else None

    assert bridge.run(SLUG, "outbound", now=clock(), search=search) == {"quotes": 1, "failures": 1}
    doc = bridge_out()
    assert [q["cabin"] for q in doc["quotes"]] == ["economy"]
    assert doc["failures"] == [
        {
            "gateway": "NRT",
            "onward_dest": "OKA",
            "date": "2026-09-10",
            "cabin": "business",
            "reason": "no results returned",
            "retryable": True,
        }
    ]


@pytest.mark.parametrize(
    ("cabin", "seat_type"),
    [
        ("economy", "ECONOMY"),
        ("premium", "PREMIUM_ECONOMY"),
        ("business", "BUSINESS"),
        ("first", "FIRST"),
    ],
)
def test_search_flights_requests_the_cabin_seat_type(
    monkeypatch: pytest.MonkeyPatch, cabin: str, seat_type: str
) -> None:
    from fli.models import FlightSearchFilters, SeatType
    from fli.search import SearchFlights

    requested: list[SeatType] = []

    def fake_search(self: SearchFlights, filters: FlightSearchFilters, top_n: int) -> list:
        requested.append(filters.seat_type)
        return []

    monkeypatch.setattr(SearchFlights, "search", fake_search)
    date = (dt.date.today() + dt.timedelta(days=365)).isoformat()
    assert bridge._search_flights("NRT", "OKA", date, cabin) == []
    assert requested == [SeatType[seat_type]]


def test_serpapi_fallback_requests_each_cabin(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_trip("business", {"cabin": ["economy", "business"]})
    write_onward([PAIR])
    calls: list[str] = []

    def serp_search(
        origin: str, dest: str, date: str, cabin: str, api_key: str | None = None
    ) -> list:
        calls.append(cabin)
        return [fake_result(90.0 if cabin == "economy" else 640.0)]

    monkeypatch.setattr(bridge, "_search_flights", lambda g, d, date, cabin: None)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: "serp-key")
    monkeypatch.setattr(bridge.serp, "search", serp_search)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 2, "failures": 0}
    assert calls == ["economy", "business"]
    assert [(q["cabin"], q["source"], q["price"]) for q in bridge_out()["quotes"]] == [
        ("economy", "serpapi", 90.0),
        ("business", "serpapi", 640.0),
    ]


def test_connections_from_fli_multi_leg_are_non_final_arrival_iata(getaway_home: Path) -> None:
    from fli.models import Airport

    make_trip()
    write_onward([PAIR])
    legs = [
        fake_leg(
            fn="NH1",
            dep_airport=Airport["NRT"],
            arr_airport=Airport["FUK"],
            dep=dt.datetime(2026, 9, 10, 7, 15),
            arr=dt.datetime(2026, 9, 10, 9, 25),
        ),
        fake_leg(
            fn="NH2",
            dep_airport=Airport["FUK"],
            arr_airport=Airport["OKA"],
            dep=dt.datetime(2026, 9, 10, 10, 30),
            arr=dt.datetime(2026, 9, 10, 12, 15),
        ),
    ]
    result = bridge.run(
        SLUG, "outbound", now=clock(), search=lambda g, d, date, cabin: [multi_result(280.0, legs)]
    )
    assert result == {"quotes": 1, "failures": 0}
    quote = bridge_out()["quotes"][0]
    assert quote["stops"] == 1
    assert quote["connections"] == ["FUK"]  # non-final arrival, decoded off the fli Airport enum
    assert quote["departs_local"] == "2026-09-10T07:15"
    assert quote["arrives_local"] == "2026-09-10T12:15"


def test_connections_from_fli_multi_leg_rewrites_oka_alias(getaway_home: Path) -> None:
    from fli.models import Airport

    make_trip()
    write_onward([PAIR])
    legs = [
        fake_leg(
            fn="NH1",
            dep_airport=Airport["HND"],
            arr_airport=Airport["OKA"],
            dep=dt.datetime(2026, 9, 10, 7, 15),
            arr=dt.datetime(2026, 9, 10, 9, 25),
        ),
        fake_leg(
            fn="NH2",
            dep_airport=Airport["OKA"],
            arr_airport=Airport["TPE"],
            dep=dt.datetime(2026, 9, 10, 10, 30),
            arr=dt.datetime(2026, 9, 10, 12, 15),
        ),
    ]
    result = bridge.run(
        SLUG, "outbound", now=clock(), search=lambda g, d, date, cabin: [multi_result(280.0, legs)]
    )
    assert result == {"quotes": 1, "failures": 0}
    quote = bridge_out()["quotes"][0]
    assert quote["stops"] == 1
    assert quote["connections"] == ["OKA"]  # aliased NAH member rewritten back to OKA


def test_connections_from_serp_multi_leg_are_non_final_arrival_iata(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_trip()
    write_onward([PAIR])
    legs = [
        fake_leg(fn="UA1", dep_airport="NRT", arr_airport="FUK"),
        fake_leg(fn="NH2", dep_airport="FUK", arr_airport="OKA"),
    ]
    monkeypatch.setattr(bridge, "_search_flights", lambda g, d, date, cabin: None)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: "serp-key")
    monkeypatch.setattr(
        bridge.serp,
        "search",
        lambda o, d, date, cabin, api_key=None: [multi_result(280.0, legs)],
    )

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 1, "failures": 0}
    quote = bridge_out()["quotes"][0]
    assert quote["source"] == "serpapi"
    assert quote["stops"] == 1
    assert quote["connections"] == ["FUK"]  # non-final arrival, the raw serp IATA string


def test_zero_results_is_failed_never_no_fare(getaway_home: Path) -> None:
    make_trip()
    write_onward([PAIR])
    assert bridge.run(SLUG, "outbound", now=clock(), search=lambda g, d, date, cabin: None) == {
        "quotes": 0,
        "failures": 1,
    }
    doc = bridge_out()
    assert doc["quotes"] == []  # a viable route with zero results is never a "no cash fare" quote
    failure = doc["failures"][0]
    assert failure["reason"] == "no results returned"
    assert failure["retryable"] is True


def test_only_unpriced_results_is_failed(getaway_home: Path) -> None:
    make_trip()
    write_onward([PAIR])
    result = bridge.run(
        SLUG, "outbound", now=clock(), search=lambda g, d, date, cabin: [fake_result(None)]
    )
    assert result == {"quotes": 0, "failures": 1}
    assert bridge_out()["failures"][0]["retryable"] is True


def test_search_exception_is_retryable_failure(getaway_home: Path) -> None:
    make_trip()
    write_onward([PAIR])

    def boom(g: str, d: str, date: str, cabin: str) -> list:
        raise RuntimeError("google 500")

    assert bridge.run(SLUG, "outbound", now=clock(), search=boom) == {"quotes": 0, "failures": 1}
    failure = bridge_out()["failures"][0]
    assert failure["retryable"] is True
    assert "search error" in failure["reason"]


def test_fli_success_never_calls_serpapi(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_trip()
    write_onward([PAIR])
    serp_calls: list[str] = []

    monkeypatch.setattr(bridge, "_search_flights", lambda g, d, date, cabin: [fake_result(120.0)])

    def resolve_api_key_if_available() -> str:
        serp_calls.append("resolve")
        return "serp-key"

    def serp_search(
        origin: str, dest: str, date: str, cabin: str, api_key: str | None = None
    ) -> list:
        serp_calls.append("search")
        return [fake_result(90.0)]

    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", resolve_api_key_if_available)
    monkeypatch.setattr(bridge.serp, "search", serp_search)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 1, "failures": 0}
    assert serp_calls == []
    assert bridge_out()["quotes"][0]["source"] == "fli"


def test_fli_error_falls_back_to_serpapi(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_trip()
    write_onward([PAIR])
    calls: list[tuple] = []

    def fli_search(origin: str, dest: str, date: str, cabin: str) -> list:
        raise RuntimeError("google 500")

    def serp_search(
        origin: str, dest: str, date: str, cabin: str, api_key: str | None = None
    ) -> list:
        calls.append((origin, dest, date, cabin, api_key))
        return [fake_result(90.0, airline="JL", fn="JL901")]

    monkeypatch.setattr(bridge, "_search_flights", fli_search)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: "serp-key")
    monkeypatch.setattr(bridge.serp, "search", serp_search)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 1, "failures": 0}
    assert calls == [("NRT", "OKA", "2026-09-10", "economy", "serp-key")]
    assert bridge_out()["quotes"][0] == {
        "gateway": "NRT",
        "onward_dest": "OKA",
        "date": "2026-09-10",
        "cabin": "economy",
        "source": "serpapi",
        "price": 90.0,
        "currency": "USD",
        "duration_minutes": 180,
        "stops": 0,
        "connections": [],
        "airline": "JL",
        "flight_number": "JL901",
        "departs_local": "2026-09-10T09:00",
        "arrives_local": "2026-09-10T12:00",
    }


@pytest.mark.parametrize(
    "fli_results",
    [None, [], [fake_result(None)]],
    ids=["none", "empty", "unpriced"],
)
def test_fli_without_priced_results_falls_back_to_serpapi(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, fli_results: list | None
) -> None:
    make_trip()
    write_onward([PAIR])
    calls: list[tuple] = []

    monkeypatch.setattr(bridge, "_search_flights", lambda g, d, date, cabin: fli_results)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: "serp-key")

    def serp_search(
        origin: str, dest: str, date: str, cabin: str, api_key: str | None = None
    ) -> list:
        calls.append((origin, dest, date, cabin, api_key))
        return [fake_result(80.0)]

    monkeypatch.setattr(bridge.serp, "search", serp_search)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 1, "failures": 0}
    assert calls == [("NRT", "OKA", "2026-09-10", "economy", "serp-key")]
    assert bridge_out()["quotes"][0]["source"] == "serpapi"


def test_both_search_backends_fail_once(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_trip()
    write_onward([PAIR])

    def fli_search(origin: str, dest: str, date: str, cabin: str) -> list:
        raise RuntimeError("google 500")

    def serp_search(
        origin: str, dest: str, date: str, cabin: str, api_key: str | None = None
    ) -> list:
        raise RuntimeError("serpapi 500")

    monkeypatch.setattr(bridge, "_search_flights", fli_search)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: "serp-key")
    monkeypatch.setattr(bridge.serp, "search", serp_search)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 0, "failures": 1}
    assert bridge_out() == {
        "quotes": [],
        "failures": [
            {
                "gateway": "NRT",
                "onward_dest": "OKA",
                "date": "2026-09-10",
                "cabin": "economy",
                "reason": "search error: serpapi 500",
                "retryable": True,
            }
        ],
    }


def test_missing_serpapi_key_preserves_fli_failure_detail(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_trip()
    write_onward([PAIR])
    serp_calls: list[str] = []

    def fli_search(origin: str, dest: str, date: str, cabin: str) -> list:
        raise RuntimeError("google 500")

    def serp_search(
        origin: str, dest: str, date: str, cabin: str, api_key: str | None = None
    ) -> list:
        serp_calls.append("search")
        return [fake_result(90.0)]

    monkeypatch.setattr(bridge, "_search_flights", fli_search)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: None)
    monkeypatch.setattr(bridge.serp, "search", serp_search)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 0, "failures": 1}
    assert serp_calls == []
    assert bridge_out() == {
        "quotes": [],
        "failures": [
            {
                "gateway": "NRT",
                "onward_dest": "OKA",
                "date": "2026-09-10",
                "cabin": "economy",
                "reason": "search error: google 500; fallback: no serpapi key",
                "retryable": True,
            }
        ],
    }


def http_error(status: int | None) -> SearchHTTPError:
    return SearchHTTPError("Google Flights returned an error response", status_code=status)


def dated_pairs(count: int) -> list[dict]:
    return [{**PAIR, "date": f"2026-09-{10 + i}"} for i in range(count)]


def failure_row(date: str, reason: str, *, retryable: bool) -> dict:
    return {
        "gateway": "NRT",
        "onward_dest": "OKA",
        "date": date,
        "cabin": "economy",
        "reason": reason,
        "retryable": retryable,
    }


BLOCKED = "blocked: fli HTTP 429 from Google Flights; fallback: no serpapi key"
SKIPPED = "blocked: fli skipped after 3 consecutive blocked responses; fallback: no serpapi key"
SOFT_BLOCKED = (
    "blocked: Google Flights answered with a page that is not flights data; "
    "fallback: no serpapi key"
)
EMPTY_AFTER_BLOCK = (
    "blocked: fli returned no results after a block earlier in this run; fallback: no serpapi key"
)
EMPTY = "no results returned; fallback: no serpapi key"


@pytest.mark.parametrize(
    ("status", "reason", "retryable"),
    [
        (429, BLOCKED, False),
        (
            500,
            "search error: Google Flights returned an error response; fallback: no serpapi key",
            True,
        ),
        (
            None,
            "search error: Google Flights returned an error response; fallback: no serpapi key",
            True,
        ),
    ],
    ids=["429-blocked", "500-retryable", "no-status-retryable"],
)
def test_fli_http_error_classifies_blocked_only_on_429(
    getaway_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: int | None,
    reason: str,
    retryable: bool,
) -> None:
    make_trip()
    write_onward([PAIR])

    def fli_search(origin: str, dest: str, date: str, cabin: str) -> list:
        raise http_error(status)

    monkeypatch.setattr(bridge, "_search_flights", fli_search)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: None)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 0, "failures": 1}
    assert bridge_out() == {
        "quotes": [],
        "failures": [failure_row("2026-09-10", reason, retryable=retryable)],
    }


def test_blocked_streak_stops_fli_and_records_remaining_pairs_blocked(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_trip()
    write_onward(dated_pairs(5))
    fli_calls: list[str] = []

    def fli_search(origin: str, dest: str, date: str, cabin: str) -> list:
        fli_calls.append(date)
        raise http_error(429)

    monkeypatch.setattr(bridge, "_search_flights", fli_search)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: None)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 0, "failures": 5}
    assert fli_calls == ["2026-09-10", "2026-09-11", "2026-09-12"]
    assert bridge_out()["failures"] == [
        failure_row("2026-09-10", BLOCKED, retryable=False),
        failure_row("2026-09-11", BLOCKED, retryable=False),
        failure_row("2026-09-12", BLOCKED, retryable=False),
        failure_row("2026-09-13", SKIPPED, retryable=False),
        failure_row("2026-09-14", SKIPPED, retryable=False),
    ]


@pytest.mark.parametrize(
    ("responses", "fli_dates", "failures"),
    [
        pytest.param(
            [http_error(429), [], http_error(429)],
            ["2026-09-10", "2026-09-11", "2026-09-12"],
            [
                failure_row("2026-09-10", BLOCKED, retryable=False),
                failure_row("2026-09-11", EMPTY_AFTER_BLOCK, retryable=False),
                failure_row("2026-09-12", BLOCKED, retryable=False),
                failure_row("2026-09-13", SKIPPED, retryable=False),
                failure_row("2026-09-14", SKIPPED, retryable=False),
            ],
            id="empty-after-block-is-blocked-and-streaks",
        ),
        pytest.param(
            [[], http_error(429), http_error(429), http_error(429)],
            ["2026-09-10", "2026-09-11", "2026-09-12", "2026-09-13"],
            [
                failure_row("2026-09-10", EMPTY, retryable=True),
                failure_row("2026-09-11", BLOCKED, retryable=False),
                failure_row("2026-09-12", BLOCKED, retryable=False),
                failure_row("2026-09-13", BLOCKED, retryable=False),
                failure_row("2026-09-14", SKIPPED, retryable=False),
            ],
            id="empty-before-any-block-stays-retryable",
        ),
    ],
)
def test_an_empty_reply_after_a_block_is_the_block_again(
    getaway_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    responses: list[list | SearchHTTPError],
    fli_dates: list[str],
    failures: list[dict],
) -> None:
    make_trip()
    write_onward(dated_pairs(5))
    replies = iter(responses)
    fli_calls: list[str] = []

    def fli_search(origin: str, dest: str, date: str, cabin: str) -> list:
        fli_calls.append(date)
        reply = next(replies)
        if isinstance(reply, SearchHTTPError):
            raise reply
        return reply

    monkeypatch.setattr(bridge, "_search_flights", fli_search)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: None)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 0, "failures": 5}
    assert fli_calls == fli_dates
    assert bridge_out()["failures"] == failures


def test_an_empty_reply_after_a_block_still_falls_back_to_serpapi(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_trip()
    write_onward(dated_pairs(2))
    replies = iter([http_error(429), []])
    serp_dates: list[str] = []

    def fli_search(origin: str, dest: str, date: str, cabin: str) -> list:
        reply = next(replies)
        if isinstance(reply, SearchHTTPError):
            raise reply
        return reply

    def serp_search(
        origin: str, dest: str, date: str, cabin: str, api_key: str | None = None
    ) -> list:
        serp_dates.append(date)
        return [fake_result(150.0)]

    monkeypatch.setattr(bridge, "_search_flights", fli_search)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: "serp-key")
    monkeypatch.setattr(bridge.serp, "search", serp_search)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 2, "failures": 0}
    assert serp_dates == ["2026-09-10", "2026-09-11"]
    assert [(q["date"], q["source"]) for q in bridge_out()["quotes"]] == [
        ("2026-09-10", "serpapi"),
        ("2026-09-11", "serpapi"),
    ]


@pytest.mark.parametrize(
    ("reset", "reset_failure"),
    [
        ([fake_result(120.0)], None),
        (
            http_error(503),
            failure_row(
                "2026-09-12",
                "search error: Google Flights returned an error response; fallback: no serpapi key",
                retryable=True,
            ),
        ),
    ],
    ids=["priced", "http-503"],
)
def test_non_blocked_fli_response_resets_the_streak(
    getaway_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    reset: list | SearchHTTPError,
    reset_failure: dict | None,
) -> None:
    make_trip()
    write_onward(dated_pairs(7))
    responses = iter([http_error(429), http_error(429), reset, *[http_error(429)] * 3])
    fli_calls: list[str] = []

    def fli_search(origin: str, dest: str, date: str, cabin: str) -> list:
        fli_calls.append(date)
        response = next(responses)
        if isinstance(response, SearchHTTPError):
            raise response
        return response

    monkeypatch.setattr(bridge, "_search_flights", fli_search)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: None)

    bridge.run(SLUG, "outbound", now=clock())
    assert fli_calls == [f"2026-09-{10 + i}" for i in range(6)]
    assert bridge_out()["failures"] == [
        failure_row("2026-09-10", BLOCKED, retryable=False),
        failure_row("2026-09-11", BLOCKED, retryable=False),
        *([reset_failure] if reset_failure else []),
        failure_row("2026-09-13", BLOCKED, retryable=False),
        failure_row("2026-09-14", BLOCKED, retryable=False),
        failure_row("2026-09-15", BLOCKED, retryable=False),
        failure_row("2026-09-16", SKIPPED, retryable=False),
    ]


def test_serpapi_still_prices_pairs_after_fli_stops(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_trip()
    write_onward(dated_pairs(5))
    fli_calls: list[str] = []
    serp_calls: list[str] = []

    def fli_search(origin: str, dest: str, date: str, cabin: str) -> list:
        fli_calls.append(date)
        raise http_error(429)

    def serp_search(
        origin: str, dest: str, date: str, cabin: str, api_key: str | None = None
    ) -> list:
        serp_calls.append(date)
        return [fake_result(90.0)]

    monkeypatch.setattr(bridge, "_search_flights", fli_search)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: "serp-key")
    monkeypatch.setattr(bridge.serp, "search", serp_search)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 5, "failures": 0}
    assert fli_calls == ["2026-09-10", "2026-09-11", "2026-09-12"]
    assert serp_calls == [f"2026-09-{10 + i}" for i in range(5)]
    assert [quote["source"] for quote in bridge_out()["quotes"]] == ["serpapi"] * 5


def test_past_origin_local_date_is_nonretryable_and_never_queried(getaway_home: Path) -> None:
    make_trip()
    write_onward([{"gateway": "NRT", "onward_dest": "OKA", "date": "2026-08-01"}])  # past in JST
    calls: list[str] = []

    def search(g: str, d: str, date: str, cabin: str) -> list:
        calls.append(date)
        return [fake_result(120.0)]

    assert bridge.run(SLUG, "outbound", now=clock(), search=search) == {"quotes": 0, "failures": 1}
    assert calls == []  # a date already past in the gateway's local day is never sent to Google
    failure = bridge_out()["failures"][0]
    assert failure["retryable"] is False
    assert "past in origin-local time" in failure["reason"]


def test_unknown_gateway_code_crashes(getaway_home: Path) -> None:
    make_trip()
    write_onward([{"gateway": "ZZZ", "onward_dest": "OKA", "date": "2026-08-01"}])
    calls: list[str] = []

    def search(g: str, d: str, date: str, cabin: str) -> list:
        calls.append(date)
        return [fake_result(90.0)]

    with pytest.raises(airports.UnknownAirportError, match="ZZZ"):
        bridge.run(SLUG, "outbound", now=clock(), search=search)
    assert calls == []


def test_non_table_gateway_gets_past_date_guard(getaway_home: Path) -> None:
    make_trip()
    write_onward([{"gateway": "SYD", "onward_dest": "OKA", "date": "2026-08-01"}])
    calls: list[str] = []

    def search(g: str, d: str, date: str, cabin: str) -> list:
        calls.append(date)
        return [fake_result(90.0)]

    assert bridge.run(SLUG, "outbound", now=clock(), search=search) == {
        "quotes": 0,
        "failures": 1,
    }
    assert calls == []
    failure = bridge_out()["failures"][0]
    assert failure["retryable"] is False
    assert failure["reason"] == "departure date past in origin-local time"


def test_oka_alias_fix_patches_encode_and_decode(getaway_home: Path) -> None:
    import urllib.parse

    bridge._patch_fli()
    from fli.models import Airport, FlightSearchFilters, FlightSegment, PassengerInfo, TripType
    from fli.search import _decoders

    assert _decoders._AIRPORT_BY_CODE["OKA"] is Airport["NAH"]  # decode cache learns OKA
    segment = FlightSegment(
        departure_airport=[[Airport["HND"], 0]],
        arrival_airport=[[Airport["OKA"], 0]],
        travel_date=(dt.date.today() + dt.timedelta(days=365)).isoformat(),
    )
    filters = FlightSearchFilters(
        trip_type=TripType.ONE_WAY,
        passenger_info=PassengerInfo(adults=1),
        flight_segments=[segment],
    )
    wire = urllib.parse.unquote(filters.encode())
    assert '\\"OKA\\"' in wire  # the aliased NAH code is rewritten back to OKA on the wire
    assert '\\"NAH\\"' not in wire


def test_bridge_stamps_its_node(getaway_home: Path) -> None:
    make_trip()
    write_onward([PAIR])
    bridge.run(SLUG, "outbound", now=clock(), search=lambda g, d, date, cabin: [fake_result(120.0)])
    assert trips.phase_check(SLUG, "bridge:outbound", now=clock())[1] is not None


def test_positioning_onward_bridges_to_quotes(getaway_home: Path) -> None:
    # End-to-end: a leading cash leg's compiled pairs node feeds real onward pairs into bridge.
    from getaway import shortlist

    prefs.init()
    trips.new(SLUG, now=clock())
    trips.set_patch(
        SLUG,
        {
            "cabin": "business",
            "party": 1,
            "window": {"start": "2026-09-01", "end": "2026-09-02", "trip_length_days": 10},
            "plan": {
                "legs": [
                    {"id": "pos", "mode": "cash", "origins": ["SFO"], "dests": ["LAX"]},
                    {"id": "onward", "dests": ["NRT"]},
                ]
            },
        },
    )
    onward = shortlist.onward_minima(SLUG, "pos", now=clock())
    assert onward["bridge_pairs"]  # positioning prices SFO->LAX over the window (no dead plumbing)
    out = bridge.run(
        SLUG, "pos", now=clock(), search=lambda g, d, date, cabin: [fake_result(120.0)]
    )
    assert out == {"quotes": 2, "failures": 0}
    quotes = json.loads(trips.artifact_read(SLUG, "legs/pos/bridge.json"))["quotes"]
    assert [(q["date"], q["cabin"]) for q in quotes] == [
        ("2026-09-01", "business"),
        ("2026-09-02", "business"),
    ]


def future(days: int) -> str:
    return (dt.date.today() + dt.timedelta(days=days)).isoformat()


def future_pairs(count: int) -> list[dict]:
    return [{**PAIR, "date": future(365 + i)} for i in range(count)]


def google_answers(
    monkeypatch: pytest.MonkeyPatch, answers: list[str | SearchHTTPError]
) -> list[str]:
    replies = iter(answers)
    posts: list[str] = []

    def post(self: Client, url: str, **kwargs: object) -> object:
        posts.append(url)
        reply = next(replies)
        if isinstance(reply, SearchHTTPError):
            raise reply
        body = (FIXTURES / reply).read_text()
        return types.SimpleNamespace(text=body, raise_for_status=lambda: None)

    monkeypatch.setattr(Client, "post", post)
    return posts


@pytest.mark.parametrize(
    "fixture",
    ["google_sorry_page.html", "google_302_moved.html"],
    ids=["sorry-captcha-page", "302-moved-page"],
)
def test_search_flights_raises_soft_block_on_a_non_flights_page(
    monkeypatch: pytest.MonkeyPatch, fixture: str
) -> None:
    posts = google_answers(monkeypatch, [fixture])
    message = "^Google Flights answered with a page that is not flights data$"
    with pytest.raises(bridge._SoftBlockError, match=message):
        bridge._search_flights("SFO", "LAX", future(365), "economy")
    assert len(posts) == 1


def test_search_flights_reads_flights_wire_without_rows_as_no_flights(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posts = google_answers(monkeypatch, ["google_flights_no_rows.txt"])
    assert bridge._search_flights("SFO", "LAX", future(365), "economy") is None
    assert len(posts) == 1


@pytest.mark.parametrize(
    ("fixture", "fli_posts", "failures"),
    [
        pytest.param(
            "google_sorry_page.html",
            3,
            [
                *(failure_row(future(365 + i), SOFT_BLOCKED, retryable=False) for i in range(3)),
                *(failure_row(future(368 + i), SKIPPED, retryable=False) for i in range(2)),
            ],
            id="soft-block-stops-fli-after-three",
        ),
        pytest.param(
            "google_flights_no_rows.txt",
            5,
            [
                failure_row(
                    future(365 + i), "no results returned; fallback: no serpapi key", retryable=True
                )
                for i in range(5)
            ],
            id="real-empty-answer-stays-retryable",
        ),
    ],
)
def test_bridge_tells_a_soft_block_from_no_flights(
    getaway_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    fixture: str,
    fli_posts: int,
    failures: list[dict],
) -> None:
    make_trip()
    write_onward(future_pairs(5))
    posts = google_answers(monkeypatch, [fixture] * 5)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: None)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 0, "failures": 5}
    assert len(posts) == fli_posts
    assert bridge_out() == {"quotes": [], "failures": failures}


def test_soft_block_and_429_share_one_streak(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_trip()
    write_onward(future_pairs(4))
    posts = google_answers(
        monkeypatch, [http_error(429), "google_sorry_page.html", http_error(429)]
    )
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: None)

    assert bridge.run(SLUG, "outbound", now=clock()) == {"quotes": 0, "failures": 4}
    assert len(posts) == 3
    assert bridge_out()["failures"] == [
        failure_row(future(365), BLOCKED, retryable=False),
        failure_row(future(366), SOFT_BLOCKED, retryable=False),
        failure_row(future(367), BLOCKED, retryable=False),
        failure_row(future(368), SKIPPED, retryable=False),
    ]


def cash_fare(price: float, duration: int, fn: str, source: str = "fli") -> dict:
    return {
        "source": source,
        "price": price,
        "currency": "USD",
        "duration_minutes": duration,
        "stops": 0,
        "connections": [],
        "airline": "NH",
        "flight_number": fn,
        "departs_local": "2026-09-10T09:00",
        "arrives_local": "2026-09-10T12:00",
    }


def test_cash_quotes_every_pair_but_an_airport_against_itself() -> None:
    calls: list[tuple[str, str, str, str]] = []

    def search(origin: str, dest: str, date: str, cabin: str) -> list:
        calls.append((origin, dest, date, cabin))
        return [fake_result(150.0, fn=f"{origin}{dest}")]

    doc = bridge.cash(
        ["SFO", "OAK"],
        ["LAX", "SFO"],
        ["2026-09-10", "2026-09-11"],
        ["economy", "business"],
        now=clock(),
        search=search,
    )
    expected = [
        (origin, dest, date, cabin)
        for origin, dest in [("SFO", "LAX"), ("OAK", "LAX"), ("OAK", "SFO")]
        for date in ["2026-09-10", "2026-09-11"]
        for cabin in ["economy", "business"]
    ]
    assert calls == expected
    assert doc == {
        "quotes": [
            {
                "origin": origin,
                "dest": dest,
                "date": date,
                "cabin": cabin,
                "fares": [cash_fare(150.0, 180, f"{origin}{dest}")],
            }
            for origin, dest, date, cabin in expected
        ],
        "failures": [],
    }


@pytest.mark.parametrize(
    ("top", "expected"),
    [
        pytest.param(1, [cash_fare(120.0, 90, "NH3")], id="top-1"),
        pytest.param(
            3,
            [
                cash_fare(120.0, 90, "NH3"),
                cash_fare(120.0, 300, "NH2"),
                cash_fare(150.0, 60, "NH4"),
            ],
            id="price-then-duration",
        ),
    ],
)
def test_cash_keeps_top_fares_by_price_then_duration(top: int, expected: list[dict]) -> None:
    results = [
        fake_result(200.0, duration=100, fn="NH1"),
        fake_result(120.0, duration=300, fn="NH2"),
        fake_result(120.0, duration=90, fn="NH3"),
        fake_result(150.0, duration=60, fn="NH4"),
        fake_result(None, duration=30, fn="NH5"),
    ]
    doc = bridge.cash(
        ["NRT"],
        ["OKA"],
        ["2026-09-10"],
        ["economy"],
        top=top,
        now=clock(),
        search=lambda o, d, date, cabin: results,
    )
    assert [quote["fares"] for quote in doc["quotes"]] == [expected]


def test_cash_failures_carry_typed_reasons_and_share_the_blocked_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fli_calls: list[str] = []

    def fli_search(origin: str, dest: str, date: str, cabin: str) -> list:
        fli_calls.append(date)
        raise http_error(429)

    monkeypatch.setattr(bridge, "_search_flights", fli_search)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: None)

    doc = bridge.cash(
        ["NRT"],
        ["OKA"],
        ["2026-08-31", *(f"2026-09-{10 + i}" for i in range(4))],
        ["economy"],
        now=clock(),
    )
    assert fli_calls == ["2026-09-10", "2026-09-11", "2026-09-12"]
    assert doc == {
        "quotes": [],
        "failures": [
            {
                "origin": "NRT",
                "dest": "OKA",
                "date": date,
                "cabin": "economy",
                "reason": reason,
                "retryable": False,
            }
            for date, reason in [
                ("2026-08-31", "departure date past in origin-local time"),
                ("2026-09-10", BLOCKED),
                ("2026-09-11", BLOCKED),
                ("2026-09-12", BLOCKED),
                ("2026-09-13", SKIPPED),
            ]
        ],
    }


@pytest.mark.parametrize(
    ("origins", "dests", "dates", "cabins", "message"),
    [
        pytest.param(
            ["SFO"],
            ["LAX"],
            [f"2026-09-{i:02d}" for i in range(1, 26)],
            ["economy"],
            "^25 searches .pairs x dates x cabins. is over the cap of 24: narrow --origin, "
            "--dest, the dates, or --cabin$",
            id="over-the-cap",
        ),
        pytest.param(
            ["SFO", "OAK", "SJC"],
            ["LAX", "SFO"],
            ["2026-09-10", "2026-09-11"],
            ["economy", "premium", "business"],
            "^30 searches",
            id="self-pair-excluded-from-count-still-over",
        ),
        pytest.param(
            ["SFO"],
            ["SFO"],
            ["2026-09-10"],
            ["economy"],
            "^--origin and --dest name the same one airport: no pair to quote$",
            id="only-self-pairs",
        ),
    ],
)
def test_cash_refuses_before_any_search(
    origins: list[str], dests: list[str], dates: list[str], cabins: list[str], message: str
) -> None:
    calls: list[str] = []

    def search(origin: str, dest: str, date: str, cabin: str) -> list:
        calls.append(date)
        return [fake_result(120.0)]

    with pytest.raises(UsageError, match=message):
        bridge.cash(origins, dests, dates, cabins, now=clock(), search=search)
    assert calls == []


def test_cash_at_the_cap_runs_every_search() -> None:
    calls: list[str] = []

    def search(origin: str, dest: str, date: str, cabin: str) -> list:
        calls.append(date)
        return [fake_result(120.0)]

    dates = [f"2026-09-{i:02d}" for i in range(7, 31)]
    doc = bridge.cash(["NRT"], ["OKA"], dates, ["economy"], now=clock(), search=search)
    assert calls == dates
    assert len(doc["quotes"]) == bridge.MAX_CASH_SEARCHES


def cash_row(date: str) -> dict:
    return {"origin": "SFO", "dest": "LAX", "date": date, "cabin": "economy"}


@pytest.mark.parametrize(
    ("fli_results", "exit_code", "doc"),
    [
        pytest.param(
            [fake_result(120.0)],
            EXIT_OK,
            {
                "quotes": [
                    {**cash_row(date), "fares": [cash_fare(120.0, 180, "NH1")]}
                    for date in [future(30), future(31)]
                ],
                "failures": [],
            },
            id="priced",
        ),
        pytest.param(
            None,
            EXIT_NO_DATA,
            {
                "quotes": [],
                "failures": [
                    {
                        **cash_row(date),
                        "reason": "no results returned; fallback: no serpapi key",
                        "retryable": True,
                    }
                    for date in [future(30), future(31)]
                ],
            },
            id="nothing-priced",
        ),
    ],
)
def test_cash_cli_prints_the_document_and_exits_per_the_table(
    monkeypatch: pytest.MonkeyPatch, fli_results: list | None, exit_code: int, doc: dict
) -> None:
    monkeypatch.setattr(bridge, "_search_flights", lambda o, d, date, cabin: fli_results)
    monkeypatch.setattr(bridge.serp, "resolve_api_key_if_available", lambda: None)
    args = ["--origin", "SFO", "--dest", "LAX", "--start", future(30), "--end", future(31)]
    result = CliRunner().invoke(bridge.cash_cmd, [*args, "--cabin", "economy"])
    assert result.exit_code == exit_code
    assert json.loads(result.stdout) == doc


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(["--date", future(30), "--start", future(30)], id="date-and-range"),
        pytest.param(["--start", future(30)], id="start-without-end"),
        pytest.param([], id="no-dates"),
        pytest.param(["--start", future(31), "--end", future(30)], id="end-before-start"),
        pytest.param(["--start", future(1), "--end", future(25)], id="over-the-cap"),
        pytest.param(["--date", future(30), "--cabin", "economy,coach"], id="unknown-cabin"),
        pytest.param(["--date", future(30), "--origin", "SFO,ZZZ"], id="unknown-airport"),
    ],
)
def test_cash_cli_rejects_usage_with_exit_64_before_any_search(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(bridge, "_search_flights", lambda o, d, date, cabin: calls.append(date))
    args = ["getaway", "cash", "--origin", "SFO", "--dest", "LAX", "--cabin", "economy", *extra]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert exited.value.code == EXIT_USAGE
    assert calls == []
    assert capsys.readouterr().out == ""
