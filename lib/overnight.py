"""
The night screen, up from 10pm to 6am unless someone is listening: tonight's
moon and stars, and the coming day's forecast, plus the time on displays that
can change it without redrawing everything.

Icons/moon/full_moon.png is NASA's "Full Moon" (GSFC_20171208_Archive_e001861),
rendered from Lunar Reconnaissance Orbiter data. Credit: NASA/Goddard Space
Flight Center Scientific Visualization Studio.
"""
import math
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageOps

from lib.album_art import to_four_grays
from lib.stars import visible_stars
from lib.text_layout import pixel_font, split_am_pm

BLACK, DARK, LIGHT, WHITE = 0x00, 0x80, 0xC0, 0xFF
WIDTH, HEIGHT = 400, 300
STAR_CLEARANCE = 4  # empty pixels kept between any star and any text
BAR_Y = 224  # the clock's bottom bar starts here in the daytime too


@dataclass
class Forecast:
    """The coming day's weather. See Weather.get_forecast."""
    day: str  # "Today" or "Tomorrow"
    high: int
    low: int
    icon: str  # as in Icons/weather, "10"
    description: str
    sunrise: str


def moon_phase(when: datetime) -> float:
    """
    How far through its cycle the moon is: 0 new, 0.25 first quarter, 0.5 full,
    0.75 last quarter. The largest terms of Meeus' Astronomical Algorithms, ch. 47.
    """
    days = when.timestamp() / 86400 - 10957.5  # since noon UTC on Jan 1, 2000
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


def _fit(draw, text: str, font, width: int) -> str:
    if draw.image_draw.textlength(text, font=font) <= width:
        return text
    while text and draw.image_draw.textlength(text + "...", font=font) > width:
        text = text[:-1]
    return text.rstrip() + "..."


EARTHSHINE = 0.13  # how bright the moon's dark side is, compared to its lit side
EARTHSHINE_LIGHT = EARTHSHINE ** (1 / 0.7)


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


def _star(draw, x: int, y: int, magnitude: float) -> None:
    """Brighter stars (lower magnitudes) are drawn larger, as on a star chart."""
    ink = draw.image_draw
    if magnitude < 1.6:
        ink.rectangle((x - 1, y - 1, x + 1, y + 1), fill=WHITE)
        ink.point([(x - 2, y), (x + 2, y), (x, y - 2), (x, y + 2)], fill=LIGHT)
    elif magnitude < 2.6:
        ink.rectangle((x, y, x + 1, y + 1), fill=WHITE)
    elif magnitude < 3.6:
        ink.point([(x, y), (x + 1, y)], fill=WHITE)
    else:
        ink.point((x, y), fill=WHITE if magnitude < 4.3 else LIGHT)


def _forecast_bar(draw, forecast: Forecast) -> None:
    ink = draw.image_draw
    ink.rectangle((0, BAR_Y, WIDTH, BAR_Y + 2), fill=WHITE)
    x = 10
    icon = draw.weather_icon_dict.get(forecast.icon)
    if icon:
        small = ImageOps.invert(icon.convert("L")).resize((64, 64), Image.Resampling.NEAREST)
        small = small.point(lambda v: min((BLACK, DARK, LIGHT, WHITE), key=lambda shade: abs(shade - v)))
        draw.image_obj.paste(small, (x, BAR_Y + 8))
        x += 74
    high, low = str(forecast.high), str(forecast.low)
    low_x = WIDTH - 10 - ink.textlength(low, font=draw.DSfnt32)
    high_x = low_x - 8 - ink.textlength(high, font=draw.DSfnt64)
    ink.text((high_x, 234), high, font=draw.DSfnt64, fill=WHITE)
    ink.text((low_x, 256), low, font=draw.DSfnt32, fill=LIGHT)
    ink.text((x, 230), forecast.day, font=draw.DSfnt32, fill=LIGHT)
    ink.text((x, 260), _fit(draw, forecast.description, draw.DSfnt32, high_x - 10 - x), font=draw.DSfnt32, fill=WHITE)


@dataclass
class TimeSpot:
    """Where the time goes. box has room for any time, and nothing else is drawn in it."""
    center: int
    y: int
    size: int  # of the digits; am and pm are half as large
    box: Tuple[int, int, int, int]


def _time_fonts(size: int):
    return pixel_font("DS", size), pixel_font("DS", size // 2)


def _time_spot(draw, center: int, y: int, size: int) -> TimeSpot:
    large, small = _time_fonts(size)
    length = draw.image_draw.textlength
    widest = 4 * max(length(digit, font=large) for digit in "0123456789") + length(":", font=large)
    widest += max(length("am", font=small), length("pm", font=small))
    top = draw.image_draw.textbbox((0, y), "0123456789:", font=large)[1]
    bottom = draw.image_draw.textbbox((0, y + size * 22 // 64), "apm", font=small)[3]
    half = math.ceil(widest / 2) + 1
    return TimeSpot(center, y, size, (center - half, top, center + half, bottom))


def draw_night_time(draw, time_str: str) -> None:
    """Draws or replaces the time, in the pure black and white a partial update needs."""
    spot = draw.night_time_spot
    large, small = _time_fonts(spot.size)
    digits, am_pm = split_am_pm(time_str)
    digits_width = draw.image_draw.textlength(digits, font=large)
    x = spot.center - int(digits_width + draw.image_draw.textlength(am_pm, font=small)) // 2
    draw.image_draw.rectangle(spot.box, fill=BLACK)
    draw.image_draw.text((x, spot.y), digits, font=large, fill=WHITE)
    draw.image_draw.text((x + digits_width, spot.y + spot.size * 22 // 64), am_pm, font=small, fill=WHITE)


def _draw_date_only(draw, now: datetime, time_str: Optional[str]) -> None:
    """The time, weekday and date as large as they fit, in the middle of the screen."""
    lines = []
    for text in (now.strftime("%A"), now.strftime("%b %-d")):
        size = 96 if time_str else 160  # the pixel font is only sharp at multiples of 16
        while True:
            font = pixel_font("DS", size)
            box = draw.image_draw.textbbox((0, 0), text, font=font)
            if box[2] - box[0] <= WIDTH - 30:
                break
            size -= 16
        lines.append((text, font, box))
    gap = 24 if time_str else 28
    height = gap + sum(box[3] - box[1] for _, _, box in lines)
    if time_str:
        top, bottom = _time_spot(draw, WIDTH // 2, 0, 96).box[1::2]
        y = (HEIGHT - height - gap - (bottom - top)) // 2
        draw.night_time_spot = _time_spot(draw, WIDTH // 2, y - top, 96)
        draw_night_time(draw, time_str)
        y += bottom - top + gap
    else:
        y = (HEIGHT - height) // 2
    for (text, font, box), shade in zip(lines, (LIGHT, WHITE)):
        x = (WIDTH - (box[2] - box[0])) // 2
        draw.image_draw.text((x - box[0], y - box[1]), text, font=font, fill=shade)
        y += box[3] - box[1] + gap


def draw_overnight(draw, now: datetime, forecast: Optional[Forecast], location: Tuple[Optional[float], Optional[float]],
                   time_str: Optional[str] = None) -> None:
    """
    Fills draw's image with the moon, the forecast, and the stars really in the
    sky at location, a (latitude, longitude). Without a forecast the sky has the
    screen to itself, and without a location there's only the date, drawn large.
    Leave out time_str if the display can't keep it up to date.

    The moon isn't placed among the stars: it's hundreds of times too big here,
    and may be below the horizon.
    """
    draw.image_draw.rectangle((0, 0, WIDTH, HEIGHT), fill=BLACK)
    if None in location:
        _draw_date_only(draw, now, time_str)
        return
    phase = moon_phase(now)
    diameter, left, middle = 196, 8, (BAR_Y if forecast else HEIGHT) // 2

    lines = [(middle + 18, moon_name(phase), draw.DSfnt32, WHITE)]
    if time_str:
        lines.append((middle - 14, now.strftime("%a, %b %-d"), draw.DSfnt32, LIGHT))
    else:
        lines += [(middle - 66, now.strftime("%A"), draw.DSfnt32, LIGHT), (middle - 40, now.strftime("%b %-d"), draw.DSfnt64, WHITE)]
    if forecast:
        lines.append((middle + 50, f"Sunrise {forecast.sunrise}", draw.DSfnt16, LIGHT))
    lines = [((302 - draw.image_draw.textlength(text, font=font) // 2, y), text, font, shade) for y, text, font, shade in lines]
    text_boxes = [draw.image_draw.textbbox(position, text, font=font) for position, text, font, _ in lines]
    if time_str:
        draw.night_time_spot = _time_spot(draw, 302, middle - 72, 64)
        text_boxes.append(draw.night_time_spot.box)

    reach = STAR_CLEARANCE + 2  # the brightest stars are drawn 2 pixels out from their middle
    for x, y, magnitude in visible_stars(*location, now, WIDTH, middle * 2):
        if not any(l - reach <= x < r + reach and t - reach <= y < b + reach for l, t, r, b in text_boxes):
            _star(draw, x, y, magnitude)

    moon = render_moon(diameter, phase)
    if location[0] < 0:
        moon = moon.rotate(180)  # it looks upside down from the southern hemisphere
    if draw.image_mode == "L":
        moon = to_four_grays(moon)
    disc = Image.new("L", moon.size, 0)
    ImageDraw.Draw(disc).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    draw.image_obj.paste(moon, (left, middle - diameter // 2), disc)

    for position, text, font, shade in lines:
        draw.image_draw.text(position, text, font=font, fill=shade)
    if time_str:
        draw_night_time(draw, time_str)
    if forecast:
        draw.image_draw.rectangle((0, BAR_Y, WIDTH, HEIGHT), fill=BLACK)
        _forecast_bar(draw, forecast)
