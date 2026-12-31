"""Optional Layer Shell bootstrap and a preview-only drop window."""

from ctypes import CDLL


def load_layer_shell():
    """Call before GTK loads libwayland-client, including via GI."""
    for name in ("libgtk4-layer-shell.so.0", "libgtk4-layer-shell.so"):
        try:
            CDLL(name)
            break
        except OSError:
            continue
    else:
        return None

    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell
    except (ImportError, ValueError, OSError):
        return None
    return Gtk4LayerShell


def configure_layer(window, shell):
    if shell is None or not shell.is_supported():
        return False
    shell.init_for_window(window)
    shell.set_namespace(window, "filesort-drop-zone")
    shell.set_layer(window, shell.Layer.TOP)
    for edge in (shell.Edge.BOTTOM, shell.Edge.RIGHT):
        shell.set_anchor(window, edge, True)
        shell.set_margin(window, edge, 20)
    shell.set_keyboard_mode(window, shell.KeyboardMode.NONE)
    shell.set_exclusive_zone(window, 0)
    return True


def create_zone(owner, shell):
    from .dnd import GLib, Gtk, file_drop_target

    window = Gtk.Window(application=owner.get_application(), title="filesort · Зона сброса",
                        resizable=False, hide_on_close=True)
    if configure_layer(window, shell):
        window.set_decorated(False)
    else:
        window.set_transient_for(owner)

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                  margin_top=14, margin_bottom=14, margin_start=18, margin_end=18)
    box.append(Gtk.Image(icon_name="folder-download-symbolic", pixel_size=32))
    box.append(Gtk.Label(label="Сбросьте сюда"))
    box.set_tooltip_text("filesort · Только предпросмотр")
    window.set_child(box)

    def submit(files):
        if owner.busy or owner.get_visible_dialog() is not None:
            return False
        accepted = owner.submit(files)
        # Let GTK finish the Wayland transfer before requesting focus.
        GLib.idle_add(present_owner)
        return accepted

    def present_owner():
        if owner.get_visible():
            owner.present()
        return False

    def report(message):
        if not owner.busy:
            owner.present()
            owner.show_text(message)

    window.drop_target = file_drop_target(submit, report)
    window.add_controller(window.drop_target)
    return window
