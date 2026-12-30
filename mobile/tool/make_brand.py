"""Rin by F69 Labs — builds every icon from the Japanese maple leaf photo (assets/brand/rin_leaf_photo.png):

  assets/brand/rin_icon.png (512, in-app), rin_leaf.png (transparent emblem), rin_icon_1024.png (store)
  Android: launcher icons (legacy + adaptive), themed-icon monochrome, notification icon, brand colours
  iOS: the AppIcon set

The leaf is cut out of the paper by colour (soft edges kept, paper specks dropped) and centred on clean beige, so
every size has the same margins. Run from the repo root:

    backend/.venv/Scripts/python.exe mobile/tool/make_brand.py
"""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter

ROOT = Path(__file__).resolve().parents[1]  # mobile/
RES = ROOT / "android" / "app" / "src" / "main" / "res"
PHOTO = ROOT / "assets" / "brand" / "rin_leaf_photo.png"

BEIGE = (243, 230, 214)  # #F3E6D6 — the paper, a touch lighter
MAPLE = "#C8102E"
MAPLE_DEEP = "#8E0B20"


def _components(mask: list[list[bool]]) -> list[list[tuple[int, int]]]:
    h, w = len(mask), len(mask[0])
    seen = [[False] * w for _ in range(h)]
    out = []
    for y0 in range(h):
        for x0 in range(w):
            if not mask[y0][x0] or seen[y0][x0]:
                continue
            stack, comp = [(x0, y0)], []
            seen[y0][x0] = True
            while stack:
                x, y = stack.pop()
                comp.append((x, y))
                for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                    if 0 <= nx < w and 0 <= ny < h and mask[ny][nx] and not seen[ny][nx]:
                        seen[ny][nx] = True
                        stack.append((nx, ny))
            out.append(comp)
    return out


def _main_shape(alpha: Image.Image) -> tuple[Image.Image, Image.Image]:
    """(mask of the leaf alone — its largest connected region, soft 2 px edge; mask of its interior holes)."""
    w, h = alpha.size
    px = alpha.load()
    solid = [[px[x, y] > 100 for x in range(w)] for y in range(h)]
    leaf = max(_components(solid), key=len)
    keep = [[False] * w for _ in range(h)]
    for x, y in leaf:
        keep[y][x] = True
    mask, holes = Image.new("L", (w, h), 0), Image.new("L", (w, h), 0)
    mp, hp = mask.load(), holes.load()
    for x, y in leaf:
        mp[x, y] = 255
    for hole in _components([[not v for v in row] for row in keep]):  # background pockets not touching the edge
        if all(0 < x < w - 1 and 0 < y < h - 1 for x, y in hole):
            for x, y in hole:
                hp[x, y] = mp[x, y] = 255
    return mask.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(1)), holes


def leaf_cutout() -> Image.Image:
    """The leaf on a transparent background, cropped to its bounds."""
    rgb = Image.open(PHOTO).convert("RGB")
    r, g, b = rgb.split()
    # "redness" = R − max(G, B): ~20 on the paper, ~200 on the leaf → a soft alpha that keeps anti-aliased edges
    red = ImageChops.subtract(r, ImageChops.lighter(g, b))
    alpha = red.point(lambda v: max(0, min(255, (v - 55) * 3)))
    shape, holes = _main_shape(alpha)
    alpha = ImageChops.lighter(ImageChops.multiply(alpha, shape), holes)  # flecks out, pale vein junction filled
    leaf = rgb.convert("RGBA")
    leaf.putalpha(alpha)
    return leaf.crop(alpha.getbbox())


def icon(size: int, *, fill: float, bg: tuple[int, int, int] | None = BEIGE, white: bool = False) -> Image.Image:
    """The leaf scaled so its longer side is `fill` of the canvas, centred, on `bg` (None = transparent)."""
    leaf = leaf_cutout()
    if white:
        leaf = Image.merge("RGBA", (*Image.new("RGB", leaf.size, (255, 255, 255)).split(), leaf.getchannel("A")))
    scale = fill * size / max(leaf.size)
    leaf = leaf.resize((max(1, round(leaf.width * scale)), max(1, round(leaf.height * scale))), Image.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (*bg, 255) if bg else (0, 0, 0, 0))
    canvas.alpha_composite(leaf, ((size - leaf.width) // 2, (size - leaf.height) // 2))
    return canvas


def main() -> None:
    brand = ROOT / "assets" / "brand"
    icon(512, fill=0.80).convert("RGB").save(brand / "rin_icon.png")
    icon(1024, fill=0.80).convert("RGB").save(brand / "rin_icon_1024.png")
    icon(256, fill=0.94, bg=None).save(brand / "rin_leaf.png")  # emblem on white circles in the UI

    # Android: legacy square icons (launchers apply their own mask)
    for density, px in {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}.items():
        icon(px, fill=0.80).convert("RGB").save(RES / f"mipmap-{density}" / "ic_launcher.png")
    # Android 8+: adaptive icon — leaf inside the 66dp safe zone of the 108dp canvas, beige background colour;
    # Android 13 themed icon uses the leaf's silhouette
    for density, px in {"mdpi": 108, "hdpi": 162, "xhdpi": 216, "xxhdpi": 324, "xxxhdpi": 432}.items():
        folder = RES / f"drawable-{density}"
        folder.mkdir(exist_ok=True)
        icon(px, fill=0.58, bg=None).save(folder / "ic_launcher_foreground.png")
        icon(px, fill=0.58, bg=None, white=True).save(folder / "ic_launcher_monochrome.png")
    # notification icon: white silhouette on transparent (Android tints it)
    for density, px in {"mdpi": 24, "hdpi": 36, "xhdpi": 48, "xxhdpi": 72, "xxxhdpi": 96}.items():
        icon(px, fill=0.96, bg=None, white=True).save(RES / f"drawable-{density}" / "ic_stat_rin.png")
    anydpi = RES / "mipmap-anydpi-v26"
    anydpi.mkdir(exist_ok=True)
    (anydpi / "ic_launcher.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '    <background android:drawable="@color/rin_beige" />\n'
        '    <foreground android:drawable="@drawable/ic_launcher_foreground" />\n'
        '    <monochrome android:drawable="@drawable/ic_launcher_monochrome" />\n'
        '</adaptive-icon>\n', encoding="utf-8", newline="\n")
    (RES / "values" / "colors.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
        '    <color name="rin_beige">#%02X%02X%02X</color>\n' % BEIGE +
        f'    <color name="rin_maple">{MAPLE}</color>\n'
        f'    <color name="rin_maple_deep">{MAPLE_DEEP}</color>\n'
        '</resources>\n', encoding="utf-8", newline="\n")

    # iOS: every size listed in the AppIcon set (opaque, no alpha)
    icons = ROOT / "ios" / "Runner" / "Assets.xcassets" / "AppIcon.appiconset"
    for entry in json.loads((icons / "Contents.json").read_text(encoding="utf-8"))["images"]:
        px = round(float(entry["size"].split("x")[0]) * int(entry["scale"].rstrip("x")))
        icon(px, fill=0.80).convert("RGB").save(icons / entry["filename"])
    print("Rin icons written from", PHOTO.name, "· leaf", leaf_cutout().size)


if __name__ == "__main__":
    main()
