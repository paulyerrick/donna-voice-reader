#!/usr/bin/env python3
"""Build the macOS app icon (assets/icon-1024.png) matching the Donna UI nav logo.

Follows Apple's macOS icon grid so Donna sits alongside other Dock icons: an
824x824 rounded-rect body (corner radius ~185) centered on a transparent
1024x1024 canvas, with a soft drop shadow in the margin. macOS does not mask or
round app icons itself, so the shape and transparency must be in the image.
"""

import os
from PIL import Image, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets", "icon-1024.png")

SIZE = 1024
BODY = 824                      # Apple macOS icon grid: body size on a 1024 canvas
RADIUS = 185                    # corner radius of the body at that size
SS = 4                          # supersampling factor for smooth (anti-aliased) edges

ACCENT1 = (255, 0, 170)   # #ff00aa
ACCENT2 = (0, 229, 255)   # #00e5ff


def body_box(scale=1):
    m = (SIZE - BODY) // 2
    return tuple(v * scale for v in (m, m, m + BODY, m + BODY))


def aa_mask(draw_fn):
    """Render a mask at SS x resolution and downsample, for anti-aliased edges."""
    big = Image.new("L", (SIZE * SS, SIZE * SS), 0)
    draw_fn(ImageDraw.Draw(big))
    return big.resize((SIZE, SIZE), Image.LANCZOS)


def body_mask():
    return aa_mask(lambda d: d.rounded_rectangle(body_box(SS), radius=RADIUS * SS, fill=255))


def horizontal_gradient():
    """Pink (left edge of the body) to cyan (right edge), like the in-app logo."""
    x0, _, x1, _ = body_box()
    ramp = Image.new("RGB", (SIZE, 1))
    px = ramp.load()
    for x in range(SIZE):
        t = min(max((x - x0) / (x1 - x0), 0.0), 1.0)
        px[x, 0] = tuple(int(ACCENT1[c] + (ACCENT2[c] - ACCENT1[c]) * t) for c in range(3))
    return ramp.resize((SIZE, SIZE)).convert("RGBA")


def drop_shadow(mask):
    """Soft shadow like Apple's icon template: slightly offset down, blurred."""
    shadow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    alpha = mask.point(lambda a: int(a * 0.32))
    shifted = Image.new("L", (SIZE, SIZE), 0)
    shifted.paste(alpha, (0, 12))
    shadow.putalpha(shifted.filter(ImageFilter.GaussianBlur(radius=14)))
    return shadow


def glass_highlight():
    """Soft white sheen across the top of the body."""
    x0, y0, x1, y1 = body_box()
    inset = 34
    hl = aa_mask(lambda d: d.rounded_rectangle(
        [(x0 + inset) * SS, (y0 + inset) * SS, (x1 - inset) * SS, (y0 + BODY * 0.44) * SS],
        radius=(RADIUS - inset) * SS, fill=255,
    )).filter(ImageFilter.GaussianBlur(radius=10))
    layer = Image.new("RGBA", (SIZE, SIZE), (255, 255, 255, 0))
    layer.putalpha(hl.point(lambda a: int(a * 0.12)))
    return layer


def soundwave():
    """White rounded bars, centered on the body."""
    heights = [0.38, 0.72, 1.0, 0.58, 0.34]
    bar_w, gap = 46, 32
    max_h = BODY * 0.40
    total_w = len(heights) * bar_w + (len(heights) - 1) * gap
    cx = cy = SIZE / 2
    x = cx - total_w / 2

    def draw(d):
        for i, h in enumerate(heights):
            bx0 = x + i * (bar_w + gap)
            bh = max_h * h
            d.rounded_rectangle(
                [bx0 * SS, (cy - bh / 2) * SS, (bx0 + bar_w) * SS, (cy + bh / 2) * SS],
                radius=bar_w / 2 * SS, fill=255,
            )

    mask = aa_mask(draw)
    bars = Image.new("RGBA", (SIZE, SIZE), (255, 255, 255, 0))
    bars.putalpha(mask.point(lambda a: int(a * 0.95)))

    # Subtle shadow under the bars so they lift off the gradient.
    shadow = Image.new("RGBA", (SIZE, SIZE), (40, 0, 60, 0))
    sm = Image.new("L", (SIZE, SIZE), 0)
    sm.paste(mask.point(lambda a: int(a * 0.28)), (0, 6))
    shadow.putalpha(sm.filter(ImageFilter.GaussianBlur(radius=10)))
    return Image.alpha_composite(shadow, bars)


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    mask = body_mask()

    body = horizontal_gradient()
    body = Image.alpha_composite(body, glass_highlight())
    body = Image.alpha_composite(body, soundwave())
    body.putalpha(mask)

    canvas = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    canvas = Image.alpha_composite(canvas, drop_shadow(mask))
    canvas = Image.alpha_composite(canvas, body)

    canvas.save(OUT, "PNG")
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    main()
