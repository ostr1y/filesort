import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

try:
    import gi
    gi.require_version("Gtk", "4.0")
except (ImportError, ValueError):
    Gtk = None
else:
    from filesort.ui.dnd import Gdk, Gtk, file_drop_target
    from gi.repository import Gio


@unittest.skipUnless(Gtk and hasattr(Gdk, "FileList"), "GTK with Gdk.FileList required")
class DropTests(unittest.TestCase):
    def test_capture_and_deliver_file_list(self):
        batches = []

        def submit(files):
            batches.append([item.get_path() for item in files])
            return len(batches) == 1

        target = file_drop_target(submit)
        self.assertEqual(target.get_propagation_phase(), Gtk.PropagationPhase.CAPTURE)
        self.assertEqual(target.get_actions(), Gdk.DragAction.COPY)
        self.assertTrue(target.get_formats().contain_gtype(Gdk.FileList))
        with TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ("файл 1.txt", "b#2")]
            files = [Gio.File.new_for_uri(path.as_uri()) for path in paths]
            selection = Gdk.FileList.new_from_array(files)
            self.assertTrue(target.emit("drop", selection, 0., 0.))
            self.assertEqual(batches, [[str(path) for path in paths]])
            self.assertFalse(target.emit("drop", selection, 0., 0.))
