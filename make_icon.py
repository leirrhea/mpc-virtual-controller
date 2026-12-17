#!/usr/bin/env python3
"""Generate mpc_icon.png / mpc_icon.ico for the MPC One+ Virtual Controller."""
import os
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
S = 1024  # draw large, then downsample for smooth edges


def rounded(draw, box, radius, fill, outline=None, width=1):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def main():
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    # red MPC One+ panel
    rounded(d, (24, 24, S - 24, S - 24), 140, (166, 30, 37, 255), (88, 13, 18, 255), 22)
    # subtle top highlight
    rounded(d, (50, 50, S - 50, S - 50), 118, None, (210, 70, 78, 160), 8)

    # screen
    rounded(d, (112, 120, 650, 470), 28, (10, 10, 10, 255), (45, 45, 45, 255), 10)
    # miniature screen content: a few coloured clips / bars
    d.rectangle((140, 145, 622, 165), fill=(80, 20, 24, 255))
    bars = [(150, 300, 40, 120, (230, 70, 70)), (205, 260, 40, 160, (235, 190, 70)),
            (260, 315, 40, 105, (240, 140, 40)), (315, 230, 40, 190, (60, 190, 110)),
            (370, 280, 40, 140, (45, 130, 235)), (425, 250, 40, 170, (150, 80, 230)),
            (480, 295, 40, 125, (230, 70, 70)), (535, 270, 40, 150, (235, 190, 70)),
            (590, 305, 30, 115, (45, 130, 235))]
    for x, y, w, h, c in bars:
        d.rounded_rectangle((x, y, x + w, y + h), radius=8, fill=c + (255,))

    # 4x4 pads
    pad_cols = [(238, 64, 64), (226, 189, 69), (240, 139, 40), (240, 139, 40),
                (238, 64, 64), (226, 189, 69), (56, 201, 106), (39, 184, 204),
                (153, 80, 232), (226, 189, 69), (45, 110, 232), (45, 110, 232),
                (153, 80, 232), (153, 80, 232), (56, 201, 106), (45, 110, 232)]
    x0, y0, pw, ph, gx, gy = 120, 530, 100, 82, 28, 24
    k = 0
    for row in range(4):
        for col in range(4):
            x = x0 + col * (pw + gx)
            y = y0 + row * (ph + gy)
            colr = pad_cols[k]
            k += 1
            rounded(d, (x, y, x + pw, y + ph), 14, (25, 25, 25, 255), colr + (255,), 9)

    # four Q-Link knobs in a vertical column at right
    kx = 820
    for i, ky in enumerate((190, 400, 610, 820)):
        r = 68
        d.ellipse((kx - r - 10, ky - r - 10, kx + r + 10, ky + r + 10), fill=(86, 14, 18, 255))
        d.ellipse((kx - r, ky - r, kx + r, ky + r), fill=(30, 30, 30, 255), outline=(120, 120, 120, 255), width=8)
        d.ellipse((kx - r + 20, ky - r + 20, kx + r - 20, ky + r - 20), fill=(58, 58, 58, 255), outline=(15, 15, 15, 255), width=6)
        d.line((kx, ky, kx - 20 + i * 12, ky - r + 26), fill=(245, 245, 245, 255), width=12)
        d.ellipse((kx - 10, ky - 10, kx + 10, ky + 10), fill=(140, 140, 140, 255))

    # small Q-LINK / bank buttons at top right
    rounded(d, (735, 80, 930, 136), 10, (225, 219, 212, 255))
    for i in range(4):
        bx = 735 + i * 50
        rounded(d, (bx, 980 - 80 + 14, bx + 38, 980 - 22), 6, (225, 219, 212, 255))

    # downsample
    out = im.resize((256, 256), Image.LANCZOS)
    out.save(os.path.join(HERE, "mpc_icon.png"))
    out.save(os.path.join(HERE, "mpc_icon.ico"),
             sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote mpc_icon.png and mpc_icon.ico")


if __name__ == "__main__":
    main()
