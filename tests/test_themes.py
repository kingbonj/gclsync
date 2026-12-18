# SPDX-License-Identifier: GPL-3.0-or-later
import os
import re
from types import SimpleNamespace
import unittest
from xml.etree import ElementTree

from gclsync_app import themes

VARIANTS = [(name, dark) for name in themes.NAMES for dark in (False, True)]

# Independent, offline snapshots of the original projects' colour tables.
# https://github.com/morhetz/gruvbox/blob/master/colors/gruvbox.vim
# https://github.com/srcery-colors/srcery-palette/blob/main/palette.json
SWATCHES = {
    "gruvbox": (
        "1d2021 282828 32302f 3c3836 504945 665c54 7c6f64 928374 "
        "f9f5d7 fbf1c7 f2e5bc ebdbb2 d5c4a1 bdae93 a89984 "
        "fb4934 b8bb26 fabd2f 83a598 d3869b 8ec07c fe8019 "
        "cc241d 98971a d79921 458588 b16286 689d6a d65d0e "
        "9d0006 79740e b57614 076678 8f3f71 427b58 af3a03"
    ),
    "srcery": (
        "121110 ef2f27 519f50 fbb829 2c78bf e02c6d 0aaeb3 c5b088 "
        "917e6b f75341 98bc37 fed06e 68a8e4 ff5c8f 2be4d0 fce8c3 "
        "294229 4f2321 1e5181 433519 2e5c2e ff5f00 ff8700 008080 "
        "1c1b19 262522 312f2c 3b3935 45433e 504d47 0e0d0c"
    ),
}


def luminance(color):
    def linear(value):
        v = value / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = map(linear, bytes.fromhex(color[1:]))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


class ThemeTests(unittest.TestCase):
    def test_palette_roles_and_text_contrast(self):
        self.assertEqual(len(VARIANTS), 6)
        for variant in VARIANTS:
            colors = themes.palette(*variant)
            css = themes.stylesheet(*variant).decode()
            defined = set(re.findall(r"@define-color gs_(\w+)", css))
            self.assertEqual(set(re.findall(r"@gs_(\w+)", css)), defined)
            self.assertTrue(set(colors) <= defined)
            for role, surfaces in {
                "ink": ["base", "side", "bar", "selected", "control", "hover"],
                "muted": ["base", "side", "selected", "bar", "control"],
                "accent": ["base", "selected"],
                "onprimary": ["primary"],
                "success": ["bar"],
                "error_text": ["base"],
                "red": ["bar"],
            }.items():
                for surface in surfaces:
                    with self.subTest(variant=variant, foreground=role, background=surface):
                        self.assertGreaterEqual(contrast(colors[role], colors[surface]), 4.5)

    def test_upstream_swatches_in_styles_and_bundled_artwork(self):
        for name, swatches in SWATCHES.items():
            allowed = {"#" + c for c in swatches.split()}
            for dark in (False, True):
                with self.subTest(theme=name, dark=dark):
                    colors = themes.palette(name, dark)
                    css = themes.stylesheet(name, dark).decode()
                    # Settings deliberately shows the other five palettes too.
                    css, previews = css.split("/* Palette previews */", 1)
                    self.assertNotIn("mix(", css)
                    for theme, night in VARIANTS:
                        preview = themes.palette(theme, night)
                        tile = ".palette." + theme + ("-dark" if night else "-light")
                        self.assertIn(tile + " {background:" + preview["base"] + ";}", previews)
                        self.assertIn(tile + " label {color:" + preview["ink"] + ";}", previews)
                    used = set(colors.values()) | set(re.findall(r"#[\da-fA-F]+", css))
                    for state in (*themes.STATES, "gclsync", "welcome"):
                        svg = themes.tray_icon(name, dark, state).read_text()
                        used.update(re.findall(r"#[\da-fA-F]+\b", svg))
                    self.assertEqual(used - allowed, set())

    def test_upstream_light_and_dark_roles(self):
        for variant, expected in {
            ("gruvbox", False): "fbf1c7 3c3836 9d0006 79740e b57614 076678 8f3f71",
            ("gruvbox", True): "282828 ebdbb2 fb4934 b8bb26 fabd2f 83a598 d3869b",
            ("srcery", False): "fce8c3 121110 4f2321 2e5c2e 433519 1e5181 e02c6d",
            ("srcery", True): "121110 fce8c3 f75341 98bc37 fed06e 68a8e4 ff5c8f",
        }.items():
            colors = themes.palette(*variant)
            roles = "base ink red green amber blue violet".split()
            self.assertEqual([colors[k] for k in roles], ["#" + c for c in expected.split()])

    def test_arrow_outline_and_badge_contrast(self):
        for name in SWATCHES:
            for dark in (False, True):
                for state in ("gclsync", *themes.STATES):
                    path = themes.tray_icon(name, dark, state)
                    with self.subTest(path=path):
                        svg = ElementTree.parse(path).getroot()
                        stops = [s.get("stop-color") for s in svg.findall(".//{*}stop")]
                        self.assertEqual(len(stops), 2)
                        arrow = svg.find(".//*[@id='sync-arrow']")
                        strokes = [part.get("stroke") for part in arrow[:4]]
                        strokes.append(svg.find("{*}path").get("stroke"))
                        for color in strokes:
                            for stop in stops:
                                self.assertGreaterEqual(contrast(color, stop), 3)
                        if state != "gclsync":
                            badge = svg.find("{*}circle").get("fill")
                            self.assertGreaterEqual(contrast(badge, svg[-1].get("fill")), 3)

    def test_all_icons_are_distinct_bundled_and_self_contained(self):
        seen = set()
        for variant in VARIANTS:
            for state in (*themes.STATES, "gclsync", "welcome"):
                path = themes.tray_icon(*variant, state)
                svg = path.read_bytes()
                self.assertTrue(ElementTree.fromstring(svg).tag.endswith("}svg"))
                self.assertNotIn(b"href", svg)
                self.assertNotIn(svg, seen)
                seen.add(svg)

    def test_launcher_tray_and_welcome_share_one_four_colour_arrow(self):
        icons = themes.HERE / "icons"
        paths = sorted(icons.rglob("*.svg"))
        self.assertEqual(len(paths), 49 + len(VARIANTS) * (themes.BUSY_FRAMES - 1))
        master = None
        for path in paths:
            with self.subTest(path=path):
                svg = ElementTree.parse(path)
                arrows = svg.findall(".//*[@id='sync-arrow']")
                self.assertEqual(len(arrows), 1)
                arrow = arrows[0]
                # Four continuous arcs and a solid arrowhead, independent of the badge.
                geometry = [part.get("d") for part in arrow]
                self.assertEqual(len(geometry), 5)
                if master is None:
                    master = geometry
                self.assertEqual(geometry, master)
                if path.parent == icons:
                    colors = ["#3c82ee", "#28a368", "#f7b729", "#e54e41"]
                else:
                    theme, mode = path.parent.name.rsplit("-", 1)
                    palette = themes.artwork_palette(theme, mode == "dark")
                    colors = [palette[k] for k in ("blue", "green", "amber", "red")]
                self.assertEqual([part.get("stroke") for part in arrow[:4]], colors)
                self.assertEqual(arrow[4].get("fill"), colors[0])

    def test_busy_cycle_rotates_only_the_arrow_anticlockwise(self):
        for variant in VARIANTS:
            paths = themes.busy_frames(*variant)
            self.assertEqual(paths[0], themes.tray_icon(*variant, "busy"))
            self.assertEqual(len(set(paths)), themes.BUSY_FRAMES)
            first = ElementTree.parse(paths[0]).getroot()
            for index, path in enumerate(paths[1:], 1):
                with self.subTest(path=path):
                    frame = ElementTree.parse(path).getroot()
                    arrow = frame.find(".//*[@id='sync-arrow']")
                    angle = -360 * index / len(paths)
                    self.assertEqual(arrow.attrib.pop("transform"), f"rotate({angle:g} 11 10)")
                    self.assertEqual(ElementTree.tostring(frame), ElementTree.tostring(first))

    def test_invalid_settings_cannot_select_arbitrary_files(self):
        app = SimpleNamespace(win=None)
        themes.apply(app, "../../folder", False)
        self.assertEqual((app.theme, app.dark), ("chromeos", False))
        self.assertFalse(hasattr(app, "_gs_css"))
        self.assertEqual(
            themes.tray_icon("bogus", False, "/etc/passwd"), themes.tray_icon("chromeos", False, "off")
        )

    @unittest.skipUnless(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs a GTK display"
    )
    def test_runtime_switch_reuses_one_gtk_provider(self):
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            from gi.repository import Gtk, Gdk
        except (ImportError, ValueError):
            self.skipTest("requires GTK 3")
        if not Gtk.init_check()[0]:
            self.skipTest("GTK cannot open this display")
        app = SimpleNamespace(win=None)
        dialog = Gtk.Dialog()
        self.addCleanup(dialog.destroy)
        themes.style_dialog(app, dialog)
        self.assertTrue(dialog.get_style_context().has_class("gs-settings"))
        provider = app._gs_css
        self.addCleanup(Gtk.StyleContext.remove_provider_for_screen, Gdk.Screen.get_default(), provider)
        app.win = SimpleNamespace(logo=Gtk.Image(), illustration=Gtk.Image())
        for variant in VARIANTS * 2:
            themes.apply(app, *variant)
            self.assertIs(app._gs_css, provider)
            self.assertEqual(app._gs_palette, variant)
            self.assertEqual(app.win.logo.get_pixel_size(), 34)
            logo, _ = app.win.logo.get_gicon()
            self.assertEqual(logo.get_file().get_path(), str(themes.tray_icon(*variant, "gclsync")))
            self.assertEqual(
                app.win.illustration.get_property("file"), str(themes.tray_icon(*variant, "welcome"))
            )
            defined, color = dialog.get_style_context().lookup_color("gs_primary")
            self.assertTrue(defined)
            expected = Gdk.RGBA()
            expected.parse(themes.palette(*variant)["primary"])
            self.assertEqual(color.to_string(), expected.to_string())

    def test_native_icon_sizes_and_badge_clearance(self):
        try:
            import gi

            gi.require_version("GdkPixbuf", "2.0")
            from gi.repository import GdkPixbuf
        except (ImportError, ValueError):
            self.skipTest("requires GdkPixbuf with SVG support")

        for variant in VARIANTS:
            paths = [themes.tray_icon(*variant, name) for name in ("gclsync", *themes.STATES)]
            paths.extend(themes.busy_frames(*variant)[1:])
            for size in (16, 20, 22, 24, 28, 32, 36, 40, 44, 48, 56, 64, 96, 128):
                seen = set()
                for path in paths:
                    with self.subTest(path=path, size=size):
                        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True)
                        self.assertEqual((pixbuf.get_width(), pixbuf.get_height()), (size, size))
                        self.assertTrue(pixbuf.get_has_alpha())
                        pixels = pixbuf.get_pixels()
                        self.assertNotIn(pixels, seen)
                        seen.add(pixels)
                        stride = pixbuf.get_rowstride()
                        self.assertTrue(any(pixels[3::4]))
                        if size >= 64:
                            # Every edge must be clear when the vector margin is at least one pixel.
                            self.assertFalse(any(pixels[3:stride:4] + pixels[-stride + 3 :: 4]))
                            self.assertFalse(any(pixels[3::stride] + pixels[stride - 1 :: stride]))

    @unittest.skipUnless(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs a GTK display"
    )
    def test_native_gtk_render_matches_svg_at_monitor_scale(self):
        try:
            import gi
            import cairo

            gi.require_version("Gtk", "3.0")
            from gi.repository import Gtk, Gdk, GdkPixbuf
        except (ImportError, ValueError):
            self.skipTest("requires GTK 3 and pycairo")
        if not Gtk.init_check()[0]:
            self.skipTest("GTK cannot open this display")

        icons = []
        for variant in VARIANTS:
            win = Gtk.Window()
            self.addCleanup(win.destroy)
            row = Gtk.Box()
            win.add(row)
            for name, size in (("gclsync", 34), ("ready", 36), ("welcome", 324)):
                image = Gtk.Image()
                path = themes.tray_icon(*variant, name)
                if name == "welcome":
                    image.set_from_file(str(path))
                else:
                    themes.set_icon(image, path, size)
                row.add(image)
                icons.append((image, path, size))
            win.show_all()
        while Gtk.events_pending():
            Gtk.main_iteration()
        for image, path, size in icons:
            scale = image.get_scale_factor()
            with self.subTest(path=path, scale=scale):
                width = image.get_allocated_width() * scale
                height = image.get_allocated_height() * scale
                self.assertEqual(width, size * scale)
                actual = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
                actual.set_device_scale(scale, scale)
                image.draw(cairo.Context(actual))
                expected = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
                ctx = cairo.Context(expected)
                pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), width, width, True)
                Gdk.cairo_set_source_pixbuf(ctx, pix, 0, round((height - pix.get_height()) / 2))
                ctx.paint()
                actual.flush()
                expected.flush()
                self.assertTrue(actual.get_data() == expected.get_data(), "GTK resampled the SVG")
