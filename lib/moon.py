"""
The moon's phase, and a picture of it.

Icons/moon/full_moon.png is NASA's "Full Moon" (GSFC_20171208_Archive_e001861),
rendered from Lunar Reconnaissance Orbiter data. Credit: NASA/Goddard Space
Flight Center Scientific Visualization Studio.
"""
import math
from datetime import datetime
from functools import lru_cache
from typing import List, Tuple

from PIL import Image

from lib.stars import days_since_2000

EARTHSHINE = 0.13  # how bright the moon's dark side is, compared to its lit side
EARTHSHINE_LIGHT = EARTHSHINE ** (1 / 0.7)


def moon_phase(when: datetime) -> float:
    """
    How far through its cycle the moon is: 0 new, 0.25 first quarter, 0.5 full,
    0.75 last quarter. The largest terms of Meeus' Astronomical Algorithms, ch. 47.
    """
    days = days_since_2000(when)
    elongation = 297.850 + 12.19074912 * days
    moon = math.radians(134.963 + 13.06499295 * days)
    sun = math.radians(357.529 + 0.98560028 * days)
    d = math.radians(elongation)
    elongation += (6.289 * math.sin(moon) - 2.100 * math.sin(sun) + 1.274 * math.sin(2 * d - moon)
                   + 0.658 * math.sin(2 * d) + 0.214 * math.sin(2 * moon))
    return elongation % 360 / 360


def moon_name(phase: float) -> str:
    names = ("New moon", "Waxing crescent", "First quarter", "Waxing gibbous",
             "Full moon", "Waning gibbous", "Last quarter", "Waning crescent")
    return names[int(phase * 8 + 0.5) % 8]


@lru_cache(maxsize=1)
def _moon_surface(diameter: int) -> List[Tuple[int, float, float, float, int, int]]:
    """
    Everything about the moon that doesn't depend on its phase. For each pixel:
    its index, the directions right and toward us its surface faces, how bright
    the surface is, and its shades in full darkness and full sunlight.
    """
    photo = Image.open("Icons/moon/full_moon.png").convert("L").resize((diameter, diameter), Image.Resampling.LANCZOS).tobytes()
    radius = diameter / 2
    surface = []
    for i, shade in enumerate(photo):
        right, down = (i % diameter + 0.5) / radius - 1, (i // diameter + 0.5) / radius - 1
        across = right * right + down * down
        if across < 1:
            brightness = (shade / 255) ** 1.35 * 1.45
            surface.append((i, right, math.sqrt(1 - across), brightness, int(brightness * EARTHSHINE * 255), min(255, int(brightness * 255))))
    return surface


@lru_cache(maxsize=1)
def render_moon(diameter: int, phase: float) -> Image.Image:
    """The full moon photo, lit from the sun's direction for this phase."""
    angle = 2 * math.pi * phase
    sun_right, sun_toward_us = math.sin(angle), -math.cos(angle)
    pixels = bytearray(diameter * diameter)
    for i, right, toward_us, brightness, dark, lit in _moon_surface(diameter):
        # The moon is about as bright at its edge as in its middle, so light
        # falls off only near the shadow.
        light = (right * sun_right + toward_us * sun_toward_us) * 3
        if light >= 1:
            pixels[i] = lit
        elif light <= EARTHSHINE_LIGHT:
            pixels[i] = dark
        else:
            pixels[i] = min(255, int(brightness * light ** 0.7 * 255))
    return Image.frombytes("L", (diameter, diameter), bytes(pixels))
