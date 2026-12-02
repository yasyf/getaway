import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import respx
from _api import api_row
from click.testing import CliRunner

from getaway import options, paths, registry, seats, store
from getaway.constants import EXIT_NEGATIVE, EXIT_OK, EXIT_USAGE

SEARCH_URL = f"{seats.BASE_URL}/search"
TRIPS_URL = f"{seats.BASE_URL}/trips"
D1, D2, D3 = "2026-09-04", "2026-09-05", "2026-09-06"
BOOKING_LINKS = [{"label": "Book", "link": "https://example.test/book", "primary": True}]
ROWS = [
    api_row(
        "ua1",
        "SFO",
        "ZRH",
        D1,
        "united",
        {"J": {"mileage": "60000", "seats": 4, "direct": True, "airlines": "UA"}},
    ),
    api_row(
        "ua2",
        "SFO",
        "ZRH",
        D2,
        "united",
        {"J": {"mileage": "60000", "seats": 4, "direct": True, "airlines": "UA"}},
    ),
    api_row(
        "ac1",
        "SFO",
        "ZRH",
        D1,
        "aeroplan",
        {"J": {"mileage": "70000", "seats": 2, "direct": True, "airlines": "LX"}},
    ),
    api_row(
        "lh1",
        "SFO",
        "GVA",
        D1,
        "lufthansa",
        {"J": {"mileage": "55000", "seats": 0, "airlines": "LH"}},
    ),
]
UA_SEGMENT = ("UA934", "SFO", "ZRH", f"{D1}T15:40:00Z", f"{D2}T11:10:00Z", 690)
LH_SEGMENTS = [
    ("LH455", "SFO", "FRA", f"{D1}T15:30:00Z", f"{D2}T11:15:00Z", 645),
    ("LH1214", "FRA", "GVA", f"{D2}T13:00:00Z", f"{D2}T14:10:00Z", 70),
]
NONSTOP = [UA_SEGMENT]


def trip_payload(
    mileage: int,
    segments: list[tuple[str, str, str, str, str, int]],
    remaining: int = 4,
    cabin: str = "business",
) -> dict:
    return {
        "data": [
            {
                "MileageCost": mileage,
                "TotalTaxes": 5610,
                "TaxesCurrency": "USD",
                "RemainingSeats": remaining,
                "TotalDuration": sum(seg[5] for seg in segments),
                "AvailabilitySegments": [
                    {
                        "FlightNumber": flight,
                        "OriginAirport": origin,
                        "DestinationAirport": dest,
                        "AircraftName": "Boeing 787-9",
                        "AircraftCode": "789",
                        "Cabin": cabin,
                        "DepartsAt": departs,
                        "ArrivesAt": arrives,
                        "Duration": minutes,
                        "Order": order,
                    }
                    for order, (flight, origin, dest, departs, arrives, minutes) in enumerate(
                        segments
                    )
                ],
            }
        ],
        "booking_links": BOOKING_LINKS,
    }


def search_page(rows: list[dict], has_more: bool = False, remaining: str = "900") -> httpx.Response:
    payload: dict = {"data": rows, "hasMore": has_more}
    if has_more:
        payload["cursor"] = "c"
    return httpx.Response(200, json=payload, headers={seats.RATE_LIMIT_HEADER: remaining})


def mock_trip(row_id: str, payload: dict, remaining: str = "800") -> respx.Route:
    return respx.get(f"{TRIPS_URL}/{row_id}").mock(
        return_value=httpx.Response(200, json=payload, headers={seats.RATE_LIMIT_HEADER: remaining})
    )


def write_prefs(doc: dict) -> None:
    path = paths.prefs_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def chase_united() -> dict:
    return next(e for e in registry.transfer_partners()["chase"] if e["program"] == "united")


@pytest.fixture
def api_key(getaway_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(seats.API_KEY_ENV, "pro_test")


@pytest.fixture
def cli_clock(monkeypatch: pytest.MonkeyPatch, frozen_clock: Callable) -> None:
    monkeypatch.setattr(options, "utcnow", frozen_clock)


@pytest.mark.parametrize(
    ("cabins", "expected"),
    [
        pytest.param({"W": {"mileage": "40000", "seats": 4}}, [], id="below-preferred-cabin"),
        pytest.param(
            {"J": {"available": False, "mileage": "60000", "seats": 4}}, [], id="unavailable"
        ),
        pytest.param({"J": {"mileage": "60000", "seats": 1}}, [], id="known-short-for-party"),
        pytest.param({"J": {"mileage": "60000", "seats": 0}}, ["J"], id="unknown-seats-stay"),
        pytest.param(
            {"J": {"mileage": "60000", "seats": 4, "airlines": "XX"}}, [], id="hard-avoided-only"
        ),
        pytest.param(
            {"J": {"mileage": "60000", "seats": 4, "airlines": "XX, LX"}},
            ["J"],
            id="hard-avoided-codeshare-stays",
        ),
        pytest.param(
            {"J": {"mileage": "60000", "seats": 4}, "F": {"mileage": "90000", "seats": 2}},
            ["J", "F"],
            id="first-competes-above-business",
        ),
    ],
)
def test_candidates_filter_cabin_seats_and_hard_avoids(cabins: dict, expected: list[str]) -> None:
    row = api_row("r1", "SFO", "ZRH", D1, "united", cabins)
    picked = options._candidates([row], "J", party=2, hard_avoid={"XX"})
    assert [cand["cabin"] for cand in picked] == expected


def j_row(
    row_id: str, origin: str, dest: str, date: str, program: str, miles: int, direct: bool
) -> dict:
    return api_row(
        row_id,
        origin,
        dest,
        date,
        program,
        {"J": {"mileage": str(miles), "seats": 9, "direct": direct}},
    )


SPREAD_ROWS = [
    j_row("ac-d1", "ZRH", "SFO", D1, "aeroplan", 75000, True),
    j_row("lh-d1", "ZRH", "SFO", D1, "lufthansa", 62500, True),
    j_row("ua-d1", "ZRH", "SFO", D1, "united", 88000, True),
    j_row("ac-d2", "ZRH", "SFO", D2, "aeroplan", 75000, True),
    j_row("lh-d2", "ZRH", "SFO", D2, "lufthansa", 75875, True),
    j_row("lh-d3", "ZRH", "SFO", D3, "lufthansa", 62500, False),
    j_row("ua-d3-hub", "ZRH", "SFO", D3, "united", 88000, False),
    j_row("ua-d3-named", "GVA", "SFO", D3, "united", 88000, False),
]


@pytest.mark.parametrize(
    ("rows", "window", "origins", "dests", "expected"),
    [
        pytest.param(
            ROWS,
            (D1, D2),
            ["SFO"],
            ["ZRH", "GVA"],
            ["ua1", "ua2", "ac1", "lh1"],
            id="each-date-before-a-second-pick",
        ),
        pytest.param(
            ROWS,
            (D2, D2),
            ["SFO"],
            ["ZRH", "GVA"],
            ["ua2", "ua1", "ac1", "lh1"],
            id="window-dates-lead-padding",
        ),
        pytest.param(
            SPREAD_ROWS,
            (D1, D3),
            ["GVA", "ZRH"],
            ["SFO"],
            ["lh-d1", "ac-d2", "lh-d3", "ac-d1", "lh-d2", "ua-d3-named", "ua-d1", "ua-d3-hub"],
            id="dates-then-programs-then-named-origin",
        ),
        pytest.param(
            [
                j_row("a-zrh", "SFO", "ZRH", D1, "united", 60000, True),
                j_row("b-gva", "SFO", "GVA", D1, "united", 60000, True),
            ],
            (D1, D1),
            ["SFO"],
            ["GVA", "ZRH"],
            ["b-gva", "a-zrh"],
            id="named-dest-wins-a-tie",
        ),
        pytest.param(
            [
                j_row("a-bsl", "SFO", "BSL", D1, "united", 60000, True),
                j_row("b-zrh", "SFO", "ZRH", D1, "united", 60000, True),
            ],
            (D1, D1),
            ["SFO"],
            ["GVA", "ZRH"],
            ["b-zrh", "a-bsl"],
            id="unlisted-airport-ranks-after-named",
        ),
        pytest.param(
            [
                j_row("a-zrh", "SFO", "ZRH", D1, "united", 60000, True),
                j_row("b-gva", "SFO", "GVA", D1, "united", 60000, False),
            ],
            (D1, D1),
            ["SFO"],
            ["GVA", "ZRH"],
            ["a-zrh", "b-gva"],
            id="nonstop-beats-named-dest",
        ),
    ],
)
def test_diversified_covers_dates_then_programs_then_named_endpoints(
    rows: list[dict],
    window: tuple[str, str],
    origins: list[str],
    dests: list[str],
    expected: list[str],
) -> None:
    candidates = options._candidates(rows, "J", party=1, hard_avoid=set())
    ordered = options._diversified(candidates, window, origins, dests)
    assert [cand["id"] for cand in ordered] == expected


@respx.mock
def test_options_expand_top_picks_and_rank_nonstop_first(
    api_key: None, frozen_clock: Callable
) -> None:
    respx.get(SEARCH_URL).mock(return_value=search_page(ROWS))
    mock_trip("ua1", trip_payload(60000, NONSTOP))
    mock_trip("ac1", trip_payload(70000, NONSTOP, remaining=2))
    mock_trip("lh1", trip_payload(55000, LH_SEGMENTS, remaining=0))
    untouched = mock_trip("ua2", trip_payload(60000, NONSTOP))
    doc = options.options(
        ["SFO"], ["ZRH", "GVA"], D1, D1, "business", top=3, pad=1, now=frozen_clock
    )
    assert [opt["id"] for opt in doc["options"]] == ["ua1", "ac1", "lh1"]
    assert [opt["rank"] for opt in doc["options"]] == [1, 2, 3]
    assert untouched.called is False
    assert doc["expansion"] == {
        "attempted": 3,
        "no_itinerary": 0,
        "insufficient_seats": 0,
        "quota_stopped": False,
    }
    gate = chase_united()
    assert doc["options"][0] == {
        "id": "ua1",
        "program": "united",
        "cabin": "J",
        "date": D1,
        "in_window": True,
        "origin": "SFO",
        "dest": "ZRH",
        "miles_per_person": 60000,
        "taxes_per_person": {"amount_minor": 5610, "currency": "USD"},
        "connections": 0,
        "departs_local": f"{D1}T15:40:00",
        "arrives_local": f"{D2}T11:10:00",
        "total_duration_minutes": 690,
        "layovers_minutes": [],
        "segments": [
            {
                "origin": "SFO",
                "dest": "ZRH",
                "departs_local": f"{D1}T15:40:00",
                "arrives_local": f"{D2}T11:10:00",
                "flight_number": "UA934",
                "carrier": "UA",
                "aircraft": "Boeing 787-9",
                "aircraft_code": "789",
                "duration_minutes": 690,
                "cabin": "J",
            }
        ],
        "seats": {"state": "sufficient", "count": 4},
        "booking_links": BOOKING_LINKS,
        "fetched_at": frozen_clock().isoformat(),
        "availability_updated_at": "2026-07-12T00:00:00Z",
        "rank": 1,
        "funding": {
            "program": "united",
            "miles_needed": 60000,
            "bank_transferable": True,
            "transfer_paths": [
                {
                    "bank": "chase",
                    "currency": "Ultimate Rewards",
                    "ratio": "1:1",
                    "points_required": 60000,
                    "card_access": {
                        "required": gate["card_gate"]["products"],
                        "held": [],
                        "status": "unknown",
                    },
                    "note": gate["note"],
                }
            ],
            "balances": "unknown",
        },
    }
    lh1 = doc["options"][2]
    assert (lh1["connections"], lh1["layovers_minutes"]) == (1, [105])
    assert lh1["seats"] == {"state": "unknown", "count": 0}


@respx.mock
def test_options_backfill_past_no_itinerary_and_short_seats(
    api_key: None, frozen_clock: Callable
) -> None:
    respx.get(SEARCH_URL).mock(return_value=search_page(ROWS))
    mock_trip("ua1", {"data": None, "booking_links": []})
    mock_trip("ac1", trip_payload(70000, NONSTOP, remaining=1))
    mock_trip("lh1", trip_payload(55000, LH_SEGMENTS, remaining=0))
    mock_trip("ua2", trip_payload(60000, NONSTOP))
    doc = options.options(
        ["SFO"], ["ZRH", "GVA"], D1, D2, "business", party=2, top=2, pad=1, now=frozen_clock
    )
    assert [opt["id"] for opt in doc["options"]] == ["ua2", "lh1"]
    assert doc["expansion"] == {
        "attempted": 4,
        "no_itinerary": 1,
        "insufficient_seats": 1,
        "quota_stopped": False,
    }
    assert doc["options"][0]["funding"]["miles_needed"] == 120000


@respx.mock
def test_options_calendar_covers_padded_window_with_nonstop_alternative(
    api_key: None, frozen_clock: Callable
) -> None:
    rows = [
        api_row(
            "g7", "SFO", "GVA", "2026-09-07", "united", {"J": {"mileage": "50000", "seats": 1}}
        ),
        api_row(
            "z7",
            "SFO",
            "ZRH",
            "2026-09-07",
            "united",
            {"J": {"mileage": "62500", "seats": 3, "direct": True}},
        ),
        api_row(
            "z5",
            "SFO",
            "ZRH",
            D2,
            "aeroplan",
            {
                "Y": {"mileage": "30000", "seats": 9, "direct": True},
                "J": {"mileage": "70000", "seats": 2, "direct": True},
            },
        ),
        api_row(
            "f4",
            "SFO",
            "ZRH",
            D1,
            "united",
            {"F": {"mileage": "120000", "seats": 1, "direct": True}},
        ),
    ]
    search = respx.get(SEARCH_URL).mock(return_value=search_page(rows))
    respx.get(url__regex=rf"{TRIPS_URL}/.*").mock(
        return_value=httpx.Response(200, json=trip_payload(60000, NONSTOP))
    )
    doc = options.options(["SFO"], ["ZRH", "GVA"], D2, D2, "business", pad=2, now=frozen_clock)
    params = search.calls[0].request.url.params
    assert (params["start_date"], params["end_date"]) == ("2026-09-03", "2026-09-07")
    assert params["destination_airport"] == "ZRH,GVA"
    assert doc["calendar"] == [
        {"date": "2026-09-03", "in_window": False, "programs": {}},
        {"date": "2026-09-04", "in_window": False, "programs": {}},
        {
            "date": D2,
            "in_window": True,
            "programs": {
                "aeroplan": {"miles": 70000, "direct": True, "seats": 2, "route": "SFO-ZRH"}
            },
        },
        {"date": D3, "in_window": False, "programs": {}},
        {
            "date": "2026-09-07",
            "in_window": False,
            "programs": {
                "united": {
                    "miles": 50000,
                    "direct": False,
                    "seats": 1,
                    "route": "SFO-GVA",
                    "nonstop": {"miles": 62500, "seats": 3, "route": "SFO-ZRH"},
                }
            },
        },
    ]
    assert [(opt["id"], opt["in_window"]) for opt in doc["options"]][:1] == [("z5", True)]


@respx.mock
def test_options_funding_reads_afford_position_when_balances_on_file(
    api_key: None, frozen_clock: Callable
) -> None:
    write_prefs(
        {
            "balances": {"programs": {"united": 20000}, "transferable": {"chase": 50000}},
            "cards": [{"issuer": "chase", "product": "sapphire-preferred"}],
            "avoid_airlines": [],
        }
    )
    respx.get(SEARCH_URL).mock(return_value=search_page(ROWS[:1]))
    mock_trip("ua1", trip_payload(60000, NONSTOP))
    doc = options.options(["SFO"], ["ZRH"], D1, D1, "business", party=2, now=frozen_clock)
    gate = chase_united()
    assert doc["options"][0]["funding"] == {
        "program": "united",
        "miles_needed": 120000,
        "bank_transferable": True,
        "transfer_paths": [
            {
                "bank": "chase",
                "currency": "Ultimate Rewards",
                "ratio": "1:1",
                "points_required": 100000,
                "card_access": {
                    "required": gate["card_gate"]["products"],
                    "held": ["sapphire-preferred"],
                    "status": "on_file",
                },
                "note": gate["note"],
                "bank_balance": 50000,
                "covers": False,
            }
        ],
        "balances": "on_file",
        "balance": 20000,
        "covered": False,
        "shortfall": 100000,
    }


@respx.mock
def test_options_funds_miles_and_more_through_rove_with_its_note(
    api_key: None, frozen_clock: Callable
) -> None:
    respx.get(SEARCH_URL).mock(return_value=search_page(ROWS[3:]))
    mock_trip("lh1", trip_payload(55000, LH_SEGMENTS, remaining=0))
    doc = options.options(["SFO"], ["GVA"], D1, D1, "business", now=frozen_clock)
    assert doc["options"][0]["funding"] == {
        "program": "lufthansa",
        "miles_needed": 55000,
        "bank_transferable": True,
        "transfer_paths": [
            {
                "bank": "rove",
                "currency": "Rove Miles",
                "ratio": "1:1",
                "points_required": 55000,
                "card_access": None,
                "note": (
                    "Rove transfers a 2,000-mile minimum; the transfer usually posts instantly, "
                    "up to 1 day (as reported 2026-12-01)."
                ),
            }
        ],
        "balances": "unknown",
    }


def test_funding_names_a_program_with_no_transfer_path() -> None:
    assert options._funding("alaska", 55000, {}, balances_known=False) == {
        "program": "alaska",
        "miles_needed": 55000,
        "bank_transferable": False,
        "transfer_paths": [],
        "balances": "unknown",
    }


@pytest.mark.parametrize(
    ("pages", "state", "endpoint_state", "searched", "option_ids"),
    [
        pytest.param(
            [search_page([])] * 3,
            "searched_empty",
            {"state": "searched_empty"},
            [
                {"start": "2026-09-03", "end": "2026-09-05"},
                {"start": "2026-08-27", "end": "2026-09-12"},
                {"start": "2026-08-20", "end": "2026-09-19"},
            ],
            [],
            id="empty-widens-twice",
        ),
        pytest.param(
            [search_page([row], has_more=True) for row in ROWS[:3]],
            "partial",
            {"state": "partial", "reason": "page_budget", "has_more": True},
            [{"start": "2026-09-03", "end": "2026-09-05"}],
            ["ac1", "ua1", "ua2"],
            id="truncated-pages",
        ),
    ],
)
@respx.mock
def test_options_report_honest_search_states(
    pages: list[httpx.Response],
    state: str,
    endpoint_state: dict,
    searched: list[dict],
    option_ids: list[str],
    api_key: None,
    frozen_clock: Callable,
) -> None:
    search = respx.get(SEARCH_URL).mock(side_effect=pages)
    respx.get(url__regex=rf"{TRIPS_URL}/.*").mock(
        return_value=httpx.Response(200, json=trip_payload(60000, NONSTOP))
    )
    doc = options.options(["SFO"], ["ZRH"], D1, D1, "business", pad=1, now=frozen_clock)
    assert search.call_count == 3
    assert (doc["search_state"], doc["search_states"]) == (state, {"ZRH": endpoint_state})
    assert doc["searched"] == searched
    assert [opt["id"] for opt in doc["options"]] == option_ids
    assert doc["quota_stopped"] is False


@respx.mock
def test_options_cli_stops_at_the_floor_before_searching(api_key: None, cli_clock: None) -> None:
    store.connect(paths.cache_db()).record_quota("/search", 100)
    search = respx.get(SEARCH_URL).mock(return_value=search_page(ROWS))
    args = ["--origin", "SFO", "--dest", "ZRH", "--start", D1, "--end", D2, "--cabin", "business"]
    result = CliRunner().invoke(options.options_cmd, [*args, "--quota-floor", "100"])
    assert result.exit_code == EXIT_NEGATIVE
    doc = json.loads(result.stdout)
    assert search.called is False
    assert doc["search_state"] == "not_run"
    assert doc["search_states"] == {"ZRH": {"state": "not_run", "reason": "quota_budget"}}
    assert (doc["options"], doc["calendar"], doc["searched"]) == ([], [], [])
    assert (doc["quota_stopped"], doc["quota_remaining"]) == (True, 100)


@respx.mock
def test_options_cli_keeps_expanded_options_when_the_floor_stops_expansion(
    api_key: None, cli_clock: None
) -> None:
    respx.get(SEARCH_URL).mock(return_value=search_page(ROWS, remaining="101"))
    mock_trip("ua1", trip_payload(60000, NONSTOP), remaining="100")
    refused = mock_trip("ac1", trip_payload(70000, NONSTOP))
    args = ["--origin", "SFO", "--dest", "ZRH,GVA", "--start", D1, "--end", D2]
    result = CliRunner().invoke(
        options.options_cmd, [*args, "--cabin", "business", "--quota-floor", "100"]
    )
    assert result.exit_code == EXIT_NEGATIVE
    doc = json.loads(result.stdout)
    assert [opt["id"] for opt in doc["options"]] == ["ua1"]
    assert refused.called is False
    assert doc["expansion"] == {
        "attempted": 1,
        "no_itinerary": 0,
        "insufficient_seats": 0,
        "quota_stopped": True,
    }
    assert (doc["search_state"], doc["quota_stopped"], doc["quota_remaining"]) == (
        "complete",
        True,
        100,
    )


@respx.mock
def test_options_cli_ingests_rows_under_the_trip_label(api_key: None, cli_clock: None) -> None:
    respx.get(SEARCH_URL).mock(return_value=search_page(ROWS))
    respx.get(url__regex=rf"{TRIPS_URL}/.*").mock(
        return_value=httpx.Response(200, json=trip_payload(60000, NONSTOP))
    )
    args = ["--origin", "SFO", "--dest", "ZRH,GVA", "--start", D1, "--end", D2]
    result = CliRunner().invoke(
        options.options_cmd,
        [*args, "--cabin", "business", "--trip", "geneva", "--label", "outbound"],
    )
    assert result.exit_code == EXIT_OK
    visible = store.connect(paths.cache_db()).query_availability(
        trip_slug="geneva", labels=["outbound"]
    )
    assert {row["id"] for row in visible} == {"ua1", "ua2", "ac1", "lh1"}


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(["--start", D2, "--end", D1], id="start-after-end"),
        pytest.param(["--start", D1, "--end", D2, "--trip", "geneva"], id="trip-without-label"),
        pytest.param(["--start", D1, "--end", D2, "--label", "outbound"], id="label-without-trip"),
        pytest.param(
            ["--start", "2026-07-10", "--end", "2026-07-12"], id="window-ends-before-today"
        ),
    ],
)
@respx.mock
def test_options_cli_rejects_usage_before_any_request(
    extra: list[str], api_key: None, cli_clock: None
) -> None:
    search = respx.get(SEARCH_URL).mock(return_value=search_page(ROWS))
    args = ["--origin", "SFO", "--dest", "ZRH", "--cabin", "business", *extra]
    result = CliRunner().invoke(options.options_cmd, args)
    assert result.exit_code == EXIT_USAGE
    assert search.called is False


WINDOW_ROWS = [
    api_row("lh-in1", "SFO", "ZRH", D1, "lufthansa", {"J": {"mileage": "78967", "seats": 0}}),
    api_row("lh-in2", "SFO", "ZRH", D2, "lufthansa", {"J": {"mileage": "78967", "seats": 1}}),
    api_row(
        "lh-pad",
        "SFO",
        "ZRH",
        D3,
        "lufthansa",
        {"J": {"mileage": "78967", "seats": 6, "direct": True}},
    ),
    api_row(
        "ua-pad",
        "SFO",
        "ZRH",
        D3,
        "united",
        {"J": {"mileage": "88000", "seats": 9, "direct": True}},
    ),
]


@pytest.mark.parametrize(
    ("top", "lh_in1_payload", "expected", "truncation"),
    [
        pytest.param(
            3,
            trip_payload(78967, LH_SEGMENTS, remaining=0),
            [("lh-in1", True), ("lh-in2", True), ("lh-pad", False)],
            None,
            id="window-picks-lead-padding-fills",
        ),
        pytest.param(
            3,
            {"data": None, "booking_links": []},
            [("lh-in2", True), ("lh-pad", False), ("ua-pad", False)],
            {"in_window": {"considered": 2, "kept": 1, "no_itinerary": 1}},
            id="no-itinerary-cut-disclosed",
        ),
        pytest.param(
            1,
            trip_payload(78967, LH_SEGMENTS, remaining=0),
            [("lh-in1", True)],
            {"in_window": {"considered": 2, "kept": 1, "not_expanded": 1}},
            id="full-slots-cut-disclosed",
        ),
    ],
)
@respx.mock
def test_options_pick_window_dates_before_padding(
    top: int,
    lh_in1_payload: dict,
    expected: list[tuple[str, bool]],
    truncation: dict | None,
    api_key: None,
    frozen_clock: Callable,
) -> None:
    respx.get(SEARCH_URL).mock(return_value=search_page(WINDOW_ROWS))
    mock_trip("lh-in1", lh_in1_payload)
    mock_trip("lh-in2", trip_payload(78967, LH_SEGMENTS, remaining=1))
    mock_trip("lh-pad", trip_payload(78967, NONSTOP, remaining=6))
    mock_trip("ua-pad", trip_payload(88000, NONSTOP, remaining=9))
    doc = options.options(["SFO"], ["ZRH"], D1, D2, "business", top=top, pad=2, now=frozen_clock)
    assert [(opt["id"], opt["in_window"]) for opt in doc["options"]] == expected
    assert doc.get("truncation") == truncation


@respx.mock
def test_options_prefer_a_programs_in_window_nonstop_over_padding_and_connections(
    api_key: None, frozen_clock: Callable
) -> None:
    rows = [
        api_row(
            "ua-pad",
            "ZRH",
            "SFO",
            "2026-09-03",
            "united",
            {"J": {"mileage": "88000", "seats": 9, "direct": True}},
        ),
        api_row(
            "ua-in",
            "ZRH",
            "SFO",
            D1,
            "united",
            {"J": {"mileage": "88000", "seats": 2, "direct": True}},
        ),
    ]
    respx.get(SEARCH_URL).mock(return_value=search_page(rows))
    connecting = trip_payload(88000, LH_SEGMENTS)
    nonstop = trip_payload(88000, NONSTOP)
    mock_trip("ua-in", {**nonstop, "data": connecting["data"] + nonstop["data"]})
    padded = mock_trip("ua-pad", nonstop)
    doc = options.options(["ZRH"], ["SFO"], D1, D2, "business", top=1, pad=1, now=frozen_clock)
    assert [
        (opt["id"], opt["in_window"], opt["connections"], opt["segments"][0]["flight_number"])
        for opt in doc["options"]
    ] == [("ua-in", True, 0, "UA934")]
    assert padded.called is False


@pytest.mark.parametrize(
    ("currency", "expected"),
    [
        pytest.param(
            {"TaxesCurrency": "USD"},
            {"taxes_per_person": {"amount_minor": 5610, "currency": "USD"}},
            id="reported-currency",
        ),
        pytest.param(
            {},
            {"taxes_per_person": None, "taxes_note": "american does not report a taxes currency"},
            id="unreported-currency-has-no-amount",
        ),
    ],
)
@respx.mock
def test_options_taxes_carry_a_currency_or_say_it_is_unreported(
    currency: dict, expected: dict, api_key: None, frozen_clock: Callable
) -> None:
    row = api_row("aa1", "SFO", "ZRH", D1, "american", {"J": {"mileage": "57500", "seats": 2}})
    respx.get(SEARCH_URL).mock(return_value=search_page([row]))
    payload = trip_payload(57500, NONSTOP)
    trip = {key: value for key, value in payload["data"][0].items() if key != "TaxesCurrency"}
    mock_trip("aa1", {**payload, "data": [trip | currency]})
    doc = options.options(["SFO"], ["ZRH"], D1, D1, "business", pad=0, now=frozen_clock)
    (opt,) = doc["options"]
    assert {key: opt[key] for key in ("taxes_per_person", "taxes_note") if key in opt} == expected


@pytest.mark.parametrize(
    ("pages", "searched"),
    [
        pytest.param(
            [search_page([api_row("t1", "SFO", "ZRH", "2026-07-14", "united", {})])],
            [{"start": "2026-07-13", "end": "2026-07-17"}],
            id="padding-stops-at-today",
        ),
        pytest.param(
            [search_page([])] * 3,
            [
                {"start": "2026-07-13", "end": "2026-07-17"},
                {"start": "2026-07-13", "end": "2026-07-24"},
                {"start": "2026-07-13", "end": "2026-07-31"},
            ],
            id="widening-stops-at-today",
        ),
    ],
)
@respx.mock
def test_options_never_search_or_list_dates_before_today(
    pages: list[httpx.Response], searched: list[dict], api_key: None, frozen_clock: Callable
) -> None:
    search = respx.get(SEARCH_URL).mock(side_effect=pages)
    doc = options.options(
        ["SFO"], ["ZRH"], "2026-07-14", "2026-07-14", "business", pad=3, now=frozen_clock
    )
    assert [
        (call.request.url.params["start_date"], call.request.url.params["end_date"])
        for call in search.calls
    ] == [(span["start"], span["end"]) for span in searched]
    assert doc["searched"] == searched
    assert doc["calendar"][0]["date"] == "2026-07-13"


def ranked(
    oid: str,
    miles: int,
    taxes: tuple[int, str] | None,
    *,
    connections: int = 0,
    in_window: bool = True,
) -> dict:
    return {
        "id": oid,
        "date": D1,
        "in_window": in_window,
        "connections": connections,
        "miles_per_person": miles,
        "taxes_per_person": (
            {"amount_minor": taxes[0], "currency": taxes[1]} if taxes is not None else None
        ),
    }


@pytest.mark.parametrize(
    ("picked", "expected"),
    [
        pytest.param(
            [ranked("lh", 78967, (155400, "USD")), ranked("ua", 88000, (2780, "USD"))],
            ["ua", "lh"],
            id="band-tie-orders-by-fees",
        ),
        pytest.param(
            [ranked("lh", 70000, (155400, "USD")), ranked("ua", 88000, (2780, "USD"))],
            ["lh", "ua"],
            id="beyond-band-keeps-miles",
        ),
        pytest.param(
            [ranked("lh", 78967, (155400, "USD")), ranked("ac", 80000, (2000, "CAD"))],
            ["lh", "ac"],
            id="mismatched-currency-keeps-miles",
        ),
        pytest.param(
            [
                ranked("lh", 60000, (155400, "USD")),
                ranked("aa", 57500, None),
                ranked("ua", 62000, (2780, "USD")),
            ],
            ["aa", "ua", "lh"],
            id="unreported-currency-keeps-its-slot",
        ),
        pytest.param(
            [
                ranked("ua", 88000, (2780, "USD"), connections=1),
                ranked("lh", 78967, (155400, "USD")),
            ],
            ["lh", "ua"],
            id="connections-tier-outranks-fees",
        ),
        pytest.param(
            [
                ranked("ua", 78967, (2780, "USD"), in_window=False),
                ranked("lh", 88000, (155400, "USD")),
            ],
            ["lh", "ua"],
            id="window-tier-outranks-fees",
        ),
    ],
)
def test_ordered_breaks_band_ties_on_same_currency_fees(
    picked: list[dict], expected: list[str]
) -> None:
    assert [option["id"] for option in options._ordered(picked)] == expected
