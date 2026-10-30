#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Global AIO v2 module power controls for the uConsole desktop."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import threading

# Both the repository and the standalone installation contain this tiny backend.
import_root = Path(__file__).resolve().parent
if not (import_root / "hog").is_dir():
    import_root = import_root.parent
sys.path.insert(0, str(import_root))
from hog.aio_power import Controller, RAILS, RADIO_RAILS, waybar_status


DETAILS = {
    "SDR": ("SDR", "Wideband radio receiver"),
    "GPS": ("GPS", "Satellite positioning"),
    "LORA": ("LoRa", "Meshtastic radio"),
    "USB": ("Internal USB", "Unmount attached drives before switching off."),
}

CSS = b"""
#aio-power {
  background: #141414; color: #ededed;
  border: 1px solid #363636; border-radius: 8px;
  font-family: 'DejaVu Sans'; font-size: 14px;
}
#aio-power label { color: #ededed; }
#aio-power .title { font-size: 23px; font-weight: bold; }
#aio-power .eyebrow { font-size: 11px; letter-spacing: 1px; color: #a6a6a6; }
#aio-power .muted { color: #a6a6a6; font-size: 12px; }
#aio-power .module { font-weight: bold; font-size: 15px; }
#aio-power .reading { font-family: 'DejaVu Sans Mono'; font-size: 11px; color: #a6a6a6; }
#aio-power .reading.on { color: #ededed; }
#aio-power separator { background: #363636; min-height: 1px; }
#aio-power button {
  background: #262626; color: #ededed; border: 1px solid #363636;
  border-radius: 6px; padding: 9px 12px; box-shadow: none; text-shadow: none;
}
#aio-power button:hover { background: #303030; }
#aio-power button:focus { border-color: #a6a6a6; }
#aio-power button:disabled { color: #777777; background: #1b1b1b; }
#aio-power button.primary { background: #ededed; color: #141414; }
#aio-power button.primary label { color: #141414; }
#aio-power button.primary:hover { background: #d6d6d6; }
#aio-power button.primary:disabled { background: #555555; }
#aio-power button.close { padding: 5px; background: transparent; border: none; }
#aio-power switch {
  background: #202020; border: 1px solid #494949; border-radius: 16px;
  min-width: 46px; min-height: 25px;
}
#aio-power switch:checked { background: #d6d6d6; border-color: #ededed; }
#aio-power switch slider {
  background: #a6a6a6; border: none; border-radius: 50%;
  min-width: 21px; min-height: 21px; margin: 2px; box-shadow: none;
}
#aio-power switch:checked slider { background: #262626; }
#aio-power switch:disabled { opacity: 0.45; }
#aio-power switch:focus { border-color: #ededed; }
#aio-power .error { color: #e2b455; }
"""


def load_gtk():
    """Use system GTK; also find the desktop's locally installed layer typelib."""
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango
    layer = None
    try:
        gi.require_version("GtkLayerShell", "0.1")
    except ValueError:
        # uConsole's existing evening-light overlay uses this local package.
        gi.require_version("GIRepository", "2.0")
        from gi.repository import GIRepository
        for binding in sorted((Path.home() / ".local/opt").glob(
                "gtk-layer-shell-gir-*/usr/lib/*/girepository-1.0")):
            GIRepository.Repository.prepend_search_path(str(binding))
    try:
        gi.require_version("GtkLayerShell", "0.1")
        from gi.repository import GtkLayerShell
        if GtkLayerShell.is_supported():
            layer = GtkLayerShell
    except (ValueError, ImportError):
        pass  # An ordinary native window is usable on non-layer-shell desktops.
    return Gdk, Gio, GLib, Gtk, Pango, layer


def make_application(controller=None):
    Gdk, Gio, GLib, Gtk, Pango, layer = load_gtk()

    class PowerApplication(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="io.spectrumhog.AIOPower",
                             flags=Gio.ApplicationFlags.FLAGS_NONE)
            self.controller = controller or Controller()
            self.window = None
            self.pending = False
            self.rendering = False
            self.states = dict.fromkeys(RAILS)
            self.restore_available = False
            self.timer = None
            self.error = ""
            self.refresh_error = ""

        @staticmethod
        def label(text, css=None):
            widget = Gtk.Label(label=text, xalign=0)
            if css:
                widget.get_style_context().add_class(css)
            return widget

        def do_activate(self):
            if self.window is not None:
                self.window.destroy()
                return
            self.build_window()
            self.window.show_all()
            self.refresh()
            self.timer = GLib.timeout_add_seconds(5, self.refresh)

        def build_window(self):
            self.window = Gtk.ApplicationWindow(application=self)
            self.window.set_title("AIO v2 power")
            self.window.set_name("aio-power")
            self.window.set_default_size(390, -1)
            self.window.set_resizable(False)
            self.window.connect("destroy", self.closed)
            self.window.connect("key-press-event", self.key_pressed)
            if layer:
                self.window.set_decorated(False)
                layer.init_for_window(self.window)
                layer.set_namespace(self.window, "aiov2-power")
                layer.set_layer(self.window, layer.Layer.OVERLAY)
                layer.set_anchor(self.window, layer.Edge.TOP, True)
                layer.set_anchor(self.window, layer.Edge.RIGHT, True)
                layer.set_margin(self.window, layer.Edge.TOP, 58)
                layer.set_margin(self.window, layer.Edge.RIGHT, 8)
                layer.set_exclusive_zone(self.window, -1)
                layer.set_keyboard_mode(self.window, layer.KeyboardMode.ON_DEMAND)
            provider = Gtk.CssProvider()
            provider.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_screen(
                self.window.get_screen(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15)
            content.set_border_width(20)
            self.window.add(content)
            heading = Gtk.Box(spacing=12)
            titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            titles.pack_start(self.label("MODULE POWER", "eyebrow"), False, False, 0)
            titles.pack_start(self.label("AIO v2", "title"), False, False, 0)
            heading.pack_start(titles, True, True, 0)
            close = Gtk.Button.new_from_icon_name("window-close-symbolic", Gtk.IconSize.BUTTON)
            close.get_style_context().add_class("close")
            close.set_tooltip_text("Close (Esc)")
            close.set_valign(Gtk.Align.START)
            close.connect("clicked", lambda *_: self.window.destroy())
            heading.pack_end(close, False, False, 0)
            content.pack_start(heading, False, False, 0)
            self.summary = self.label("Reading module power…", "muted")
            content.pack_start(self.summary, False, False, 0)
            content.pack_start(Gtk.Separator(), False, False, 0)

            self.switches, self.readings = {}, {}
            for rail in RAILS:
                row = Gtk.Box(spacing=12)
                words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                name, description = DETAILS[rail]
                words.pack_start(self.label(name, "module"), False, False, 0)
                detail = self.label(description, "muted")
                detail.set_line_wrap(True)
                detail.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
                detail.set_max_width_chars(28)
                words.pack_start(detail, False, False, 0)
                row.pack_start(words, True, True, 0)
                control = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                control.set_valign(Gtk.Align.CENTER)
                switch = Gtk.Switch()
                switch.set_halign(Gtk.Align.END)
                switch.get_accessible().set_name(name + " power")
                switch.connect("state-set", self.switch_changed, rail)
                reading = self.label("UNKNOWN", "reading")
                reading.set_xalign(1)
                control.pack_start(switch, False, False, 0)
                control.pack_start(reading, False, False, 0)
                row.pack_end(control, False, False, 0)
                self.switches[rail], self.readings[rail] = switch, reading
                content.pack_start(row, False, False, 0)

            content.pack_start(Gtk.Separator(), False, False, 0)
            note = self.label("Energy saver turns off SDR, GPS and LoRa.\nInternal USB stays as set.", "muted")
            content.pack_start(note, False, False, 0)
            actions = Gtk.Box(spacing=8, homogeneous=True)
            self.save_button = Gtk.Button(label="Save energy")
            self.save_button.get_style_context().add_class("primary")
            self.save_button.connect("clicked", lambda *_: self.perform(self.controller.save_energy))
            self.restore_button = Gtk.Button(label="Restore radios")
            self.restore_button.set_tooltip_text("Restore the radio settings saved before energy saver")
            self.restore_button.connect("clicked", lambda *_: self.perform(self.controller.restore))
            actions.pack_start(self.save_button, True, True, 0)
            actions.pack_start(self.restore_button, True, True, 0)
            content.pack_start(actions, False, False, 0)
            self.message = self.label("", "muted")
            self.message.set_line_wrap(True)
            self.message.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            self.message.set_max_width_chars(40)
            content.pack_start(self.message, False, False, 0)
            self.render()

        def closed(self, *_):
            self.window = None
            if self.timer:
                GLib.source_remove(self.timer)
                self.timer = None

        def key_pressed(self, _widget, event):
            if event.keyval == Gdk.KEY_Escape:
                self.window.destroy()
                return True
            return False

        def switch_changed(self, _switch, enabled, rail):
            if not self.rendering:
                self.perform(lambda: self.controller.set_rail(rail, bool(enabled)))
            return True  # Only a measured readback may update the displayed state.

        def refresh(self):
            if self.window and not self.pending:
                self.run_worker(self.controller.read_status, mutation=False)
            return GLib.SOURCE_CONTINUE

        def perform(self, operation):
            if self.window and not self.pending:
                self.error = ""
                self.run_worker(operation, mutation=True)

        def run_worker(self, operation, mutation):
            self.pending = True
            # Keep an in-flight power operation alive even if its window closes.
            self.hold()
            self.render()
            if mutation:
                self.message.set_text("Applying module power…")

            def work():
                error = ""
                states = dict.fromkeys(RAILS)
                available = False
                try:
                    states = operation()
                except Exception as exc:
                    error = str(exc)
                    try:
                        states = self.controller.read_status()
                    except Exception:
                        pass  # A failed observation remains unknown.
                try:
                    available = self.controller.can_restore()
                except Exception as exc:
                    error = error or str(exc)
                if mutation:
                    # Waybar's signal 8 refreshes only this custom module.
                    try:
                        subprocess.run(["pkill", "-RTMIN+8", "-x", "waybar"],
                                       timeout=2, check=False, capture_output=True)
                    except (OSError, subprocess.TimeoutExpired):
                        pass  # The regular 15-second refresh remains available.
                GLib.idle_add(self.finished, states, available, error, mutation)

            threading.Thread(target=work, daemon=True).start()

        def finished(self, states, available, error, mutation):
            self.states, self.restore_available = states, available
            self.pending = False
            if mutation:
                self.error = error
                self.refresh_error = ""
            else:
                # Poll failures describe the latest observation. A recovered
                # poll must clear them without hiding a failed user action.
                self.refresh_error = error
            if self.window:
                self.render()
            self.release()
            return GLib.SOURCE_REMOVE

        def render(self):
            self.rendering = True
            for rail in RAILS:
                state = self.states[rail]
                switch, reading = self.switches[rail], self.readings[rail]
                switch.set_active(state is True)
                switch.set_state(state is True)
                switch.set_sensitive(state is not None and not self.pending)
                reading.set_text("ON" if state is True else "OFF" if state is False else "UNKNOWN")
                context = reading.get_style_context()
                (context.add_class if state else context.remove_class)("on")
            self.rendering = False
            unknown = any(value is None for value in self.states.values())
            count = sum(value is True for value in self.states.values())
            radios_off = all(self.states[rail] is False for rail in RADIO_RAILS)
            self.summary.set_text("Module power unavailable" if unknown else
                                  f"{count} module{'s' if count != 1 else ''} on" +
                                  (" · radios off" if radios_off else ""))
            self.save_button.set_sensitive(not self.pending and not radios_off and
                                           all(self.states[r] is not None for r in RADIO_RAILS))
            self.restore_button.set_sensitive(not self.pending and self.restore_available)
            error = self.error or self.refresh_error
            message = error or ("Cannot read module power. Check pinctrl access." if unknown else
                                    "Previous radio settings saved." if self.restore_available else
                                    "Switch off unused modules to save battery.")
            self.message.set_text(message)
            context = self.message.get_style_context()
            (context.add_class if error or unknown else context.remove_class)("error")

    return PowerApplication()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--waybar", action="store_true", help="Print live module power as Waybar JSON")
    action.add_argument("--menu", action="store_true", help="Open or close the desktop power controls")
    args = parser.parse_args(argv)
    if args.waybar:
        print(json.dumps(waybar_status(Controller().read_status())))
        return 0
    try:
        return make_application().run([sys.argv[0]])
    except (ImportError, ValueError, RuntimeError) as exc:
        print(f"AIO v2 power controls need GTK 3 and Python GObject: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
