#!/usr/bin/env python3
"""logo.png dan Android launcher ikonkalari va splash logotipini yasaydi."""
import os
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(os.path.dirname(ROOT), "logo.png")
RES = os.path.join(ROOT, "app", "src", "main", "res")

LAUNCHER = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
FOREGROUND = {"mdpi": 108, "hdpi": 162, "xhdpi": 216, "xxhdpi": 324, "xxxhdpi": 432}


def circle_mask(size):
    mask = Image.new("L", (size * 4, size * 4), 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    return mask.resize((size, size), Image.LANCZOS)


def main():
    src = Image.open(SRC).convert("RGBA")

    for density, size in LAUNCHER.items():
        folder = os.path.join(RES, "mipmap-" + density)
        os.makedirs(folder, exist_ok=True)

        square = src.resize((size, size), Image.LANCZOS)
        square.save(os.path.join(folder, "ic_launcher.png"))

        rounded = square.copy()
        rounded.putalpha(Image.composite(square.getchannel("A"), Image.new("L", (size, size), 0),
                                         circle_mask(size)))
        rounded.save(os.path.join(folder, "ic_launcher_round.png"))

    for density, size in FOREGROUND.items():
        folder = os.path.join(RES, "mipmap-" + density)
        os.makedirs(folder, exist_ok=True)
        inner = int(size * 0.58)
        logo = src.resize((inner, inner), Image.LANCZOS)
        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        offset = (size - inner) // 2
        canvas.paste(logo, (offset, offset), logo)
        canvas.save(os.path.join(folder, "ic_launcher_foreground.png"))

    # Splash ekran uchun logo (xxxhdpi: 192px = 64dp)
    splash_folder = os.path.join(RES, "drawable-xxxhdpi")
    os.makedirs(splash_folder, exist_ok=True)
    src.resize((192, 192), Image.LANCZOS).save(os.path.join(splash_folder, "splash_logo.png"))

    print("icons written to", RES)


if __name__ == "__main__":
    main()
