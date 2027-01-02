"""
Draws the clock's screen with Pillow, for the Waveshare 4.2inch e-Paper Module:
https://www.waveshare.com/wiki/4.2inch_e-Paper_Module
"""
from datetime import datetime as dt
from functools import lru_cache
from typing import Optional, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps

from lib.clock_logging import logger
from lib.display_settings import display_settings
from lib.song_layout import lay_out_song
from lib.text_layout import drawable, pixel_font, split_am_pm, text_width, truncate

WIDTH, HEIGHT = 400, 300
BLACK, WHITE = 0, 255
DARK_GRAY = 32  # prints as black on the display, and a little softer in saved images

BAR_Y = 224  # where the bottom bar starts
BAR_BASELINE = 289  # the time, the date and the low stand on this line
BAR_ROW = 24  # from one of its small lines of text to the next
BAR_MARGIN = 5  # kept empty at the right edge
BAR_LEFT = 10
LEFT_CENTER, RIGHT_CENTER = 99, 301  # of each half of the screen

ALBUM_NAME_WIDTH = 126
CONTEXT_WIDTH = 168

MUSIC_ICONS = ("playlist", "artist", "album", "dj", "collection", "failure", "show")
WEATHER_ICONS = ("01", "02", "03", "04", "09", "10", "11", "13", "50")

Position = Tuple[float, float]


@lru_cache(maxsize=1)
def login_code(url: str) -> Image.Image:
    import qrcode  # rarely needed, and slow to load on a Pi Zero
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=4)
    code.add_data(url)
    code.make()
    code.box_size = 5 if code.version <= 2 else 4  # so that longer addresses still fit
    return code.make_image().convert("L")


class Draw:
    """One image of the clock's screen, and what can be drawn on it."""
    def __init__(self) -> None:
        self.ds = display_settings
        self.image_mode = "L" if self.ds.four_gray_scale else "1"
        self.time_str: str = ""
        self._load_resources()
        self.clear_image()

    def _load_resources(self) -> None:
        self.DSfnt16, self.DSfnt32, self.DSfnt64 = (pixel_font("DS", size) for size in (16, 32, 64))
        self.time_font = pixel_font("DS", 80)
        self.helveti32 = pixel_font("Habbo", 32)
        self.music_icons = {name: Image.open(f"Icons/music_context/{name}.png") for name in MUSIC_ICONS}
        self.weather_icon_dict = {name: Image.open(f"Icons/weather/{name}.png") for name in WEATHER_ICONS}
        self.small_weather_icons = {name: icon.resize((44, 44)) for name, icon in self.weather_icon_dict.items()}

    def clear_image(self) -> None:
        self.image_obj = Image.new(self.image_mode, (WIDTH, HEIGHT), WHITE)
        self.image_draw = ImageDraw.Draw(self.image_obj)

    def get_image_obj(self) -> Image.Image:
        return self.image_obj

    def dark_mode_flip(self) -> None:
        self.image_obj.paste(ImageOps.invert(self.image_obj), (0, 0))

    # ---- Shared pieces ---------------------------------------------------------------------------
    def draw_border_lines(self) -> None:
        for i in range(3):
            self.image_draw.line([(0, BAR_Y + i), (WIDTH, BAR_Y + i)], fill=BLACK)
            self.image_draw.line([(199 + i, 0), (199 + i, BAR_Y + 1)], fill=BLACK)

    def draw_name(self, name: str, x: int, y: int) -> Tuple[float, float]:
        """Draws an underlined name, and returns its width and height."""
        width, height = self.image_draw.textlength(name, font=self.helveti32), self.helveti32.size / 1.3
        self.image_draw.text((x, y), name, font=self.helveti32)
        self.image_draw.line([(x - 1, y + height + 3), (x + width - 1, y + height + 3)], fill=BLACK)
        return width, height

    def draw_user_time_ago(self, text: str, x: float, y: float) -> None:
        self.image_draw.text((x, y), text, font=self.DSfnt16)

    def draw_centered(self, text: str, center_x: int, y: float, font: ImageFont.FreeTypeFont) -> None:
        width = self.image_draw.textlength(text, font=font)
        self.image_draw.text((center_x - width // 2, y), text, font=font)

    # ---- Music -----------------------------------------------------------------------------------
    def draw_song(self, title: str, artists: str, x: int, top: int, bottom: int) -> None:
        for block in lay_out_song(title, artists, top, bottom):
            for i, line in enumerate(block.lines):
                self.image_draw.text((x, block.line_y(i)), line, font=block.font())

    def draw_spot_context(self, context_type: str, context_text: str, x: int, y: int) -> None:
        """Names the playlist, album, artist or show that's playing, next to its icon."""
        if not context_type or not context_text:
            return
        text, _ = truncate(self.DSfnt16, drawable(context_text), CONTEXT_WIDTH)
        self.image_draw.text((x, y), text, font=self.DSfnt16)
        icon = self.music_icons.get(context_type.lower(), self.music_icons["failure"])
        self.image_obj.paste(icon, (x - 24, y - 4))

    def draw_album_image(self, image: Image.Image, position: Tuple[int, int], dark_mode: bool) -> None:
        """In dark mode the whole screen is inverted later, so art is inverted here to cancel that out."""
        self.image_obj.paste(ImageOps.invert(image) if dark_mode else image, position)

    # ---- Detailed weather ------------------------------------------------------------------------
    def draw_detailed_weather_border(self) -> None:
        x = 200 if self.ds.album_art_right_side else 0
        for y in (46, 47):
            self.image_draw.line([(x, y), (x + 200, y)], fill=self._soft_black())

    def detailed_weather_album_name(self, album_name: str, is_podcast: bool = False) -> None:
        x, y = 253 if self.ds.album_art_right_side else 53, 10
        text, is_cut = truncate(self.DSfnt32, drawable(album_name), ALBUM_NAME_WIDTH)
        if not is_cut:
            self.image_obj.paste(self.music_icons["show" if is_podcast else "album"], (x + ALBUM_NAME_WIDTH - 4, y + 3))
        self.image_draw.text((x, y), text, font=self.DSfnt32)

    def draw_forecast_title(self) -> None:
        """Heads the detailed weather when there's no album to name."""
        self.draw_centered("Forecast", RIGHT_CENTER if self.ds.album_art_right_side else LEFT_CENTER, 10, self.DSfnt32)

    def draw_detailed_weather_information(self, forecast: Optional[dict]) -> None:
        """Lists the coming hours, from {"11PM": {"temp": 61, "desc_icon_id": "03n"}, ...}."""
        if forecast is None:
            logger.error("There's no forecast to draw")
            return
        x = 210 if self.ds.album_art_right_side else 10
        for row, (hour, weather) in enumerate(forecast.items()):
            self._draw_forecast_row(x, 53 + 43 * row, hour.lower(), weather)

    def _draw_forecast_row(self, x: int, y: int, hour: str, weather: dict) -> None:
        digits, am_pm = split_am_pm(hour)
        self.image_draw.text((x + 5, y + 5), digits, font=self.DSfnt32)
        if am_pm:
            digits_width = self.image_draw.textlength(digits, font=self.DSfnt32)
            self.image_draw.text((x + 6 + digits_width, y + 16), am_pm, font=self.DSfnt16)

        icon = self.small_weather_icons.get(weather["desc_icon_id"][:2])
        if icon:
            self.image_obj.paste(icon, (x + 98, y - 4))

        temperature = str(weather["temp"])
        self.image_draw.text((x + 168 - text_width(self.DSfnt32, temperature), y + 5), temperature, font=self.DSfnt32, fill=self._soft_black())
        self.image_draw.text((x + 170, y + 7), self._unit(), font=self.DSfnt16, fill=self._soft_black())

    def _soft_black(self) -> int:
        return DARK_GRAY if self.ds.four_gray_scale else BLACK

    def _unit(self) -> str:
        return "C" if self.ds.metric_units else "F"

    # ---- The bottom bar --------------------------------------------------------------------------
    def draw_date_time_temp(self, temperatures: Optional[tuple], time_str: str, reauth_days_left: Optional[int] = None) -> None:
        """
        Draws the time and the temperature at either end of the bottom bar, and
        the weekday above the date between them. When reauth_days_left is given, a
        warning that the Spotify login is about to expire goes above those.
        """
        self.time_str = time_str
        temperatures_width = self._temperatures_width(temperatures)
        self._draw_time(time_str, BLACK)
        self._draw_temperatures(BAR_LEFT if self.ds.time_on_right else WIDTH - BAR_MARGIN - temperatures_width, temperatures)

        center_x = int(sum(self._bar_middle(temperatures_width, self._time_width(time_str))) // 2)
        today = dt.now()
        self._draw_centered_on_line(today.strftime("%a"), center_x, BAR_BASELINE - BAR_ROW, self.DSfnt32, BLACK)
        self._draw_centered_on_line(today.strftime("%b %-d"), center_x, BAR_BASELINE, self.DSfnt32, BLACK)
        if reauth_days_left is not None:
            self._draw_reauth_banner(reauth_days_left, center_x)

    def _bar_middle(self, temperatures_width: float, time_width: float) -> Tuple[float, float]:
        """Where the space between the temperatures and a time this wide starts and ends."""
        if self.ds.time_on_right:
            return BAR_LEFT + temperatures_width, WIDTH - BAR_MARGIN - time_width
        return BAR_LEFT + time_width, WIDTH - BAR_MARGIN - temperatures_width

    def _draw_reauth_banner(self, days_left: int, center_x: int) -> None:
        """White on black, hanging from the line at the top of the bar. 0 days means it has expired."""
        label = f"! REAUTH {days_left}D" if days_left > 0 else "! REAUTH NOW"
        width = int(self.image_draw.textlength(label, font=self.DSfnt16))
        left = center_x - width // 2
        self.image_draw.rectangle((left - 4, BAR_Y, left + width + 2, BAR_Y + 18), fill=BLACK)
        self._draw_centered_on_line(label, center_x, BAR_Y + 16, self.DSfnt16, WHITE)

    def _draw_centered_on_line(self, text: str, center_x: int, baseline: int, font: ImageFont.FreeTypeFont, fill: int) -> None:
        width = int(self.image_draw.textlength(text, font=font))
        self._draw_on_line((center_x - width // 2, baseline), text, font, fill)

    def _draw_on_line(self, position: Position, text: str, font: ImageFont.FreeTypeFont, fill: int) -> None:
        """Draws text whose digits and capitals stand on the line at position."""
        x, baseline = position
        self.image_draw.text((x, baseline - font.getbbox("0")[3]), text, font=font, fill=fill)

    def _temperatures_width(self, temperatures: Optional[tuple]) -> float:
        now, high, low = map(str, temperatures or ("NA", "NA", "NA"))
        unit = self._unit() if temperatures else ""
        return (self.image_draw.textlength(now, font=self.DSfnt64) + self.image_draw.textlength(unit, font=self.DSfnt32) + 5
                + max(text_width(self.DSfnt32, high), text_width(self.DSfnt32, low)))

    def _draw_temperatures(self, x: float, temperatures: Optional[tuple]) -> None:
        """The temperature now, with the coming days' high above their low beside it."""
        now, high, low = map(str, temperatures or ("NA", "NA", "NA"))
        baseline = BAR_BASELINE - 3  # halfway between the top of the high and the bottom of the low
        self._draw_on_line((x, baseline), now, self.DSfnt64, BLACK)
        if temperatures:
            unit_x = x + self.image_draw.textlength(now, font=self.DSfnt64)
            self._draw_on_line((unit_x, baseline - 18), self._unit(), self.DSfnt32, BLACK)
        right = x + self._temperatures_width(temperatures)
        for text, baseline in ((high, BAR_BASELINE - BAR_ROW), (low, BAR_BASELINE)):
            self._draw_on_line((right - text_width(self.DSfnt32, text), baseline), text, self.DSfnt32, self._soft_black())

    def _time_width(self, time_str: str) -> float:
        digits, am_pm = split_am_pm(time_str)
        return self.image_draw.textlength(digits, font=self.time_font) + self.image_draw.textlength(am_pm, font=self.DSfnt32)

    def _time_x(self, width: float) -> float:
        return WIDTH - width - BAR_MARGIN if self.ds.time_on_right else BAR_LEFT

    def _draw_time(self, time_str: str, ink: int) -> None:
        digits, am_pm = split_am_pm(time_str)
        x = self._time_x(self._time_width(time_str))
        self._draw_on_line((x, BAR_BASELINE), digits, self.time_font, ink)
        am_pm_x = x + self.image_draw.textlength(digits, font=self.time_font)
        self._draw_on_line((am_pm_x, BAR_BASELINE), am_pm, self.DSfnt32, ink)

    def replace_time(self, time_str: str, dark_mode: bool) -> None:
        """
        Swaps the time on an already finished image, touching nothing else.
        Only pure black and white, which is all a partial update can show.
        """
        ink, paper = (WHITE, BLACK) if dark_mode else (BLACK, WHITE)
        widest = max(self._time_width(self.time_str), self._time_width(time_str))  # as when 12:59 becomes 1:00
        self.time_str = time_str

        left, (_, top, _, bottom) = self._time_x(widest), self.time_font.getbbox("0")
        self.image_draw.rectangle((left, BAR_BASELINE - (bottom - top), left + widest - 1, BAR_BASELINE + 2), fill=paper)
        self._draw_time(time_str, ink)

    # ---- Logging back in -------------------------------------------------------------------------
    def _draw_login_heading(self, name: str, on_right: bool, status: str) -> int:
        """
        Draws the top line of a logged-out user's half of the screen, and
        returns the x-coordinate of that half's center.
        """
        x = 207 if on_right else 5
        name_width, name_height = self.draw_name(name, x + 3, 0)
        self.draw_user_time_ago(status, x + 13 + name_width, name_height // 2)
        return RIGHT_CENTER if on_right else LEFT_CENTER

    def draw_login_code(self, name: str, url: Optional[str], on_right: bool, dark_mode: bool, status: str = "login expired") -> None:
        """
        Fills a user's half of the screen with a QR code for logging back in.

        Parameters:
        url: What the code opens, or None if the clock can't be reached.
        dark_mode: Whether the image will be inverted later. Many phones can't
            read a light-on-dark code, so it's inverted here to cancel that out.
        """
        center_x = self._draw_login_heading(name, on_right, status)
        if url is None:
            self.draw_centered("No login code", center_x, 80, self.DSfnt32)
            self.draw_centered("Check the clock's Wi-Fi", center_x, 116, self.DSfnt16)
            return

        code = login_code(url)
        if dark_mode:
            code = ImageOps.invert(code)
        self.image_obj.paste(code.convert(self.image_mode), (center_x - code.width // 2, 35))
        self.draw_centered("Scan on this Wi-Fi to log in", center_x, 205, self.DSfnt16)

    def draw_login_queued(self, name: str, first_name: str, on_right: bool, status: str = "login expired") -> None:
        """
        Fills a user's half of the screen while another user logs in first.
        Two codes side by side would make it easy to scan the wrong one.
        """
        center_x = self._draw_login_heading(name, on_right, status)
        self.draw_centered("Up next", center_x, 80, self.DSfnt32)
        self.draw_centered("Code appears here after", center_x, 116, self.DSfnt16)
        self.draw_centered(f"{first_name} logs in", center_x, 134, self.DSfnt16)
