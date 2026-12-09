"""The /united banner: "ANIMALS OF THE GRASS — we are not nice."

Drawn with Pillow when the bot starts, so there's no image file to keep in the repo.
"""

from __future__ import annotations

import io
import random

from PIL import Image, ImageDraw, ImageFont

W, H = 960, 420
RED, DARK, YELLOW, WHITE, BLACK = (200, 16, 46), (90, 0, 12), (255, 205, 0), (255, 255, 255), (0, 0, 0)


def _font(size: int):
    return ImageFont.load_default(size=size)  # bundled with Pillow, works in the slim container


def _grass(d: ImageDraw.ImageDraw, rnd: random.Random) -> None:
    base = H - 70
    d.rectangle([0, base, W, H], fill=(28, 110, 40))
    for x in range(-10, W + 10, 9):
        h = rnd.randint(22, 55)
        lean = rnd.randint(-10, 10)
        shade = rnd.choice([(40, 150, 55), (55, 175, 70), (30, 125, 45)])
        d.polygon([(x, base + 6), (x + 9, base + 6), (x + 4 + lean, base - h)], fill=shade)


def _bull(d: ImageDraw.ImageDraw, cx: int, cy: int, s: float) -> None:
    """A cartoon angry bull, built from simple shapes."""
    def p(x, y):
        return (cx + x * s, cy + y * s)
    # horns
    d.polygon([p(-70, -40), p(-150, -110), p(-120, -40)], fill=(240, 230, 200), outline=BLACK, width=4)
    d.polygon([p(70, -40), p(150, -110), p(120, -40)], fill=(240, 230, 200), outline=BLACK, width=4)
    # ears
    d.ellipse([*p(-125, -30), *p(-75, 5)], fill=(70, 40, 25), outline=BLACK, width=4)
    d.ellipse([*p(75, -30), *p(125, 5)], fill=(70, 40, 25), outline=BLACK, width=4)
    # head
    d.rounded_rectangle([*p(-85, -60), *p(85, 90)], radius=int(55 * s), fill=(95, 55, 30), outline=BLACK, width=5)
    # snout
    d.rounded_rectangle([*p(-62, 30), *p(62, 105)], radius=int(35 * s), fill=(230, 160, 150), outline=BLACK, width=5)
    d.ellipse([*p(-38, 55), *p(-16, 80)], fill=BLACK)
    d.ellipse([*p(16, 55), *p(38, 80)], fill=BLACK)
    # nose ring
    d.arc([*p(-22, 75), *p(22, 118)], start=20, end=160, fill=YELLOW, width=max(3, int(7 * s)))
    # angry eyes + brows
    d.ellipse([*p(-55, -22), *p(-20, 10)], fill=WHITE, outline=BLACK, width=3)
    d.ellipse([*p(20, -22), *p(55, 10)], fill=WHITE, outline=BLACK, width=3)
    d.ellipse([*p(-40, -10), *p(-26, 6)], fill=RED)
    d.ellipse([*p(26, -10), *p(40, 6)], fill=RED)
    d.line([p(-62, -38), p(-12, -14)], fill=BLACK, width=max(4, int(10 * s)))
    d.line([p(62, -38), p(12, -14)], fill=BLACK, width=max(4, int(10 * s)))
    # angry snorts out of the nostrils
    for side in (-1, 1):
        for dy in (-14, 0, 14):
            d.line([p(side * 72, 72 + dy), p(side * 118, 62 + dy * 1.6)],
                   fill=(245, 245, 245), width=max(3, int(7 * s)))

def _text(d: ImageDraw.ImageDraw, xy, text, size, fill, stroke=6, anchor="la") -> None:
    d.text(xy, text, font=_font(size), fill=fill, stroke_width=stroke, stroke_fill=BLACK, anchor=anchor)


def united_banner() -> bytes:
    rnd = random.Random(7)  # same picture every time
    img = Image.new("RGB", (W, H), RED)
    d = ImageDraw.Draw(img)
    # background stripes
    for i in range(-H, W, 60):
        d.polygon([(i, 0), (i + 30, 0), (i + 30 + H, H), (i + H, H)], fill=(185, 10, 38))
    d.rectangle([0, 0, W, 10], fill=DARK)
    _grass(d, rnd)
    _bull(d, 190, 175, 1.05)
    # text
    _text(d, (650, 60), "ANIMALS", 86, YELLOW, anchor="ma")
    _text(d, (650, 145), "OF THE GRASS", 62, WHITE, anchor="ma")
    d.rounded_rectangle([420, 235, 880, 305], radius=14, fill=BLACK)
    d.text((650, 270), "we are not nice.", font=_font(44), fill=YELLOW, anchor="mm")
    # warning label
    d.rounded_rectangle([20, 22, 166, 58], radius=8, fill=YELLOW, outline=BLACK, width=3)
    d.polygon([(32, 52), (46, 28), (60, 52)], fill=BLACK)
    d.text((46, 45), "!", font=_font(18), fill=YELLOW, anchor="mm")
    d.text((112, 40), "CAUTION", font=_font(20), fill=BLACK, anchor="mm")
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


if __name__ == "__main__":
    open("united_banner.png", "wb").write(united_banner())
