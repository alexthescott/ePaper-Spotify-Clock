"""
Adds glyphs the DS font lacks (Cyrillic, Japanese, Korean, Polish, Czech...)
from Galmuri9, a pixel font drawn on the same grid. Existing DS glyphs are
never replaced, so re-running this only fills gaps.

    python3 tools/extend_font.py path/to/Galmuri9.ttf

Galmuri: https://github.com/quiple/galmuri (SIL Open Font License 1.1, see
ePaperFonts/Galmuri-LICENSE.txt). Needs fonttools (requirements-dev.txt).
"""
import sys

from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

DS_PATH = "ePaperFonts/Nintendo-DS-BIOS.ttf"
DS_UNITS_PER_PIXEL = 64        # 1024 units per em, drawn at 16px
GALMURI_UNITS_PER_PIXEL = 100  # 1000 units per em, drawn at 10px
DS_EXTRA_SPACING = 12          # every DS glyph's advance is a whole pixel count plus this


def extend(ds: TTFont, galmuri: TTFont) -> int:
    scale = DS_UNITS_PER_PIXEL / GALMURI_UNITS_PER_PIXEL
    ds_cmap, source_cmap = ds.getBestCmap(), galmuri.getBestCmap()
    source_glyphs = galmuri.getGlyphSet()
    order = list(ds.getGlyphOrder())
    added = {}
    for codepoint in sorted(set(source_cmap) - set(ds_cmap)):
        # The cmap format this font uses only covers the Basic Multilingual Plane.
        if codepoint < 0x20 or codepoint > 0xFFFF:
            continue
        name = f"uni{codepoint:04X}"
        if name in ds["glyf"].glyphs:
            continue
        source_name = source_cmap[codepoint]
        pen = TTGlyphPen(None)
        # Recording first flattens composite glyphs into plain outlines.
        recording = DecomposingRecordingPen(source_glyphs)
        source_glyphs[source_name].draw(recording)
        recording.replay(TransformPen(pen, (scale, 0, 0, scale, 0, 0)))
        glyph = pen.glyph()
        glyph.recalcBounds(ds["glyf"])
        ds["glyf"].glyphs[name] = glyph
        advance = round(galmuri["hmtx"][source_name][0] * scale) + DS_EXTRA_SPACING
        ds["hmtx"].metrics[name] = (advance, getattr(glyph, "xMin", 0))
        order.append(name)
        added[codepoint] = name

    ds.setGlyphOrder(order)
    ds["glyf"].setGlyphOrder(order)
    for table in ds["cmap"].tables:
        if table.isUnicode():
            table.cmap.update(added)
    ds["post"].formatType = 3.0  # glyph names aren't needed at runtime
    return len(added)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    font = TTFont(DS_PATH)
    count = extend(font, TTFont(sys.argv[1]))
    font.save(DS_PATH)
    print(f"Added {count} glyphs to {DS_PATH}")
