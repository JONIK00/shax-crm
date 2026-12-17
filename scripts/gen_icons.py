#!/usr/bin/env python3
"""Генерация PWA-иконок из логотипа сайта «У Шаха» (app/static/logo.svg).

Логотип взят с https://jonik00-stal-barbershop-bf50.twc1.net/ :
тёмный квадрат #121212, медно-рыжая (#b5502e) надпись с расчёской и ножницами.

Варианты:
  icon-*.png        — как на сайте: скруглённый квадрат, прозрачный фон;
  icon-maskable-*.png — сплошной фон (лаунчер обрезает сам), логотип в safe-zone;
  apple-touch-icon.png — сплошной квадрат (iOS сам скругляет углы).

Требует: pip install pillow cairosvg
Запуск: python scripts/gen_icons.py
"""
import os
import sys

try:
    import cairosvg
except ImportError:
    print("Нужен cairosvg: pip install cairosvg")
    sys.exit(1)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "app", "static")
OUT = os.path.join(STATIC, "icons")
LOGO = os.path.join(STATIC, "logo.svg")

SIZES = {
    "icon-192.png": (192, "any"),
    "icon-512.png": (512, "any"),
    "icon-maskable-192.png": (192, "maskable"),
    "icon-maskable-512.png": (512, "maskable"),
    "apple-touch-icon.png": (180, "apple"),
}

# Во сколько раз уменьшить надпись внутри сплошного фона,
# чтобы её не срезала круглая маска лаунчера (safe-zone 80%).
CONTENT_SCALE = 0.85


def load_svg() -> str:
    with open(LOGO, encoding="utf-8") as f:
        return f.read()


def fullbleed_svg(svg: str) -> str:
    """Сплошной фон без скругления + логотип, уменьшенный к центру."""
    svg = svg.replace('rx="14"', 'rx="0"')
    # масштабируем содержимое вокруг центра холста (32,32)
    inner = svg.find('<g transform="translate(8 8)">')
    if inner == -1:
        raise RuntimeError("Не найдена группа логотипа в logo.svg")
    wrapped = (
        '<g transform="translate(32 32) '
        f'scale({CONTENT_SCALE}) translate(-32 -32)">'
    )
    svg = svg[:inner] + wrapped + svg[inner:]
    svg = svg.replace("</svg>", "</g></svg>")
    return svg


def render(svg: str, px: int) -> bytes:
    return cairosvg.svg2png(bytestring=svg.encode("utf-8"),
                            output_width=px, output_height=px)


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    base_svg = load_svg()
    fb_svg = fullbleed_svg(base_svg)

    for name, (px, kind) in SIZES.items():
        svg = base_svg if kind == "any" else fb_svg
        png = render(svg, px)
        with open(os.path.join(OUT, name), "wb") as f:
            f.write(png)
        print(f"  ok  {name} ({px}x{px}, {kind})")
    print(f"Иконки записаны в {OUT}")


if __name__ == "__main__":
    main()
