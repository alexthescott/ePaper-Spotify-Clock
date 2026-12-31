"""What the clock shows while someone sets it up, or opens its settings, from a phone."""
from typing import Optional, Sequence

from PIL import ImageOps

from lib.draw import BAR_Y, BLACK, LEFT_CENTER, RIGHT_CENTER, WHITE, WIDTH, Draw, login_code
from lib.text_layout import text_width
from lib.weather import Temperatures

NO_WEATHER_YET = Temperatures("", "", "")

STEPS = ("Your clock", "Keys", "Spotify login")

RIGHT_X = 214
CODE_Y = 35
PANEL_TEXT_WIDTH = 186


def _in_two(code: str) -> str:
    return f"{code[:3]} {code[3:]}"


def draw_first_start(image: Draw, time_str: str, url: Optional[str], code: str) -> None:
    """A QR code that opens the setup page, and the same thing in words. url is None while off the network."""
    text = image.image_draw.text
    image.draw_date_time_temp(NO_WEATHER_YET, time_str)
    image.draw_border_lines()
    name_width, name_height = image.draw_name("Hello", 8, 0)
    image.draw_user_time_ago("not set up yet", 18 + name_width, name_height // 2)
    image.draw_centered("Set me up", RIGHT_CENTER, 6, image.DSfnt32)
    image.image_draw.line([(202, 47), (WIDTH, 47)], fill=BLACK, width=2)
    if not url:
        image.draw_centered("No Wi-Fi", LEFT_CENTER, 80, image.DSfnt32)
        image.draw_centered("The setup code appears here", LEFT_CENTER, 116, image.DSfnt16)
        text((RIGHT_X, 64), "Connect the Pi to Wi-Fi", font=image.DSfnt16)
        text((RIGHT_X, 80), "to start setting it up", font=image.DSfnt16)
        return

    qr = login_code(f"{url}#{code}")
    image.image_obj.paste(qr.convert(image.image_mode), (LEFT_CENTER - qr.width // 2, CODE_Y + (165 - qr.height) // 2))
    image.draw_centered("Scan on this Wi-Fi", LEFT_CENTER, 205, image.DSfnt16)
    for y, line in ((64, "Scan the code with your"), (80, "phone to finish setting up"), (126, "No camera? Open"),
                    (143, url.removeprefix("http://").rstrip("/")), (164, "and enter")):
        text((RIGHT_X, y), line, font=image.DSfnt16)
    text((RIGHT_X, 178), _in_two(code), font=image.DSfnt32)


def draw_progress(image: Draw, time_str: str, steps_done: int) -> None:
    """A checklist, while the phone does the work."""
    draw = image.image_draw
    image.draw_date_time_temp(NO_WEATHER_YET, time_str)
    draw.rectangle((0, BAR_Y, WIDTH, BAR_Y + 2), fill=BLACK)
    draw.text((16, 8), "Phone connected", font=image.DSfnt32)
    draw.rectangle((0, 48, WIDTH, 49), fill=BLACK)
    for i, step in enumerate(STEPS):
        y = 62 + i * 42
        is_done = i < steps_done
        draw.rectangle((18, y + 8, 36, y + 26), fill=BLACK if is_done else WHITE, outline=BLACK, width=2)
        if is_done:
            draw.line([(22, y + 17), (26, y + 21), (32, y + 13)], fill=WHITE, width=2)
        draw.text((50, y), step, font=image.DSfnt32)
        status = "done" if is_done else "on your phone now" if i == steps_done else "next"
        draw.text((384 - text_width(image.DSfnt16, status), y + 10), status, font=image.DSfnt16)
    image.draw_centered("Keep the page open on your phone until all three are done", WIDTH // 2, 199, image.DSfnt16)


def _clear_half(image: Draw, on_right: bool) -> int:
    """Makes room for the settings page's panel. Returns the x-coordinate of its center."""
    left = 202 if on_right else 0
    image.image_draw.rectangle((left, 0, left + 198, BAR_Y - 1), fill=WHITE)
    image.draw_border_lines()  # covers overlap the middle one
    return RIGHT_CENTER if on_right else LEFT_CENTER


def draw_settings_code(image: Draw, code: str, on_right: bool) -> None:
    """Covers half of the day's screen with the code for the settings page."""
    center = _clear_half(image, on_right)
    left = 202 if on_right else 0
    image.draw_centered("Settings", center, 6, image.DSfnt32)
    image.image_draw.rectangle((left, 46, left + 198, 47), fill=BLACK)
    image.draw_centered("Enter this on your phone", center, 64, image.DSfnt16)
    image.draw_centered(code[:3], center, 80, image.DSfnt64)
    image.draw_centered(code[3:], center, 126, image.DSfnt64)
    image.draw_centered("Goes away in 5 minutes", center, 198, image.DSfnt16)


def draw_settings_address(image: Draw, addresses: Sequence[str], on_right: bool, dark_mode: bool) -> None:
    """
    Covers half of the day's screen with the way to the settings page. The code
    opens the first address, which works on every phone. The last one is easiest to type.
    """
    center = _clear_half(image, on_right)
    qr = login_code(f"http://{addresses[0]}/")
    if dark_mode:
        qr = ImageOps.invert(qr)  # the whole screen is inverted later, and phones need dark on light
    image.draw_centered("Settings", center, 2, image.DSfnt32)
    image.image_obj.paste(qr.convert(image.image_mode), (center - qr.width // 2, 28))
    image.draw_centered("Scan, or open", center, 193, image.DSfnt16)
    easiest = next(address for address in (*addresses[::-1], "") if text_width(image.DSfnt16, address) <= PANEL_TEXT_WIDTH)
    image.draw_centered(easiest, center, 208, image.DSfnt16)
