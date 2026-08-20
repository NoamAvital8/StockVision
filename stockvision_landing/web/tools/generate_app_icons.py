"""Generate deterministic StockVision PWA icons from the site's brand mark."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


OUTPUT_DIRECTORY = Path(__file__).resolve().parents[1] / "website" / "static" / "images"
CANVAS_SIZE = 1024


def _scaled(value: int) -> int:
    return value * 2


def build_icon() -> Image.Image:
    """Render the icon at 1024px so downsampled edges remain smooth."""

    image = Image.new("RGB", (CANVAS_SIZE, CANVAS_SIZE), "#071221")
    pixels = image.load()
    for y in range(CANVAS_SIZE):
        ratio = y / (CANVAS_SIZE - 1)
        for x in range(CANVAS_SIZE):
            diagonal = min(1.0, (x / (CANVAS_SIZE - 1) + ratio) / 2)
            pixels[x, y] = (
                round(7 + (16 - 7) * diagonal),
                round(18 + (34 - 18) * diagonal),
                round(33 + (63 - 33) * diagonal),
            )

    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, CANVAS_SIZE - 1, CANVAS_SIZE - 1),
        radius=_scaled(112),
        fill=255,
    )
    transparent = Image.new("RGBA", image.size, (0, 0, 0, 0))
    transparent.paste(image.convert("RGBA"), mask=mask)
    draw = ImageDraw.Draw(transparent)

    bars = (
        ((104, 292, 162, 384), "#ff556f"),
        ((195, 235, 253, 384), "#f5c451"),
        ((286, 166, 344, 384), "#21dc8b"),
    )
    for bounds, color in bars:
        draw.rounded_rectangle(
            tuple(_scaled(value) for value in bounds),
            radius=_scaled(18),
            fill=color,
        )

    line_points = [(112, 278), (211, 192), (274, 230), (382, 118)]
    draw.line(
        [(_scaled(x), _scaled(y)) for x, y in line_points],
        fill="#f5f7fb",
        width=_scaled(30),
        joint="curve",
    )
    draw.line(
        [(_scaled(321), _scaled(118)), (_scaled(382), _scaled(118)), (_scaled(382), _scaled(179))],
        fill="#f5f7fb",
        width=_scaled(30),
        joint="curve",
    )
    return transparent


def main() -> None:
    """Write the two install sizes referenced by the web-app manifest."""

    OUTPUT_DIRECTORY.mkdir(parents=True, exist_ok=True)
    icon = build_icon()
    for size in (192, 512):
        icon.resize((size, size), Image.Resampling.LANCZOS).save(
            OUTPUT_DIRECTORY / f"app-icon-{size}.png",
            optimize=True,
        )


if __name__ == "__main__":
    main()
