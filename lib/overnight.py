"""
The night screen, up from 10pm to 6am unless someone is listening: tonight's
moon and stars, and the coming day's forecast. It is only redrawn at midnight,
so it leaves out anything that would go stale, like the time.

Icons/moon/full_moon.png is NASA's "Full Moon" (GSFC_20171208_Archive_e001861),
rendered from Lunar Reconnaissance Orbiter data. Credit: NASA/Goddard Space
Flight Center Scientific Visualization Studio.
"""
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Tuple

from PIL import Image, ImageDraw, ImageOps

from lib.stars import visible_stars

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


def render_moon(diameter: int, phase: float) -> Image.Image:
    """The full moon photo, lit from the sun's direction for this phase."""
    photo = Image.open("Icons/moon/full_moon.png").convert("L").resize((diameter, diameter), Image.Resampling.LANCZOS)
    pixels = photo.load()
    angle = 2 * math.pi * phase
    sun_x, sun_z = math.sin(angle), -math.cos(angle)
    radius = diameter / 2
    for y in range(diameter):
        for x in range(diameter):
            nx, ny = (x + 0.5) / radius - 1, (y + 0.5) / radius - 1
            across = nx * nx + ny * ny
            if across >= 1:
                pixels[x, y] = BLACK
                continue
            light = nx * sun_x + math.sqrt(1 - across) * sun_z
            # The moon is about as bright at its edge as in its middle, so light
            # falls off only near the shadow. The dark side gets a little earthshine.
            brightness = max(0.13, min(1.0, max(light, 0) * 3) ** 0.7)
            pixels[x, y] = min(255, int(((pixels[x, y] / 255) ** 1.35) * 1.45 * brightness * 255))
    return photo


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


def _draw_date_only(draw, now: datetime) -> None:
    """The weekday and date as large as they fit, in the middle of the screen."""
    lines = []
    for text in (now.strftime("%A"), now.strftime("%b %-d")):
        size = 160  # the pixel font is only sharp at multiples of 16
        while True:
            font = draw.DSfnt64.font_variant(size=size)
            box = draw.image_draw.textbbox((0, 0), text, font=font)
            if box[2] - box[0] <= WIDTH - 30:
                break
            size -= 16
        lines.append((text, font, box))
    gap = 28
    y = (HEIGHT - gap - sum(box[3] - box[1] for _, _, box in lines)) // 2
    for (text, font, box), shade in zip(lines, (LIGHT, WHITE)):
        x = (WIDTH - (box[2] - box[0])) // 2
        draw.image_draw.text((x - box[0], y - box[1]), text, font=font, fill=shade)
        y += box[3] - box[1] + gap


def draw_overnight(draw, now: datetime, forecast: Optional[Forecast], location: Tuple[Optional[float], Optional[float]]) -> None:
    """
    Fills draw's image with the moon, the forecast, and the stars really in the
    sky at location, a (latitude, longitude). Without a forecast the sky has the
    screen to itself, and without a location there's only the date, drawn large.

    The moon isn't placed among the stars: it's hundreds of times too big here,
    and may be below the horizon.
    """
    draw.image_draw.rectangle((0, 0, WIDTH, HEIGHT), fill=BLACK)
    if None in location:
        _draw_date_only(draw, now)
        return
    phase = moon_phase(now)
    diameter, left, middle = 196, 8, (BAR_Y if forecast else HEIGHT) // 2

    lines = [
        (middle - 66, now.strftime("%A"), draw.DSfnt32, LIGHT),
        (middle - 40, now.strftime("%b %-d"), draw.DSfnt64, WHITE),
        (middle + 18, moon_name(phase), draw.DSfnt32, WHITE),
    ]
    if forecast:
        lines.append((middle + 50, f"Sunrise {forecast.sunrise}", draw.DSfnt16, LIGHT))
    lines = [((302 - draw.image_draw.textlength(text, font=font) // 2, y), text, font, shade) for y, text, font, shade in lines]
    text_boxes = [draw.image_draw.textbbox(position, text, font=font) for position, text, font, _ in lines]

    reach = STAR_CLEARANCE + 2  # the brightest stars are drawn 2 pixels out from their middle
    for x, y, magnitude in visible_stars(*location, now, WIDTH, middle * 2):
        if not any(l - reach <= x < r + reach and t - reach <= y < b + reach for l, t, r, b in text_boxes):
            _star(draw, x, y, magnitude)

    moon = render_moon(diameter, phase)
    if location[0] < 0:
        moon = moon.rotate(180)  # it looks upside down from the southern hemisphere
    if draw.image_mode == "L":
        moon = moon.convert("RGB").quantize(palette=draw._four_gray_palette, dither=Image.Dither.FLOYDSTEINBERG).convert("L")
    disc = Image.new("L", moon.size, 0)
    ImageDraw.Draw(disc).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    draw.image_obj.paste(moon, (left, middle - diameter // 2), disc)

    for position, text, font, shade in lines:
        draw.image_draw.text(position, text, font=font, fill=shade)
    if forecast:
        draw.image_draw.rectangle((0, BAR_Y, WIDTH, HEIGHT), fill=BLACK)
        _forecast_bar(draw, forecast)
