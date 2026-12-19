#!/usr/bin/env python3
"""Draw a devices/<model>/layout.json as a labelled wireframe PNG, to check it by eye.

Usage: preview_layout.py <layout.json> <out.png> [scale]
"""
import json
import sys

from PIL import Image, ImageDraw, ImageFont


def main():
    lay = json.load(open(sys.argv[1], encoding="utf-8"))
    out = sys.argv[2]
    k = float(sys.argv[3]) if len(sys.argv) > 3 else 2.0
    W, H = lay["design"]
    img = Image.new("RGB", (int(W * k), int(H * k)), (250, 250, 250))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", int(7 * k))
    except OSError:
        font = ImageFont.load_default()

    def R(r, **kw):
        x, y, w, h = r
        d.rectangle((x * k, y * k, (x + w) * k, (y + h) * k), **kw)

    def C(c, r, **kw):
        x, y = c
        d.ellipse(((x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k), **kw)

    R(lay["panel"], outline=(0, 0, 0), width=2)
    for key in ("grille",):
        if lay.get(key):
            R(lay[key], outline=(160, 160, 160))
    if lay.get("bezel"):
        R(lay["bezel"], outline=(90, 90, 90), width=2)
    R(lay["screen"], fill=(20, 20, 30))
    for key in ("touch_strip", "rate_lights", "crossfader"):
        if lay.get(key):
            R(lay[key]["rect"], outline=(0, 120, 0), width=2)
    for o in lay.get("oleds", []):
        R(o["rect"], fill=(40, 40, 60))
    style = {"light": (225, 220, 210), "dark": (90, 90, 90), "red": (170, 60, 60)}
    for b in lay["buttons"]:
        R(b["rect"], fill=style[b["style"]], outline=(0, 0, 0))
        x, y, w, h = b["rect"]
        txt = b.get("label") or b.get("cap_label") or ""
        d.text(((x + w / 2) * k, (y + h / 2) * k), txt.replace("\n", " "), font=font,
               fill=(0, 0, 0) if b["style"] == "light" else (255, 255, 255), anchor="mm")
        d.text(((x + w / 2) * k, (y - 4) * k), b["name"], font=font, fill=(0, 0, 200), anchor="mm")
    for p in lay["pads"]:
        R(p["rect"], fill=(255, 235, 200), outline=(0, 0, 0))
        x, y, w, h = p["rect"]
        d.text(((x + w / 2) * k, (y + h / 2) * k), p["name"], font=font, fill=(0, 0, 0), anchor="mm")
    for kn in lay["knobs"]:
        C(kn["center"], kn["r"], fill=(60, 60, 60))
        d.text((kn["center"][0] * k, kn["center"][1] * k), kn["name"], font=font, fill=(255, 255, 0), anchor="mm")
    for led in lay.get("qlink_leds", []):
        C(led["center"], led["r"], fill=(255, 140, 0))
    for key in ("dial", "volume"):
        if lay.get(key):
            C(lay[key]["center"], lay[key]["r"], fill=(50, 50, 50))
            d.text((lay[key]["center"][0] * k, lay[key]["center"][1] * k), key.upper(), font=font,
                   fill=(255, 255, 0), anchor="mm")
    img.save(out)
    print("wrote", out, img.size)


if __name__ == "__main__":
    main()
