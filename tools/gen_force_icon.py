"""Draws force_icon.png / force_icon.ico: the Force panel in the app's style (black body, screen, 8 x 8 pads with
a few lit, dim-white resting pads), for the window and an exe built for the Force."""
import os
from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = 1024


def draw():
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([60, 80, S - 40, S - 20], 150, fill=(0, 0, 0, 170))
    im.alpha_composite(sh.filter(ImageFilter.GaussianBlur(28)))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([40, 40, S - 40, S - 40], 140, fill=(40, 40, 42, 255))
    d.rounded_rectangle([40, 40, S - 40, S - 40], 140, outline=(70, 70, 74, 255), width=10)
    # screen
    d.rounded_rectangle([130, 120, S - 130, 400], 26, fill=(6, 6, 8, 255))
    d.rectangle([160, 150, S - 160, 370], fill=(18, 24, 34, 255))
    for i, c in enumerate([(255, 150, 40), (60, 230, 80), (70, 110, 255), (255, 60, 50)]):
        x = 190 + i * 168
        d.rectangle([x, 300 - 30 * (i % 3), x + 130, 345], fill=c + (255,))
    d.rectangle([160, 150, S - 160, 190], fill=(32, 40, 54, 255))
    # pads: 8 x 8, a few lit like a clip grid
    lit = {(0, 0): (255, 60, 50), (1, 0): (255, 150, 40), (2, 0): (255, 230, 50), (3, 0): (60, 230, 80),
           (0, 1): (255, 60, 50), (2, 1): (255, 230, 50), (4, 1): (60, 220, 255), (5, 1): (70, 110, 255),
           (1, 2): (255, 150, 40), (3, 2): (60, 230, 80), (6, 2): (180, 90, 255), (7, 2): (255, 80, 220),
           (0, 3): (255, 60, 50), (4, 3): (60, 220, 255), (6, 3): (180, 90, 255)}
    x0, y0, step, size = 130, 450, 98, 80
    for r in range(5):
        for c in range(8):
            col = lit.get((c, r), (118, 120, 124))
            x, y = x0 + c * step, y0 + r * step
            d.rounded_rectangle([x, y, x + size, y + size - 18], 14, fill=col + (255,))
    return im


def main():
    im = draw()
    im.resize((256, 256), Image.LANCZOS).save(os.path.join(HERE, "force_icon.png"))
    im.save(os.path.join(HERE, "force_icon.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64),
                                                        (128, 128), (256, 256)])
    print("written force_icon.png and force_icon.ico")


if __name__ == "__main__":
    main()
