"""
The stars above the clock at a given moment. lib/stars.csv holds every star
visible to the naked eye under a good sky (magnitude 5 and brighter), from the
Yale Bright Star Catalogue, 5th revised edition (Hoffleit and Warren, 1991).
"""
import csv
import math
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import List, NamedTuple, Tuple

CATALOG = Path(__file__).with_name("stars.csv")
NEARLY_BEHIND_US = 0.2


class Star(NamedTuple):
    right_ascension: float  # radians
    sin_dec: float
    cos_dec: float
    magnitude: float


@lru_cache(maxsize=1)
def catalog() -> List[Star]:
    with open(CATALOG, encoding="utf-8") as f:
        return [make_star(float(row["ra"]), float(row["dec"]), float(row["mag"])) for row in csv.DictReader(f)]


def make_star(right_ascension: float, declination: float, magnitude: float) -> Star:
    declination = math.radians(declination)
    return Star(math.radians(right_ascension), math.sin(declination), math.cos(declination), magnitude)


def days_since_2000(when: datetime) -> float:
    """Days since noon UTC on Jan 1, 2000, where astronomers' formulas start counting."""
    return when.timestamp() / 86400 - 10957.5


def sidereal_time(longitude: float, when: datetime) -> float:
    """The right ascension that's due south right now, in radians."""
    return math.radians((280.46062 + 360.98564737 * days_since_2000(when) + longitude) % 360)


def direction(star: Star, sidereal: float, sin_lat: float, cos_lat: float) -> Tuple[float, float, float]:
    """Which way a star is, as how far east, north and up. Below the horizon, up is negative."""
    hour_angle = sidereal - star.right_ascension
    toward_equator = star.cos_dec * math.cos(hour_angle)
    return (-star.cos_dec * math.sin(hour_angle),
            star.sin_dec * cos_lat - toward_equator * sin_lat,
            star.sin_dec * sin_lat + toward_equator * cos_lat)


def visible_stars(latitude: float, longitude: float, when: datetime, width: int, height: int,
                  view: float = 110) -> List[Tuple[int, int, float]]:
    """
    (x, y, magnitude) for a picture `view` degrees wide with the horizon at the
    bottom, facing the equator: south from the northern half of the world, north
    from the southern half. That's the direction the moon crosses the sky.
    """
    ahead_is_north = -1 if latitude >= 0 else 1
    scale = width / (2 * math.tan(math.radians(view / 4)))  # stereographic, which keeps constellations' shapes
    center_altitude = 2 * math.atan(height / 2 / scale)
    sin_center, cos_center = math.sin(center_altitude), math.cos(center_altitude)
    sin_lat, cos_lat = math.sin(math.radians(latitude)), math.cos(math.radians(latitude))
    sidereal = sidereal_time(longitude, when)
    stars = []
    for star in catalog():
        east, north, up = direction(star, sidereal, sin_lat, cos_lat)
        if up <= 0:
            continue
        ahead, right = north * ahead_is_north, east * ahead_is_north
        facing_us = 1 + sin_center * up + cos_center * ahead
        if facing_us < NEARLY_BEHIND_US:
            continue
        x = width / 2 + scale / facing_us * right
        y = height / 2 - scale / facing_us * (cos_center * up - sin_center * ahead)
        if 0 <= x < width and 0 <= y < height:
            stars.append((int(x), int(y), star.magnitude))
    return stars
