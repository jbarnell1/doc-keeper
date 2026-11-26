"""Draw the Doc Keeper app icon (a manila folder holding a page) as SVG and PNGs.

One shape list feeds both renderers so the SVG and PNG icons can never drift apart.
Run from the repo root:  uv run python scripts/make_icons.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[1] / "src/doc_keeper/web/static/icons"
BG = "#0c0f13"

# (kind, (x0, y0, x1, y1) or polygon points, corner radius, fill) on a 512 canvas.
SHAPES: list[tuple[str, object, int, str]] = [
    ("rect", (92, 128, 420, 392), 26, "#b5833a"),  # folder back
    ("poly", [(92, 154), (118, 112), (214, 112), (240, 148), (92, 148)], 0, "#b5833a"),  # tab
    ("rect", (150, 92, 362, 330), 16, "#eef2f6"),  # the page
    ("rect", (184, 136, 328, 152), 8, "#5fd4c3"),  # text lines
    ("rect", (184, 172, 304, 186), 7, "#9aa7b5"),
    ("rect", (184, 204, 318, 218), 7, "#9aa7b5"),
    ("rect", (92, 218, 420, 404), 26, "#e3b25b"),  # folder front
    ("rect", (230, 252, 282, 264), 6, "#b5833a"),  # front label slot
]


def svg(scale: float = 1.0, rounded_bg: bool = True) -> str:
    offset = 256 * (1 - scale)
    parts = [f'<rect width="512" height="512" rx="{112 if rounded_bg else 0}" fill="{BG}"/>']
    group = [f'<g transform="translate({offset:.1f} {offset:.1f}) scale({scale})">']
    for kind, geo, radius, fill in SHAPES:
        if kind == "rect":
            x0, y0, x1, y1 = geo  # type: ignore[misc]
            group.append(
                f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" '
                f'rx="{radius}" fill="{fill}"/>'
            )
        else:
            points = " ".join(f"{x},{y}" for x, y in geo)  # type: ignore[union-attr]
            group.append(f'<polygon points="{points}" fill="{fill}"/>')
    group.append("</g>")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
        + "".join(parts + group)
        + "</svg>\n"
    )


def png(size: int, scale: float = 1.0, rounded_bg: bool = True) -> Image.Image:
    ss = 4  # supersample for smooth edges
    canvas = 512 * ss
    img = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        (0, 0, canvas - 1, canvas - 1), radius=112 * ss if rounded_bg else 0, fill=BG
    )
    offset = 256 * (1 - scale)

    def t(v: float) -> float:
        return (offset + v * scale) * ss

    for kind, geo, radius, fill in SHAPES:
        if kind == "rect":
            x0, y0, x1, y1 = geo  # type: ignore[misc]
            draw.rounded_rectangle(
                (t(x0), t(y0), t(x1), t(y1)), radius=radius * scale * ss, fill=fill
            )
        else:
            draw.polygon([(t(x), t(y)) for x, y in geo], fill=fill)  # type: ignore[union-attr]
    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "icon.svg").write_bytes(svg().encode())
    png(192).save(OUT / "icon-192.png")
    png(512).save(OUT / "icon-512.png")
    # Maskable: full-bleed background, artwork inside the 80% safe zone.
    png(512, scale=0.78, rounded_bg=False).save(OUT / "icon-maskable-512.png")
    print(f"wrote icons to {OUT}")


if __name__ == "__main__":
    main()
