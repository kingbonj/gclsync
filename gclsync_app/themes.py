# SPDX-License-Identifier: GPL-3.0-or-later
"""Window palettes and bundled icons. Looking up a tray icon requires no GTK or I/O."""

from pathlib import Path

HERE = Path(__file__).resolve().parent
NAMES = {"gruvbox": "Gruvbox", "srcery": "Srcery", "chromeos": "ChromeOS"}
STATES = ("off", "ready", "busy", "waiting", "error")
_ROLES = (
    "base side bar ink muted line control hover selected accent primary onprimary "
    "green amber red violet blue"
).split()

# The first row contains the surfaces and type, the second the controls and
# selection, and the third the file and status colours. Srcery Light is a
# paper-toned adaptation of the dark palette.
_PALETTES = {
    ("gruvbox", False): (
        "fbf1c7 f2e5bc f9f5d7 3c3836 564e46 d5c4a1 "
        "ebdbb2 e2ce9f e9d3a7 913607 af3a03 fff8df "
        "386042 875309 9d0006 8f3f71 076678"
    ),
    ("gruvbox", True): (
        "282828 1d2021 232323 fbf1c7 d5c4a1 504945 "
        "3c3836 504945 533b26 fabd2f fabd2f 282828 "
        "b8bb26 fe9b4d ff8a76 e09ab0 8fc6bf"
    ),
    ("srcery", False): (
        "fff7e8 faebd1 fff3db 25231f 584f43 dfccaa "
        "efe2c8 e5d4b5 c6eae0 005d5a 00635f fffcf4 "
        "2e5c2e 8e4200 a52824 99224e 1e5181"
    ),
    ("srcery", True): (
        "1c1b19 121110 191816 fce8c3 c5b088 3b3935 "
        "312f2c 45433e 153e3c 2be4d0 2be4d0 121110 "
        "98bc37 fed06e ff8271 ff79a4 78b9f2"
    ),
    ("chromeos", False): (
        "ffffff f0f4f9 f8fafd 1f1f1f 4a5669 dbe2ed "
        "e9eff7 dfe9f7 d3e3fd 0b57d0 0b57d0 ffffff "
        "11693c 8a4800 b3261e 7041a5 1b5eaf"
    ),
    ("chromeos", True): (
        "191e27 141922 161b23 edf2fb b2bfd2 303946 "
        "293344 35445b 233e63 a8caff a8c7fa 062e60 "
        "73dcb7 ffb77e ffaba4 d9a2ff 99bcff"
    ),
}


def _key(theme, dark):
    return (theme if isinstance(theme, str) and theme in NAMES else "chromeos", bool(dark))


def palette(theme, dark):
    colors = _PALETTES[_key(theme, dark)].split()
    return {role: "#" + color for role, color in zip(_ROLES, colors, strict=True)}


def tray_icon(theme, dark, state):
    theme, dark = _key(theme, dark)
    if state not in (*STATES, "gclsync", "welcome"):
        state = "off"
    variant = theme + ("-dark" if dark else "-light")
    return HERE / "icons" / variant / (state + ".svg")


def stylesheet(theme, dark):
    definitions = "".join(
        f"@define-color gs_{role} {color};\n" for role, color in palette(theme, dark).items()
    )
    # Keep each preview in its own palette, including while another tile is selected.
    previews = []
    for name, night in _PALETTES:
        selector = ".gs-settings button.palette." + name + ("-dark" if night else "-light")
        colors = palette(name, night)
        previews.append(f"{selector} {{background:{colors['base']};}}")
        previews.append(f"{selector} label {{color:{colors['ink']};}}")
    return definitions.encode() + (HERE / "window.css").read_bytes() + "\n".join(previews).encode()


def _provider(app):
    from gi.repository import Gdk, GdkPixbuf, Gtk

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
    app.theme, app.dark = _key(theme, dark)
    if getattr(app, "win", None) is not None:
        style_window(app, app.win)
    elif getattr(app, "_gs_css", None) is not None:
        _provider(app)
