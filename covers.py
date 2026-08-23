"""Generated cover art for books Google has no image for.

Roughly a fifth of Google Books volumes have no cover. Rendering the same grey
"No cover" tile for all of them makes a results page look broken, so instead we
draw a typographic cover: one of six palettes, one of six background motifs,
and the book's own title and author set into it.

The palette and motif are picked from a CRC of the volume id, so a given book
always gets the same cover (stable across page loads and cache hits) while
neighbours on a page almost always differ.

Output is an inline `data:` URI - no extra HTTP request, nothing to store on
disk, and it cannot 404.
"""
import re
import zlib
from urllib.parse import quote

# (background, panel, accent, ink) - each reads correctly in light and dark UI
# because the tile carries its own background.
PALETTES = [
    ("#2b3a52", "#22304594", "#e8b04b", "#f2f4f8"),  # midnight / gold
    ("#7c2f2a", "#61211d94", "#f0c9a0", "#fdf1e7"),  # oxblood / sand
    ("#1f4038", "#16302a94", "#8fd0a8", "#eef7f1"),  # forest / mint
    ("#4a2c5a", "#38204594", "#d9a8e8", "#f8f0fb"),  # aubergine / lilac
    ("#8a5a1f", "#6b451694", "#f5d99b", "#fdf6e8"),  # amber / cream
    ("#1e3d54", "#16303f94", "#7fc4d9", "#eef6fa"),  # teal / ice
]

MOTIF_COUNT = 6
_SPLIT = re.compile(r"\s+")


def _esc(text):
    """XML-escape. Titles regularly contain & and quotes."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _wrap(text, width=15, max_lines=4):
    """SVG has no automatic wrapping, so break the title into short lines."""
    words = [w for w in _SPLIT.split((text or "").strip()) if w]
    if not words:
        return ["Untitled"]

    lines, current = [], ""
    for word in words:
        candidate = (current + " " + word).strip()
        if len(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        # A single word longer than the line: hard-split it.
        while len(word) > width:
            lines.append(word[: width - 1] + "-")
            word = word[width - 1 :]
        current = word
        if len(lines) >= max_lines:
            break

    if current and len(lines) < max_lines:
        lines.append(current)

    if len(lines) > max_lines:
        lines = lines[:max_lines]
    # Signal truncation if we dropped anything.
    joined = " ".join(lines)
    if len(joined) < len(" ".join(words)):
        last = lines[-1]
        lines[-1] = (last[:width - 1].rstrip(" ,;:") + "…") if len(last) >= width - 1 else last + "…"
    return lines


def _motif(index, accent):
    """A distinct decorative background per index, so covers differ by shape
    as well as by colour."""
    a = accent
    if index == 0:      # concentric arcs, bottom-left
        return (
            f'<circle cx="0" cy="450" r="150" fill="none" stroke="{a}" stroke-width="2" opacity=".35"/>'
            f'<circle cx="0" cy="450" r="210" fill="none" stroke="{a}" stroke-width="2" opacity=".22"/>'
            f'<circle cx="0" cy="450" r="270" fill="none" stroke="{a}" stroke-width="2" opacity=".12"/>'
        )
    if index == 1:      # diagonal rule lines
        return "".join(
            f'<line x1="{-40 + i * 46}" y1="450" x2="{130 + i * 46}" y2="0" '
            f'stroke="{a}" stroke-width="2" opacity=".16"/>'
            for i in range(8)
        )
    if index == 2:      # dot grid
        return "".join(
            f'<circle cx="{28 + c * 34}" cy="{300 + r * 34}" r="3" fill="{a}" opacity=".3"/>'
            for r in range(5) for c in range(8)
        )
    if index == 3:      # stacked horizontal bars
        return "".join(
            f'<rect x="0" y="{330 + i * 24}" width="{300 - i * 38}" height="8" '
            f'fill="{a}" opacity="{.30 - i * .045:.2f}"/>'
            for i in range(5)
        )
    if index == 4:      # single large ring, top-right
        return (
            f'<circle cx="252" cy="70" r="66" fill="none" stroke="{a}" stroke-width="3" opacity=".33"/>'
            f'<circle cx="252" cy="70" r="26" fill="{a}" opacity=".18"/>'
        )
    # index 5: chevrons
    return "".join(
        f'<path d="M0 {360 + i * 30} L150 {330 + i * 30} L300 {360 + i * 30}" '
        f'fill="none" stroke="{a}" stroke-width="2" opacity=".2"/>'
        for i in range(4)
    )


def cover_svg(title, authors="", seed=""):
    """Return the raw SVG markup for a generated cover (300x450)."""
    key = zlib.crc32((seed or title or "x").encode("utf-8"))
    bg, panel, accent, ink = PALETTES[key % len(PALETTES)]
    motif = _motif((key // 7) % MOTIF_COUNT, accent)

    lines = _wrap(title, width=15, max_lines=4)
    # Vertically centre the title block in the upper two-thirds.
    line_h = 30
    start_y = 200 - (len(lines) - 1) * line_h // 2
    title_tspans = "".join(
        f'<tspan x="150" y="{start_y + i * line_h}">{_esc(t)}</tspan>'
        for i, t in enumerate(lines)
    )

    author = (authors or "").split(",")[0].strip()
    if len(author) > 26:
        author = author[:25].rstrip(" ,") + "…"

    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 450" '
        'width="300" height="450" role="img" '
        f'aria-label="{_esc(title)}">'
        f'<rect width="300" height="450" fill="{bg}"/>'
        f"{motif}"
        f'<rect x="14" y="14" width="272" height="422" fill="{panel}" '
        f'stroke="{accent}" stroke-opacity=".45" stroke-width="1.5"/>'
        f'<rect x="14" y="14" width="6" height="422" fill="{accent}" opacity=".8"/>'
        '<text text-anchor="middle" font-family="Georgia,serif" font-size="25" '
        f'font-weight="600" fill="{ink}">{title_tspans}</text>'
        + (
            '<text x="150" y="330" text-anchor="middle" '
            'font-family="Helvetica,Arial,sans-serif" font-size="14" '
            f'fill="{accent}">{_esc(author)}</text>'
            if author else ""
        )
        + '<text x="150" y="410" text-anchor="middle" '
        'font-family="Helvetica,Arial,sans-serif" font-size="10" '
        f'letter-spacing="1.5" fill="{ink}" opacity=".45">NO COVER ART</text>'
        "</svg>"
    )


def cover_data_uri(title, authors="", seed=""):
    """The SVG as an inline data: URI, ready for an <img src>."""
    svg = cover_svg(title, authors, seed)
    return "data:image/svg+xml;charset=utf-8," + quote(svg, safe="")
