"""Writes one local SVG placeholder per demo product (no external images needed)."""
import os
import re

HUES = {"Electronics": 215, "Computer Accessories": 190, "Home & Kitchen": 160,
        "Fashion": 275, "Bags & Accessories": 25, "Books & Stationery": 340}
ICONS = {
    "Electronics": '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
    "Computer Accessories": '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/>',
    "Home & Kitchen": '<path d="M3 11l9-8 9 8M5 10v10h14V10"/>',
    "Fashion": '<path d="M8 3l-5 4 3 3 2-1v12h8V9l2 1 3-3-5-4a4 4 0 0 1-8 0z"/>',
    "Bags & Accessories": '<path d="M5 8h14l-1 12H6zM9 8V6a3 3 0 0 1 6 0v2"/>',
    "Books & Stationery": '<path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2zM4 19V5"/>',
}


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def svg(name, category):
    h = HUES[category]
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 320" role="img" aria-label="{name} (placeholder illustration)">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="hsl({h},80%,94%)"/><stop offset="1" stop-color="hsl({h},70%,82%)"/></linearGradient></defs>
<rect width="400" height="320" fill="url(#g)"/>
<g transform="translate(140 70) scale(5)" fill="none" stroke="hsl({h},65%,38%)" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round">{ICONS[category]}</g>
<text x="200" y="275" text-anchor="middle" font-family="Arial, sans-serif" font-size="20" font-weight="700" fill="hsl({h},60%,25%)">{name.replace("&", "&amp;")}</text>
</svg>'''


def generate(products, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    for _s, name, _d, cat, _p, _st in products:
        with open(os.path.join(out_dir, slug(name) + ".svg"), "w", encoding="utf-8") as fh:
            fh.write(svg(name, cat))
