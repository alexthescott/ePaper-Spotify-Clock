"""
The night screen, up at night unless someone is listening: tonight's
moon and stars, and the coming day's forecast, plus the time on displays that
can change it without redrawing everything.
"""
import math
from dataclasses import dataclass
from datetime import datetime
from typing import List, NamedTuple, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps

from lib.album_art import to_four_grays
from lib.moon import moon_phase, render_moon
from lib.stars import visible_stars
from lib.text_layout import pixel_font, split_am_pm

BLACK, DARK, LIGHT, WHITE = 0x00, 0x80, 0xC0, 0xFF
WIDTH, HEIGHT = 400, 300
STAR_CLEARANCE = 4  # empty pixels kept between any star and any text
BAR_Y = 224  # the clock's bottom bar starts here in the daytime too
TEXT_CENTER = 302  # of everything written beside the moon
MOON_LEFT, MOON_DIAMETER = 4, 196

Box = Tuple[int, int, int, int]
Location = Tuple[Optional[float], Optional[float]]  # latitude and longitude


@dataclass
class Forecast:
    """The coming day's weather. See Weather.get_forecast."""
    day: str  # "Today" or "Tomorrow"
    high: int
    low: int
    icon: str  # as in Icons/weather, "10"
    description: str
    sunrise: str


def _fit(draw, text: str, font, width: int) -> str:
    if draw.image_draw.textlength(text, font=font) <= width:
        return text
    while text and draw.image_draw.textlength(text + "...", font=font) > width:
        text = text[:-1]
    return text.rstrip() + "..."


def _draw_star(draw, x: int, y: int, magnitude: float) -> None:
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


def _draw_forecast_bar(draw, forecast: Forecast) -> None:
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
    size: int  # of the digits
    am_pm_size: int
    box: Box


def _am_pm_drop(size: int, am_pm_size: int) -> int:
    """How far below the digits' y am and pm go, so that both stand on the same line."""
    return (size - am_pm_size) * 22 // 32


def _time_spot(draw, center: int, y: int, size: int, am_pm_size: int) -> TimeSpot:
    large, small = pixel_font("DS", size), pixel_font("DS", am_pm_size)
    length = draw.image_draw.textlength
    digit = max(length(digit, font=large) for digit in "0123456789")
    am_pm = max(length("am", font=small), length("pm", font=small))
    # Four digits start with a 1 when there's an am or pm
    widest = 3 * digit + length(":", font=large) + max(digit, length("1", font=large) + am_pm)
    top = draw.image_draw.textbbox((0, y), "0123456789:", font=large)[1]
    bottom = draw.image_draw.textbbox((0, y + _am_pm_drop(size, am_pm_size)), "apm", font=small)[3]
    half = math.ceil(widest / 2) + 1
    return TimeSpot(center, y, size, am_pm_size, (center - half, top, center + half, bottom))


def draw_night_time(draw, time_str: str) -> None:
    """Draws or replaces the time, in the pure black and white a partial update needs."""
    spot = draw.night_time_spot
    large, small = pixel_font("DS", spot.size), pixel_font("DS", spot.am_pm_size)
    digits, am_pm = split_am_pm(time_str)
    digits_width = draw.image_draw.textlength(digits, font=large)
    x = spot.center - int(digits_width + draw.image_draw.textlength(am_pm, font=small)) // 2
    draw.image_draw.rectangle(spot.box, fill=BLACK)
    draw.image_draw.text((x, spot.y), digits, font=large, fill=WHITE)
    draw.image_draw.text((x + digits_width, spot.y + _am_pm_drop(spot.size, spot.am_pm_size)), am_pm, font=small, fill=WHITE)


def _largest_font(draw, text: str, size: int) -> ImageFont.FreeTypeFont:
    """The largest font up to size that fits text on the screen. It's only sharp at multiples of 16."""
    while draw.image_draw.textlength(text, font=pixel_font("DS", size)) > WIDTH - 30:
        size -= 16
    return pixel_font("DS", size)


def _draw_date_only(draw, now: datetime, time_str: Optional[str]) -> None:
    """The time, weekday and date as large as they fit, in the middle of the screen."""
    size, gap = (96, 24) if time_str else (160, 28)
    lines = []
    for text, shade in ((now.strftime("%A"), LIGHT), (now.strftime("%b %-d"), WHITE)):
        font = _largest_font(draw, text, size)
        lines.append((text, font, shade, draw.image_draw.textbbox((0, 0), text, font=font)))
    height = gap + sum(bottom - top for *_, (_, top, _, bottom) in lines)
    y = (HEIGHT - height) // 2
    if time_str:
        _, top, _, bottom = _time_spot(draw, WIDTH // 2, 0, size, size // 2).box
        time_height = bottom - top + gap
        y = (HEIGHT - height - time_height) // 2
        draw.night_time_spot = _time_spot(draw, WIDTH // 2, y - top, size, size // 2)
        draw_night_time(draw, time_str)
        y += time_height
    for text, font, shade, (left, top, right, bottom) in lines:
        draw.image_draw.text(((WIDTH - (right - left)) // 2 - left, y - top), text, font=font, fill=shade)
        y += bottom - top + gap


class Line(NamedTuple):
    """Some text beside the moon."""
    text: str
    position: Tuple[float, int]
    font: ImageFont.FreeTypeFont
    shade: int
    box: Box


def _line(draw, y: int, text: str, font: ImageFont.FreeTypeFont, shade: int) -> Line:
    position = (TEXT_CENTER - draw.image_draw.textlength(text, font=font) // 2, y)
    return Line(text, position, font, shade, draw.image_draw.textbbox(position, text, font=font))


def _lines_beside_moon(draw, now: datetime, forecast: Optional[Forecast], middle: int, has_time: bool) -> List[Line]:
    """The date and the sunrise, below the time if it's shown."""
    if has_time:
        lines = [_line(draw, middle + 3, now.strftime("%a, %b %-d"), draw.DSfnt32, WHITE)]
    else:
        lines = [_line(draw, middle - 58, now.strftime("%A"), draw.DSfnt32, LIGHT),
                 _line(draw, middle - 32, now.strftime("%b %-d"), draw.DSfnt64, WHITE)]
    if forecast:
        lines.append(_line(draw, middle + 39, f"Sunrise {forecast.sunrise}", draw.DSfnt32, LIGHT))
    return lines


def _draw_stars(draw, now: datetime, location: Location, sky_height: int, text_boxes: List[Box]) -> None:
    """The stars really in the sky, except those that would crowd the text."""
    reach = STAR_CLEARANCE + 2  # the brightest stars are drawn 2 pixels out from their middle
    for x, y, magnitude in visible_stars(*location, now, WIDTH, sky_height):
        if not any(left - reach <= x < right + reach and top - reach <= y < bottom + reach for left, top, right, bottom in text_boxes):
            _draw_star(draw, x, y, magnitude)


def _draw_moon(draw, now: datetime, latitude: float, middle: int) -> None:
    moon = render_moon(MOON_DIAMETER, moon_phase(now))
    if latitude < 0:
        moon = moon.rotate(180)  # it looks upside down from the southern hemisphere
    if draw.image_mode == "L":
        moon = to_four_grays(moon)
    disc = Image.new("L", moon.size, 0)
    ImageDraw.Draw(disc).ellipse((0, 0, MOON_DIAMETER - 1, MOON_DIAMETER - 1), fill=255)
    draw.image_obj.paste(moon, (MOON_LEFT, middle - MOON_DIAMETER // 2), disc)


def draw_overnight(draw, now: datetime, forecast: Optional[Forecast], location: Location,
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
    middle = (BAR_Y if forecast else HEIGHT) // 2
    text_middle = middle if forecast else middle + 18  # there's no sunrise below the date
    lines = _lines_beside_moon(draw, now, forecast, text_middle, has_time=bool(time_str))
    text_boxes = [line.box for line in lines]
    if time_str:
        draw.night_time_spot = _time_spot(draw, TEXT_CENTER, text_middle - 77, 96, 32)
        text_boxes.append(draw.night_time_spot.box)

    _draw_stars(draw, now, location, middle * 2, text_boxes)
    _draw_moon(draw, now, location[0], middle)
    for line in lines:
        draw.image_draw.text(line.position, line.text, font=line.font, fill=line.shade)
    if time_str:
        draw_night_time(draw, time_str)
    if forecast:
        draw.image_draw.rectangle((0, BAR_Y, WIDTH, HEIGHT), fill=BLACK)
        _draw_forecast_bar(draw, forecast)
