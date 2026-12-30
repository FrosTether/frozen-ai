"""Draws the Frozen AI icon (white snowflake on blue) as icon.ico for Windows.
Usage: python packaging/make_icon.py OUT.ico   (needs Pillow)"""
import math
import sys

from PIL import Image, ImageDraw


def draw(size: int) -> Image.Image:
    s = size / 108
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=int(22 * s), fill=(0, 51, 204, 255))
    w = max(2, int(7 * s))
    cx = cy = 54
    for k in range(6):
        a = math.radians(90 + 60 * k)
        pt = lambda r: (s * (cx + r * math.cos(a)), s * (cy - r * math.sin(a)))
        d.line([pt(6), pt(40)], fill="white", width=w)
        for r in (20, 31):
            bx, by = pt(r)
            for sign in (-1, 1):
                b = a + sign * math.radians(40)
                d.line([(bx, by), (bx + 11 * s * math.cos(b), by - 11 * s * math.sin(b))], fill="white", width=w)
    return img


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "icon.ico"
    draw(256).save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote", out)
