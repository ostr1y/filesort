"""File drops for the preview window."""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk


def _accept_files(target, drop):
    # Wayland can report only the currently selected MOVE even when the
    # source offered COPY too. Negotiate COPY before checking that choice.
    return drop.get_formats().contain_gtype(Gdk.FileList)


def _submit_files(target, value, x, y, submit):
    drop = target.get_current_drop()
    if drop is not None and not (drop.get_actions() & Gdk.DragAction.COPY):
        return False
    return submit(value.get_files())


def file_drop_target(submit):
    # GDK deserializes text/uri-list as a FileList. Keep the full selection
    # and never negotiate MOVE for a read-only preview.
    target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
    # Handle drops before child controllers such as the preview TextView.
    target.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    target.connect("accept", _accept_files)
    for signal in ("enter", "motion"):
        target.connect(signal, lambda controller, x, y: Gdk.DragAction.COPY)
    target.connect("drop", _submit_files, submit)
    return target
