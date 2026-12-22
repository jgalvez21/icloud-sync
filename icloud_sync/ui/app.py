"""Starts the window."""
import sys, threading
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from pathlib import Path
from gi.repository import Adw, Gdk, Gio, GLib, Gtk
from . import dragout

APP_ID = "io.github.icloudsync.App"

def load_style():
    display, first = Gdk.Display.get_default(), Gtk.STYLE_PROVIDER_PRIORITY_USER + 1      # above desktop themes
    css, dark = Gtk.CssProvider(), Gtk.CssProvider()
    css.load_from_path(str(Path(__file__).with_name("style.css")))
    dark.load_from_path(str(Path(__file__).with_name("style-dark.css")))
    Gtk.StyleContext.add_provider_for_display(display, css, first)

    def follow(manager, _property=None):
        Gtk.StyleContext.remove_provider_for_display(display, dark)
        if manager.get_dark():
            Gtk.StyleContext.add_provider_for_display(display, dark, first + 1)
    manager = Adw.StyleManager.get_default()
    manager.connect("notify::dark", follow)
    follow(manager)
    Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(Path(__file__).with_name("icons")))

class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option("show", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING, "Open a screen", "SCREEN")
        self.add_main_option("demo", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Use sample files", None)
        self.window = None

    def do_startup(self):
        Adw.Application.do_startup(self)
        load_style()
        threading.Thread(target=dragout.tidy, daemon=True).start()

    def do_command_line(self, line):
        options = line.get_options_dict().end().unpack()
        if not self.window:
            from .window import Window
            if options.get("demo"):
                from .demo import DemoService as Service
            else:
                from ..client import Service
            self.window = Window(self, Service())
            self.window.connect("close-request", self._closed)
        self.window.present()
        if options.get("show"):
            GLib.timeout_add(600, self._show, options["show"])
        return 0

    def _closed(self, window):
        window.leave()
        self.window = None
        return False

    def _show(self, screen):
        if self.window:
            self.window.show_screen(screen)
        return False

def main():
    return App().run(sys.argv)

if __name__ == "__main__":
    sys.exit(main())
