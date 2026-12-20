#!/usr/bin/env python3
"""Render the saved CLI transcripts in docs/data/cli/*.txt as terminal screenshots.

Usage:  python tools/make_cli_images.py docs/data/cli docs/images

Needs Pillow (pip install pillow) and a Consolas font (falls back to any
monospace font found on the system).
"""
import pathlib
import sys

from PIL import Image, ImageDraw, ImageFont

BG = "#0d1117"
BAR = "#161b22"
BORDER = "#30363d"
FG = "#c9d1d9"
BRIGHT = "#e6edf3"
GREEN = "#3fb950"
AMBER = "#d29922"
BLUE = "#79c0ff"
PINK = "#ff7b72"
DIM = "#8b949e"

FONT_CANDIDATES = [
    (r"C:/Windows/Fonts/consola.ttf", r"C:/Windows/Fonts/consolab.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"),
    ("/System/Library/Fonts/Menlo.ttc", "/System/Library/Fonts/Menlo.ttc"),
]


def fonts(size):
    for reg, bold in FONT_CANDIDATES:
        if pathlib.Path(reg).exists():
            return ImageFont.truetype(reg, size), ImageFont.truetype(bold, size)
    return ImageFont.load_default(), ImageFont.load_default()


def colour_for(tok, line):
    low = tok.lower()
    if low.startswith("warning"):
        return AMBER
    if low in ("ok", "pass"):
        return GREEN
    if tok in ("OK", "PASS"):
        return GREEN
    if low in ("warnings",):
        return AMBER
    if low in ("fail", "traceback"):
        return PINK
    if low in ("·", "—"):
        return DIM
    if line.lstrip().startswith("B0") or line.lstrip().startswith("M0"):
        return BLUE if tok[:1] in "BM" and tok[1:5].isdigit() else FG
    if tok.startswith("fh-fold") and line.startswith("$"):
        return BRIGHT
    return FG


def wrap(line, width=118):
    if len(line) <= width:
        return [line]
    out, cur = [], line
    while len(cur) > width:
        cut = cur.rfind(' ', 60, width)
        if cut < 0:
            cut = width
        out.append(cur[:cut])
        cur = '      ' + cur[cut:].lstrip()
    out.append(cur)
    return out


def render(text, out_path, title, size=16, pad=20, max_width=None, min_width=780):
    reg, bold = fonts(size)
    lines = []
    for raw in text.rstrip().split(chr(10)):
        lines.extend(wrap(raw))
    line_h = int(size * 1.55)
    bar_h = 38
    space = reg.getlength(" ")
    widths = [sum(space if not tok else (bold if line.startswith("$") else reg).getlength(tok)
                  for tok in _tokens(line)) for line in lines]
    text_w = int(max(widths)) + pad * 2
    if max_width and text_w > max_width:
        text_w = max_width
    if text_w < min_width:
        text_w = min_width
    img = Image.new("RGB", (text_w, bar_h + pad * 2 + line_h * len(lines)), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, text_w, bar_h], fill=BAR)
    d.line([0, bar_h, text_w, bar_h], fill=BORDER)
    for i, c in enumerate(("#ff5f56", "#ffbd2e", "#27c93f")):
        d.ellipse([16 + i * 22, 13, 28 + i * 22, 25], fill=c)
    small, _ = fonts(13)
    tw = small.getlength(title)
    d.text(((text_w - tw) / 2, 11), title, font=small, fill=DIM)

    y = bar_h + pad
    for line, w in zip(lines, widths):
        x = pad
        tokens = _tokens(line)
        prompt = line.startswith("$ ")
        first = True
        for tok in tokens:
            if not tok:
                x += space
                continue
            f = bold if (prompt and first) else (bold if tok in ("OK", "PASS", "ok") else reg)
            col = PINK if (prompt and first) else colour_for(tok, line)
            d.text((x, y), tok, font=f, fill=col)
            x += f.getlength(tok)
            first = False
        y += line_h
    img.save(out_path)
    return img.size


def _tokens(line):
    out, cur, gap = [], "", True
    for ch in line:
        if ch == " ":
            if not gap:
                out.append(cur)
                cur = ""
                gap = True
            out.append("")
        else:
            cur += ch
            gap = False
    if cur:
        out.append(cur)
    return out


def main(argv):
    src, out = pathlib.Path(argv[1]), pathlib.Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    titles = {
        "status": "fh-fold status — this session",
        "verify": "fh-fold verify — every fold block checked",
        "selftest": "fh-fold selftest — integration with FreeHand",
        "find": "fh-fold find — search the folded-away text",
    }
    for name in ("status", "verify", "selftest"):
        p = src / (name + ".txt")
        if not p.exists():
            continue
        size = render(p.read_text(encoding="utf-8"), out / ("cli-%s.png" % name), titles[name])
        print("wrote", out / ("cli-%s.png" % name), size)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
