# SPDX-License-Identifier: GPL-3.0-or-later
import os
import re
from types import SimpleNamespace
import unittest
from xml.etree import ElementTree

from gclsync_app import themes

VARIANTS = [(name, dark) for name in themes.NAMES for dark in (False, True)]


def luminance(color):
    def linear(value):
        v = value / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = map(linear, bytes.fromhex(color[1:]))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


class ThemeTests(unittest.TestCase):
    def test_palette_roles_and_text_contrast(self):
        self.assertEqual(len(VARIANTS), 6)
        for variant in VARIANTS:
            colors = themes.palette(*variant)
            css = themes.stylesheet(*variant).decode()
            self.assertEqual(set(re.findall(r"@gs_(\w+)", css)), set(colors))
            for role, surfaces in {
                "ink": ["base", "selected", "control", "hover"],
                "muted": ["base", "side", "selected", "bar"],
                "accent": ["base", "selected"],
                "onprimary": ["primary"],
                "green": ["bar"],
                "red": ["bar"],
            }.items():
                for surface in surfaces:
                    with self.subTest(variant=variant, foreground=role, background=surface):
                        low, high = sorted(luminance(colors[k]) for k in (role, surface))
                        self.assertGreaterEqual((high + 0.05) / (low + 0.05), 4.5)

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
        self.assertEqual(len(paths), 49)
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
                    palette = themes.palette(theme, mode == "dark")
                    colors = [palette[k] for k in ("blue", "green", "amber", "red")]
                self.assertEqual([part.get("stroke") for part in arrow[:4]], colors)
                self.assertEqual(arrow[4].get("fill"), colors[0])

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
            for size in (16, 20, 22, 24, 28, 32, 36, 40, 44, 48, 56, 64, 96, 128):
                seen = set()
                for name in ("gclsync", *themes.STATES):
                    path = themes.tray_icon(*variant, name)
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

        win = Gtk.Window()
        self.addCleanup(win.destroy)
        row = Gtk.Box()
        win.add(row)
        scale = win.get_scale_factor()
        icons = []
        for name, size in (("gclsync", 34), ("ready", 36), ("welcome", 324)):
            image = Gtk.Image()
            path = themes.tray_icon("chromeos", True, name)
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
