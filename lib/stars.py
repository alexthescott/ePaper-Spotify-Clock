"""
The stars above the clock at a given moment. lib/stars.csv holds every star
visible to the naked eye under a good sky (magnitude 5 and brighter), from the
Yale Bright Star Catalogue, 5th revised edition (Hoffleit and Warren, 1991).
"""
import csv
import math
from datetime import datetime
from pathlib import Path
from typing import List, Tuple

CATALOG = Path(__file__).with_name("stars.csv")


def altitude_azimuth(ra: float, dec: float, latitude: float, longitude: float, when: datetime) -> Tuple[float, float]:
    """Where a star is in the sky: degrees above the horizon, and clockwise from north."""
    days = when.timestamp() / 86400 - 10957.5  # since noon UTC on Jan 1, 2000
    sidereal = 280.46062 + 360.98564737 * days + longitude
    hour_angle, dec, lat = math.radians(sidereal - ra), math.radians(dec), math.radians(latitude)
    altitude = math.asin(math.sin(dec) * math.sin(lat) + math.cos(dec) * math.cos(lat) * math.cos(hour_angle))
    azimuth = math.atan2(-math.cos(dec) * math.sin(hour_angle),
                         math.sin(dec) * math.cos(lat) - math.cos(dec) * math.sin(lat) * math.cos(hour_angle))
    return math.degrees(altitude), math.degrees(azimuth) % 360


def visible_stars(latitude: float, longitude: float, when: datetime, width: int, height: int,
                  view: float = 110) -> List[Tuple[int, int, float]]:
    """
    (x, y, magnitude) for a picture `view` degrees wide with the horizon at the
    bottom, facing the equator: south from the northern half of the world, north
    from the southern half. That's the direction the moon crosses the sky.
    """
    facing = 180 if latitude >= 0 else 0
    scale = width / 2 / (2 * math.tan(math.radians(view / 4)))  # stereographic, which keeps constellations' shapes
    center_altitude = 2 * math.degrees(math.atan(height / 2 / scale / 2))
    sin_c, cos_c = math.sin(math.radians(center_altitude)), math.cos(math.radians(center_altitude))
    stars = []
    with open(CATALOG, encoding="utf-8") as f:
        for star in csv.DictReader(f):
            altitude, azimuth = altitude_azimuth(float(star["ra"]), float(star["dec"]), latitude, longitude, when)
            if altitude <= 0:
                continue
            alt, az = math.radians(altitude), math.radians(azimuth - facing)
            facing_us = 1 + sin_c * math.sin(alt) + cos_c * math.cos(alt) * math.cos(az)
            if facing_us < 0.2:  # behind the viewer
                continue
            x = width / 2 + scale * 2 / facing_us * math.cos(alt) * math.sin(az)
            y = height / 2 - scale * 2 / facing_us * (cos_c * math.sin(alt) - sin_c * math.cos(alt) * math.cos(az))
            if 0 <= x < width and 0 <= y < height:
                stars.append((int(x), int(y), float(star["mag"])))
    return stars
