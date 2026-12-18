# SPDX-License-Identifier: GPL-3.0-or-later
"""Window palettes and bundled icons. Looking up a tray icon requires no GTK or I/O."""

from pathlib import Path

HERE = Path(__file__).resolve().parent
NAMES = {"gruvbox": "Gruvbox", "srcery": "Srcery", "chromeos": "ChromeOS"}
STATES = ("off", "ready", "busy", "waiting", "error")
BUSY_FRAMES = 18
_ROLES = (
    "base side bar ink muted line control hover selected accent primary onprimary "
    "green amber red violet blue success error_text"
).split()

# Surfaces and type, controls and selection, then artwork and status text.
# Gruvbox uses medium contrast, fg1, faded accents on light and bright on dark.
# https://github.com/morhetz/gruvbox/blob/master/colors/gruvbox.vim
# Srcery is a dark scheme. Our light adaptation reverses its neutrals and
# uses the same upstream swatches. https://srcery.sh/resources/#guidelines
# Small text sometimes needs a different swatch from the matching pictogram.
_PALETTES = {
    ("gruvbox", False): (
        "fbf1c7 f9f5d7 f9f5d7 3c3836 504945 d5c4a1 "
        "ebdbb2 d5c4a1 f2e5bc af3a03 af3a03 fbf1c7 "
        "79740e b57614 9d0006 8f3f71 076678 427b58 9d0006"
    ),
    ("gruvbox", True): (
        "282828 1d2021 1d2021 ebdbb2 d5c4a1 504945 "
        "3c3836 504945 3c3836 fabd2f fabd2f 282828 "
        "b8bb26 fabd2f fb4934 d3869b 83a598 b8bb26 fe8019"
    ),
    ("srcery", False): (
        "fce8c3 fce8c3 fce8c3 121110 45433e 917e6b "
        "c5b088 917e6b c5b088 294229 1e5181 fce8c3 "
        "2e5c2e 433519 4f2321 e02c6d 1e5181 2e5c2e 4f2321"
    ),
    ("srcery", True): (
        "121110 1c1b19 1c1b19 fce8c3 c5b088 3b3935 "
        "312f2c 45433e 3b3935 2be4d0 2be4d0 121110 "
        "98bc37 fed06e f75341 ff5c8f 68a8e4 98bc37 f75341"
    ),
    ("chromeos", False): (
        "ffffff f0f4f9 f8fafd 1f1f1f 4a5669 dbe2ed "
        "e9eff7 dfe9f7 d3e3fd 0b57d0 0b57d0 ffffff "
        "11693c 8a4800 b3261e 7041a5 1b5eaf 11693c b3261e"
    ),
    ("chromeos", True): (
        "191e27 141922 161b23 edf2fb b2bfd2 303946 "
        "293344 35445b 233e63 a8caff a8c7fa 062e60 "
        "73dcb7 ffb77e ffaba4 d9a2ff 99bcff 73dcb7 ffaba4"
    ),
}


def _key(theme, dark):
    return (theme if isinstance(theme, str) and theme in NAMES else "chromeos", bool(dark))


def palette(theme, dark):
    colors = _PALETTES[_key(theme, dark)].split()
    return {role: "#" + color for role, color in zip(_ROLES, colors, strict=True)}


def artwork_palette(theme, dark):
    colors = palette(theme, dark)
    if _key(theme, dark) == ("srcery", False):
        # Keep normal red and teal distinct from dark yellow at panel size.
        # Both need bright white behind them, including the lower cloud stop.
        colors.update(red="#ef2f27", accent="#008080", selected=colors["base"])
    return colors


def tray_icon(theme, dark, state):
    theme, dark = _key(theme, dark)
    if state not in (*STATES, "gclsync", "welcome"):
        state = "off"
    variant = theme + ("-dark" if dark else "-light")
    return HERE / "icons" / variant / (state + ".svg")


def busy_frames(theme, dark):
    """XApp needs a separate, stable file name for each frame."""
    first = tray_icon(theme, dark, "busy")
    return (first, *(first.with_name(f"busy-{i:02}.svg") for i in range(1, BUSY_FRAMES)))


def stylesheet(theme, dark):
    theme, dark = _key(theme, dark)
    colors = palette(theme, dark)
    # ChromeOS uses tinted surfaces. Keep the other themes on their own
    # neutral ramps even when hovering, selecting files or showing errors.
    surfaces = {
        "divider": ("line", "mix(@gs_base,@gs_line,.68)"),
        "row_hover": ("control", "mix(@gs_base,@gs_control,.65)"),
        "table": ("bar", "mix(@gs_base,@gs_control,.45)"),
        "warning": ("bar", "mix(@gs_base,@gs_red,.11)"),
    }
    for hue in ("blue", "amber", "green", "red", "violet"):
        surfaces["tile_" + hue] = ("base", f"mix(@gs_base,@gs_{hue},.14)")
    for role, (neutral, tint) in surfaces.items():
        colors[role] = tint if theme == "chromeos" else colors[neutral]
    definitions = "".join(f"@define-color gs_{role} {color};\n" for role, color in colors.items())
    if theme == "chromeos":
        interaction = "background:mix(@gs_primary,@gs_onprimary,.07)"
    else:
        interaction = "box-shadow:inset 0 0 0 1px @gs_onprimary"
        # Some neutral ramps use the same fill for selection and hover.
        definitions += ".gs-window .filelist row:selected {box-shadow:inset 3px 0 @gs_accent;}\n"
    definitions += (
        ".gs-window button.primary:hover, .gs-settings button.suggested-action:hover "
        f"{{{interaction};}}\n"
    )
    # Keep each preview in its own palette, including while another tile is selected.
    previews = ["/* Palette previews */"]
    for name, night in _PALETTES:
        selector = ".gs-settings button.palette." + name + ("-dark" if night else "-light")
        colors = palette(name, night)
        previews.append(f"{selector} {{background:{colors['base']};}}")
        previews.append(f"{selector} label {{color:{colors['ink']};}}")
    return definitions.encode() + (HERE / "window.css").read_bytes() + "\n".join(previews).encode()


def _provider(app):
    from gi.repository import Gdk, GdkPixbuf, Gtk

    app = getattr(app, "owner", app)
    key = _key(getattr(app, "theme", "chromeos"), getattr(app, "dark", True))
    provider = getattr(app, "_gs_css", None)
    if provider is None or key != app._gs_palette:
        css = provider or Gtk.CssProvider()
        css.load_from_data(stylesheet(*key))
        if provider is None:
            Gtk.StyleContext.add_provider_for_screen(
                Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
            app._gs_css = css
        app._gs_palette = key
        path = str(tray_icon(*key, "gclsync"))
        Gtk.Window.set_default_icon_list(
            [
                GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
                for size in (16, 24, 32, 48, 64, 128)
            ]
        )
    return key


def style_dialog(app, dialog):
    """A settings dialog can be opened directly from the disconnected tray."""
    _provider(app)
    for name in ("gs-window", "gs-settings"):
        dialog.get_style_context().add_class(name)


def set_icon(image, path, size):
    """Let GTK load the vector at the current monitor scale, including after a move."""
    from gi.repository import Gio, Gtk

    icon = Gio.FileIcon.new(Gio.File.new_for_path(str(path)))
    image.set_from_gicon(icon, Gtk.IconSize.DIALOG)
    image.set_pixel_size(size)


def style_window(app, window):
    key = _provider(app)
    if getattr(window, "_gs_art", None) == key:
        return
    set_icon(window.logo, tray_icon(*key, "gclsync"), 34)
    # GtkImage loads this non-square SVG at its intrinsic size times the scale.
    window.illustration.set_from_file(str(tray_icon(*key, "welcome")))
    window._gs_art = key


def apply(app, theme, dark):
    """Switch in place on the GTK thread, retaining one application CSS provider."""
    owner = getattr(app, "owner", app)
    for session in getattr(owner, "sessions", (app,)):
        session.theme, session.dark = _key(theme, dark)
        if getattr(session, "win", None) is not None:
            style_window(session, session.win)
    if getattr(owner, "_gs_css", None) is not None:
        _provider(owner)
