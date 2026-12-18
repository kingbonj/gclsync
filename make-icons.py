# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the bundled SVG variants without a runtime cache or graphics dependencies."""

from pathlib import Path
import re

from gclsync_app import themes

d = Path(__file__).parent / "gclsync_app" / "icons"
d.mkdir(exist_ok=True)
# The panel often has just 16–24 pixels. Use a single strong outline and
# a separate optical layout so the status badge and arrow stay apart.
cloud = "M6 18.25C3.24 18.25 1.25 16.22 1.25 13.6C1.25 11.55 2.55 9.84 4.34 9.1A7.4 7.4 0 0 1 18.8 7.36a5.56 5.56 0 0 1-1.57 10.89Z"
# Use the same four-colour mark in the welcome illustration, launcher and tray.
# The paths overlap slightly at each join to avoid hairline seams when scaled.
illustration = (d / "welcome.svg").read_text()
match = re.search(r'<g id="sync-arrow"[^>]*>.*?</g>', illustration, re.DOTALL)
if not match:
    raise ValueError("The welcome illustration must contain the sync-arrow group.")
arrow = match[0]
# Solid shapes keep the pause bars, cross-stroke and exclamation dot separate.
symbols = {
    "off": ("#647187", '<rect x="15" y="17" width="6" height="2" rx=".65"/>'),
    "ready": ("#209f6c", '<path d="M14.52 18.03l1.32-1.32 1.55 1.56 2.86-3.06 1.35 1.27-4.17 4.42Z"/>'),
    "busy": (
        "#377bff",
        '<path d="M21 14.63v3.5h-3.5l1.29-1.29a1.74 1.74 0 1 0 .85 2.12l1.53.49a3.35 3.35 0 1 1-1.18-3.83Z"/>',
    ),
    "error": ("#e1594c", '<path d="M17 14.7h2l-.19 4h-1.62Z"/><circle cx="18" cy="20.45" r="1"/>'),
    "waiting": ("#d08826", '<path d="M15.5 15.25h1.75v5.5H15.5zM18.75 15.25h1.75v5.5h-1.75z"/>'),
}
for name in ["gclsync", *symbols]:
    badge = ""
    cloud_shift, arrow_transform = "translate(0 1.5)", "translate(1.2 2.5) scale(.94)"
    if name != "gclsync":
        cloud_shift = "translate(0 0)"
        # The head sweeps a wider circle than the shaft. Leave a clear
        # margin above the badge and under the cloud at every angle.
        arrow_transform = (
            "translate(4.1 2.4) scale(.65)" if name == "busy" else "translate(1.65 2) scale(.8)"
        )
        color, shape = symbols[name]
        badge = (
            f'<circle cx="18" cy="18" r="5" stroke="#152238" stroke-width="1" fill="{color}"/>'
            f'<g fill="#fff">{shape}</g>'
        )
    markup = f'''<svg xmlns="http://www.w3.org/2000/svg" width="192" height="192" viewBox="0 0 24 24">
 <defs><linearGradient id="ice" x2="0" y2="1"><stop stop-color="#fff"/><stop offset="1" stop-color="#e6efff"/></linearGradient></defs>
 <path d="{cloud}" transform="{cloud_shift}" fill="url(#ice)" stroke="#6295e4" stroke-width="1.5" stroke-linejoin="round"/>
 <g transform="{arrow_transform}">{arrow}</g>{badge}
</svg>'''
    (d / (name + ".svg")).write_text(markup + "\n")


# The illustration and panel variants use the same palette.
# Substitute complete colour literals in one pass so replacements cannot cascade.
roles = {
    "base": "fff b6dfff adf4ce fff4c3 fff2c4 ffede7 152238",
    "selected": "e6efff dfebff",
    "accent": "2357a3 6295e4 4081ff 7b9bc4 83baff 86b8f8 377bff",
    "muted": "647187 465b78",
    "red": "e54e41 df5d5a e1594c",
    "green": "28a368 1b8b66 87d4b5 209f6c",
    "amber": "f7b729 e5a733 d08826",
    "blue": "3c82ee 3b72d7",
}
for theme in themes.NAMES:
    for dark in (False, True):
        colors = themes.artwork_palette(theme, dark)
        lookup = {literal: colors[role] for role, old in roles.items() for literal in old.split()}
        for name in ("gclsync", "welcome", *symbols):
            source = (d / f"{name}.svg").read_text()
            target = themes.tray_icon(theme, dark, name)
            target.parent.mkdir(exist_ok=True)
            svg = re.sub(r"#([0-9a-f]{3,6})\b", lambda m, lookup=lookup: lookup[m[1]], source)
            target.write_text(svg)
            if name == "busy":
                # The four arcs share centre (11,10). SVG's y axis points down.
                for index, path in enumerate(themes.busy_frames(theme, dark)[1:], 1):
                    angle = -360 * index / themes.BUSY_FRAMES
                    path.write_text(svg.replace(
                        'id="sync-arrow"', f'id="sync-arrow" transform="rotate({angle:g} 11 10)"'
                    ))
