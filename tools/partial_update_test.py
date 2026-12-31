"""
Can the time tick over with a partial update on top of a four-gray image,
without disturbing the grays around it? Needs the 4.2" V2 panel, and the clock
stopped (it holds the display's pins). Run from the repo's root:

    python tools/partial_update_test.py [--updates 30] [--dark] [--sleep] [--preview card.png]

It draws a card with one four-gray refresh, then changes only the time, over
and over. Swatches B share the time's rows, swatches C share its columns, and
swatches A share neither, so A shows what B and C should still look like.

A partial update only drives pixels that differ between the controller's "old"
memory (0x26) and "new" memory (0x24). Both get the same data outside the time
box, so nothing there should be driven.
"""
import argparse
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from lib.partial_update import leave_gray_mode, partial_update, wake_update_sleep

FONT = str(REPO / "ePaperFonts/Nintendo-DS-BIOS.ttf")
SIZE = (400, 300)
BOX = (264, 232, 400, 300)  # what a partial update may change
GRAYS = (0xFF, 0xC0, 0x80, 0x00)


def font(size):
    return ImageFont.truetype(FONT, size, layout_engine=ImageFont.Layout.BASIC)


def swatches(draw, label, x, y, w, h, across):
    for i, gray in enumerate(GRAYS):
        left, top = (x + i * w, y) if across else (x, y + i * h)
        draw.rectangle((left, top, left + w - 1, top + h - 1), fill=gray, outline=0)
    draw.text((x, y - 16), label, font=font(16), fill=0)


def draw_time(image, text):
    """Same font, size and place as the clock's own time (Draw.draw_time)."""
    draw = ImageDraw.Draw(image)
    draw.rectangle((BOX[0], BOX[1], BOX[2] - 1, BOX[3] - 1), fill=255)
    digits, am_pm = text[:-2], text[-2:]
    width = draw.textlength(digits, font=font(64))
    x = SIZE[0] - width - draw.textlength(am_pm, font=font(32)) - 5
    y = SIZE[1] - 37 - (64 / 1.3) // 2
    draw.text((x, y), digits, font=font(64), fill=0)
    draw.text((x + width, y + 22), am_pm, font=font(32), fill=0)


def make_card(text):
    image = Image.new("L", SIZE, 255)
    draw = ImageDraw.Draw(image)
    swatches(draw, "A: reference", 10, 24, 56, 44, across=True)
    swatches(draw, "B: same rows", 10, 248, 56, 44, across=True)
    swatches(draw, "C: same columns", 272, 24, 116, 44, across=False)
    draw.text((10, 84), "Gray fade", font=font(16), fill=0)
    fade = Image.linear_gradient("L").rotate(90).resize((224, 110))
    palette = Image.new("P", (1, 1))
    palette.putpalette([v for g in GRAYS for v in (g, g, g)] + [0] * 756)
    dithered = fade.convert("RGB").quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG)
    image.paste(dithered.convert("L"), (10, 100))
    draw_time(image, text)
    return image


def flip(image):
    """Dark mode: swaps black with white and light gray with dark gray."""
    swap = dict(zip(GRAYS, reversed(GRAYS)))
    return image.point([swap.get(v, 255 - v) for v in range(256)])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--updates", type=int, default=30)
    parser.add_argument("--dark", action="store_true", help="white on black")
    parser.add_argument("--sleep", action="store_true", help="put the panel to sleep between updates")
    parser.add_argument("--preview", help="save the card as an image and don't touch the display")
    args = parser.parse_args()

    times = [f"12:{minute % 60:02d}pm" for minute in range(args.updates + 1)]
    old = make_card(times[0])
    shown = flip if args.dark else (lambda image: image)
    if args.preview:
        shown(old).save(args.preview)
        return

    from waveshare_epd import epd4in2_V2
    epd = epd4in2_V2.EPD()
    if epd.Init_4Gray() != 0:
        sys.exit("display did not start")
    try:
        start = time.time()
        epd.display_4Gray(epd.getbuffer_4Gray(shown(old)))
        print(f"four-gray refresh: {time.time() - start:.2f}s", flush=True)
        time.sleep(5)

        if args.sleep:
            epd.sleep()
        else:
            leave_gray_mode(epd)
        took = []
        for text in times[1:]:
            new = old.copy()
            draw_time(new, text)
            start = time.time()
            if args.sleep:
                wake_update_sleep(epd, shown(old), shown(new))
            else:
                partial_update(epd, shown(old), shown(new))
            took.append(time.time() - start)
            old = new
            time.sleep(0.5)
        if took:
            print(f"{len(took)} partial updates: {min(took):.2f}-{max(took):.2f}s each, now showing {times[-1]}", flush=True)
    finally:
        if not args.sleep:
            epd.sleep()  # the picture stays, and the panel isn't left powered


if __name__ == "__main__":
    main()
