import datetime as dt
import json
import traceback
import types
from pathlib import Path

import httpx
import pytest
import respx
from _keychain import FakeKeychain

from getaway import keys, prefs, serp

FIXTURES = Path(__file__).parent / "fixtures"
API_KEY = "serp-secret-test-key"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


@pytest.mark.parametrize(
    ("cabin", "travel_class"),
    [("economy", 1), ("premium", 2), ("business", 3), ("first", 4)],
)
@respx.mock
def test_search_sends_exact_google_flights_params(cabin: str, travel_class: int) -> None:
    route = respx.get(serp.BASE_URL).mock(
        return_value=httpx.Response(200, json={"best_flights": [], "other_flights": []})
    )

    assert serp.search("NRT", "OKA", "2026-09-10", cabin, api_key=API_KEY) == []
    assert route.call_count == 1
    request = route.calls[0].request
    assert request.method == "GET"
    assert dict(request.url.params) == {
        "engine": "google_flights",
        "departure_id": "NRT",
        "arrival_id": "OKA",
        "outbound_date": "2026-09-10",
        "type": "2",
        "currency": "USD",
        "travel_class": str(travel_class),
        "api_key": API_KEY,
    }


@respx.mock
def test_search_merges_sorts_and_normalizes_priced_options() -> None:
    respx.get(serp.BASE_URL).mock(
        return_value=httpx.Response(200, json=load("serpapi_flights.json"))
    )

    results = serp.search("NRT", "OKA", "2026-09-10", "economy", api_key=API_KEY)

    assert results == [
        types.SimpleNamespace(
            price=280,
            currency="USD",
            duration=300,
            stops=1,
            legs=[
                types.SimpleNamespace(
                    airline=types.SimpleNamespace(name="United Airlines"),
                    flight_number="UA 7951",
                    departure_airport="NRT",
                    arrival_airport="FUK",
                    departure_datetime=dt.datetime(2026, 9, 10, 7, 15),
                    arrival_datetime=dt.datetime(2026, 9, 10, 9, 25),
                ),
                types.SimpleNamespace(
                    airline=types.SimpleNamespace(name="All Nippon Airways"),
                    flight_number="NH 1207",
                    departure_airport="FUK",
                    arrival_airport="OKA",
                    departure_datetime=dt.datetime(2026, 9, 10, 10, 30),
                    arrival_datetime=dt.datetime(2026, 9, 10, 12, 15),
                ),
            ],
        ),
        types.SimpleNamespace(
            price=410,
            currency="USD",
            duration=175,
            stops=0,
            legs=[
                types.SimpleNamespace(
                    airline=types.SimpleNamespace(name="All Nippon Airways"),
                    flight_number="NH 463",
                    departure_airport="NRT",
                    arrival_airport="OKA",
                    departure_datetime=dt.datetime(2026, 9, 10, 8, 0),
                    arrival_datetime=dt.datetime(2026, 9, 10, 10, 55),
                )
            ],
        ),
    ]


@respx.mock
def test_search_zero_results_returns_empty_without_leaking_key() -> None:
    respx.get(serp.BASE_URL).mock(
        return_value=httpx.Response(200, json={"best_flights": [], "other_flights": []})
    )

    result = serp.search("NRT", "OKA", "2026-09-10", "economy", api_key=API_KEY)

    assert result == []
    assert API_KEY not in str(result)
    assert API_KEY not in repr(result)


@respx.mock
def test_search_neither_array_present_returns_empty() -> None:
    # SerpApi documents both best_flights and other_flights as absent, not just empty, on
    # a route with zero results — payload.get(..., []) must not KeyError here.
    respx.get(serp.BASE_URL).mock(return_value=httpx.Response(200, json={}))

    result = serp.search("NRT", "OKA", "2026-09-10", "economy", api_key=API_KEY)

    assert result == []


@respx.mock
def test_search_normalizes_other_flights_only_response() -> None:
    # SerpApi can return priced options only in other_flights, with best_flights absent entirely.
    respx.get(serp.BASE_URL).mock(
        return_value=httpx.Response(200, json=load("serpapi_flights_other_only.json"))
    )

    results = serp.search("NRT", "OKA", "2026-09-10", "economy", api_key=API_KEY)

    assert results == [
        types.SimpleNamespace(
            price=320,
            currency="USD",
            duration=165,
            stops=0,
            legs=[
                types.SimpleNamespace(
                    airline=types.SimpleNamespace(name="Japan Airlines"),
                    flight_number="JL 915",
                    departure_airport="NRT",
                    arrival_airport="OKA",
                    departure_datetime=dt.datetime(2026, 9, 10, 9, 0),
                    arrival_datetime=dt.datetime(2026, 9, 10, 11, 45),
                )
            ],
        )
    ]


@respx.mock
def test_search_401_evicts_the_cached_key_without_leaking_it(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain
) -> None:
    monkeypatch.delenv(serp.API_KEY_ENV, raising=False)
    prefs.init()
    prefs.set_patch({serp.PREFS_KEY: "op://Vault/serpapi/credential"})
    keychain.items[(f"getaway {serp.API_KEY_ENV}", "op://Vault/serpapi/credential")] = API_KEY
    respx.get(serp.BASE_URL).mock(
        return_value=httpx.Response(401, json={"error": "Invalid API key"})
    )

    with pytest.raises(keys.AuthError) as caught:
        serp.search("NRT", "OKA", "2026-09-10", "economy", api_key=API_KEY)

    assert str(caught.value) == "SerpApi rejected the API credential"
    assert API_KEY not in repr(caught.value)
    rendered = "".join(traceback.format_exception(caught.value))
    assert API_KEY not in rendered
    assert keychain.items == {}


@respx.mock
def test_search_500_failure_does_not_leak_key() -> None:
    respx.get(serp.BASE_URL).mock(
        return_value=httpx.Response(500, json={"error": "upstream failure"})
    )

    with pytest.raises(
        serp.SerpApiError,
        match=r"^SerpApi request failed: HTTP 500 at https://serpapi\.com/search$",
    ) as caught:
        serp.search("NRT", "OKA", "2026-09-10", "economy", api_key=API_KEY)

    assert API_KEY not in str(caught.value)
    assert API_KEY not in repr(caught.value)
    rendered = "".join(traceback.format_exception(caught.value))
    assert API_KEY not in rendered


@respx.mock
def test_search_malformed_time_raises_sanitized_error_without_leaking_key() -> None:
    # A 200 response with a structurally malformed flight (unparseable time) must not let a raw
    # ValueError/KeyError escape the sanitized wrapper and carry the api_key-bearing request.
    malformed = {
        "best_flights": [
            {
                "flights": [
                    {
                        "departure_airport": {"time": "not-a-time"},
                        "arrival_airport": {"time": "2026-09-10 09:25"},
                        "airline": "United Airlines",
                        "flight_number": "UA 7951",
                    }
                ],
                "total_duration": 300,
                "price": 280,
            }
        ],
        "other_flights": [],
    }
    respx.get(serp.BASE_URL).mock(return_value=httpx.Response(200, json=malformed))

    with pytest.raises(serp.SerpApiError, match="SerpApi response malformed") as caught:
        serp.search("NRT", "OKA", "2026-09-10", "economy", api_key=API_KEY)

    assert API_KEY not in str(caught.value)
    assert API_KEY not in repr(caught.value)
    rendered = "".join(traceback.format_exception(caught.value))
    assert API_KEY not in rendered


@respx.mock
def test_search_timeout_does_not_leak_key() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"request timed out at {request.url}", request=request)

    respx.get(serp.BASE_URL).mock(side_effect=timeout)

    with pytest.raises(
        serp.SerpApiError,
        match=r"^SerpApi request failed: ReadTimeout at https://serpapi\.com/search$",
    ) as caught:
        serp.search("NRT", "OKA", "2026-09-10", "economy", api_key=API_KEY)

    assert API_KEY not in str(caught.value)
    assert API_KEY not in repr(caught.value)
    rendered = "".join(traceback.format_exception(caught.value))
    assert API_KEY not in rendered

    assert API_KEY not in str(caught.value)
    assert API_KEY not in repr(caught.value)
