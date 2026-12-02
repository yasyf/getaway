"""Airport timezone helpers."""

from datetime import date, datetime
from functools import cache
from zoneinfo import ZoneInfo

import airportsdata


@cache
def _db() -> dict:
    return airportsdata.load("IATA")


class UnknownAirportError(Exception):
    """An itinerary code the airport table cannot place, such as a rail&fly station (``AGY``)."""

    def __init__(self, iata: str) -> None:
        super().__init__(
            f"{iata} is not in the airport table, so a connection there cannot be timed"
        )


def zone(iata: str) -> ZoneInfo:
    entry = _db().get(iata)
    if entry is None:
        raise UnknownAirportError(iata)
    return ZoneInfo(entry["tz"])


def local_today(iata: str, now: datetime) -> date:
    return now.astimezone(zone(iata)).date()
