"""File drops for the preview window."""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk


def file_drop_target(submit):
    # GDK deserializes text/uri-list as a FileList. Keep the full selection
    # and never negotiate MOVE for a read-only preview.
    target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
    # Handle drops before child controllers such as the preview TextView.
    target.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    target.connect("drop", lambda controller, value, x, y: submit(value.get_files()))
    return target
