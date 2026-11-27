#!/usr/bin/env python3
"""Draws the crate logo: an isometric crate of record sleeves in 8-bit pixel art, in the Sapphire theme's colours.
Needs no third-party packages.

    python make_icon.py             writes app.png (512 px), app.ico (16 to 256 px) and logo.png (the name plate)
    python make_icon.py --iconset   also writes app.iconset/ for macOS (then: iconutil -c icns app.iconset)

Every size is drawn on a pixel grid and enlarged by whole numbers only, so the pixels stay hard-edged at any size.
"""
import struct
import sys
import zlib
from pathlib import Path

# The Sapphire theme (see PALETTES["sapphire"] in crate_gui.py)
HEX = {
    "bg": "#020405", "surface": "#131425", "surface2": "#1d2045", "hover": "#272c5c", "border": "#242850",
    "text": "#eceeff", "muted": "#a3a9de", "accent": "#4450ce", "accent_hover": "#5663e0", "accent_press": "#3640a8",
    "violet": "#a96df6", "violet2": "#8d6ffc", "cyan": "#52c7f0",
}


def rgb(name):
    h = HEX[name].lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)


# one set of measurements per grid size (a 16 pixel icon cannot be a shrunk 32 pixel one: it is drawn on its own)
SHAPES = {
    32: dict(hw=12, hh=6, v=12, top=4, inner=0.80, period=5, gap=1, slats=(4, 8), corner=4, tile=True, shadow=1),
    16: dict(hw=8, hh=4, v=8, top=0, inner=0.74, period=4, gap=1, slats=(3,), corner=0, tile=False, shadow=0),
}
SLEEVES = ("violet", "cyan", "text")


def crate(n):
    """An n x n grid (rows of RGBA tuples or None): a tile holding an isometric crate seen from above, with record
    sleeves standing in it."""
    s = SHAPES[n]
    hw, hh, v, top, cx = s["hw"], s["hh"], s["v"], s["top"], n / 2
    cy_top = top + hh                       # centre of the top face
    front = top + 2 * hh                    # where the two front edges meet

    def face(px, py):
        """Which face of the crate a point is on: 'top', 'left', 'right' or None."""
        if abs(px - cx) / hw + abs(py - cy_top) / hh <= 1:
            return "top"
        if cx - hw <= px < cx:
            y0 = front + (px - cx) * hh / hw
            return "left" if y0 <= py <= y0 + v else None
        if cx <= px <= cx + hw:
            y0 = front - (px - cx) * hh / hw
            return "right" if y0 <= py <= y0 + v else None
        return None

    def inside(x, y):
        return face(x + 0.5, y + 0.5) is not None

    grid = [[None] * n for _ in range(n)]
    c = s["corner"]
    for y in range(n if s["tile"] else 0):               # 1. the tile: stepped corners, a lit top and left edge
        for x in range(n):
            dx, dy = min(x, n - 1 - x), min(y, n - 1 - y)
            if dx + dy < c - 1 and dx < c and dy < c:
                continue
            col = "surface"
            if x in (0, n - 1) or y in (0, n - 1):
                col = "border"
            elif (x == 1 or y == 1) and x < n - 2 and y < n - 2:
                col = "surface2"
            grid[y][x] = rgb(col)
    sh = s["shadow"]
    for y in range(n):                                   # 2. a hard shadow under the crate
        for x in range(n):
            if grid[y][x] is not None and not inside(x, y) and any(inside(x, y - d) for d in range(1, sh + 1)):
                grid[y][x] = rgb("bg")
    inner = s["inner"]
    for y in range(n):                                   # 3. the crate
        for x in range(n):
            px, py = x + 0.5, y + 0.5
            f = face(px, py)
            if f is None:
                continue
            if not all(inside(x + dx, y + dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))):
                grid[y][x] = rgb("bg")                   # a one pixel outline round the whole crate
            elif f in ("left", "right"):
                y_top = front + ((px - cx) if f == "left" else -(px - cx)) * hh / hw
                base = "accent" if f == "left" else "accent_press"
                grid[y][x] = rgb("border" if int(py - y_top) in s["slats"] else base)   # planks with dark gaps
                if abs(px - cx) < 1.01:
                    grid[y][x] = rgb("accent_hover" if f == "left" else "accent")       # the front corner catches light
            else:
                q = abs((px - cx) / hw) + abs((py - cy_top) / hh)
                if q <= inner:                           # looking down into the crate at the sleeves
                    k = (px - cx) + 2 * (py - cy_top) + hw * inner + 0.5
                    band, pos = int(k // s["period"]), k % s["period"]
                    grid[y][x] = rgb(SLEEVES[band % len(SLEEVES)]) if pos < s["period"] - s["gap"] else rgb("bg")
                else:
                    grid[y][x] = rgb("muted" if q > 0.84 else "accent_hover")          # the rim, lit from above
    return grid


GLYPHS = {
    "C": (".###.", "#...#", "#....", "#....", "#....", "#...#", ".###."),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "A": (".###.", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "U": ("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
}


GLYPHS.update({                                    # lowercase letters, for the name "crate"
    "c": ["     ", "     ", " ### ", "#   #", "#    ", "#   #", " ### "],
    "r": ["     ", "     ", "# ## ", "##  #", "#    ", "#    ", "#    "],
    "a": ["     ", "     ", " ### ", "    #", " ####", "#   #", " ####"],
    "t": [" #   ", " #   ", "#### ", " #   ", " #   ", " #  #", "  ## "],
    "e": ["     ", "     ", " ### ", "#   #", "#####", "#    ", " ####"],
    ".": ["  ", "  ", "  ", "  ", "  ", "  ", "##"],
})


def lettering(words):
    """A grid with the words in 5x7 pixel capitals, each in a colour, with a one pixel drop shadow.
    words = [(text, colour name), ...]"""
    width = sum(len(GLYPHS[ch][0]) + 1 for t, _ in words for ch in t) + 4 * (len(words) - 1)
    grid = [[None] * (width + 1) for _ in range(8)]
    x0 = 0
    for text, colour in words:
        for ch in text:
            for gy, row in enumerate(GLYPHS[ch]):
                for gx, c in enumerate(row):
                    if c == "#":
                        grid[gy + 1][x0 + gx + 1] = rgb("accent_press")      # the shadow, then the letter on top
            for gy, row in enumerate(GLYPHS[ch]):
                for gx, c in enumerate(row):
                    if c == "#":
                        grid[gy][x0 + gx] = rgb(colour)
            x0 += len(GLYPHS[ch][0]) + 1
        x0 += 4
    return grid


def paste(dst, src, x, y):
    for sy, row in enumerate(src):
        for sx, c in enumerate(row):
            if c is not None and 0 <= y + sy < len(dst) and 0 <= x + sx < len(dst[0]):
                dst[y + sy][x + sx] = c


def scaled(grid, k):
    """Enlarge by a whole number: every pixel becomes a k x k block, so the edges stay hard."""
    out = []
    for row in grid:
        out += [[c for c in row for _ in range(k)]] * k
    return out


def name_plate():
    """The logo with its name on a dark plate: the crate, then the name, crate, in 8-bit letters."""
    icon = scaled(crate(32), 4)                                                    # 128 x 128
    text = scaled(lettering([("crate.", "text")]), 7)
    pad, gap = 28, 28
    w, h = pad + len(icon[0]) + gap + len(text[0]) + pad, len(icon) + 40
    plate = [[None] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            dx, dy = min(x, w - 1 - x), min(y, h - 1 - y)
            if dx + dy < 11 and dx < 12 and dy < 12:
                continue
            plate[y][x] = rgb("border" if min(dx, dy) < 4 else "bg")
    paste(plate, icon, pad, 20)
    paste(plate, text, pad + len(icon[0]) + gap, (h - len(text)) // 2)
    return plate


def png_bytes(grid):
    h, w = len(grid), len(grid[0])
    raw = b"".join(b"\x00" + b"".join(bytes(c) if c is not None else b"\x00\x00\x00\x00" for c in row) for row in grid)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def ico_bytes(images):
    """A Windows .ico holding PNG images: [(size, png_bytes), ...]."""
    head = struct.pack("<HHH", 0, 1, len(images))
    entries, blobs, offset = b"", b"", 6 + 16 * len(images)
    for size, data in images:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        blobs += data
        offset += len(data)
    return head + entries + blobs


def icon_png(size):
    """The logo at an exact size: drawn on a 16 pixel grid for 16 and 48, on a 32 pixel grid for the rest."""
    base = 16 if size in (16, 48) else 32
    return png_bytes(scaled(crate(base), size // base))


def main():
    here = Path(__file__).resolve().parent
    (here / "app.ico").write_bytes(ico_bytes([(s, icon_png(s)) for s in (16, 32, 48, 64, 128, 256)]))
    (here / "app.png").write_bytes(icon_png(512))
    (here / "logo.png").write_bytes(png_bytes(name_plate()))
    if "--iconset" in sys.argv:
        d = here / "app.iconset"
        d.mkdir(exist_ok=True)
        for base in (16, 32, 128, 256, 512):
            (d / f"icon_{base}x{base}.png").write_bytes(icon_png(base))
            (d / f"icon_{base}x{base}@2x.png").write_bytes(icon_png(base * 2))
    print("Wrote app.png, app.ico and logo.png" + (" and app.iconset/" if "--iconset" in sys.argv else ""))


if __name__ == "__main__":
    main()
