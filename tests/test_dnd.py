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

    def test_initial_move_negotiates_copy_only(self):
        from unittest.mock import Mock
        from filesort.ui.dnd import _accept_files, _submit_files

        submit = Mock(return_value=True)
        target = file_drop_target(submit)
        drop = Mock()
        drop.get_actions.return_value = Gdk.DragAction.MOVE
        drop.get_formats.return_value = target.get_formats()
        self.assertTrue(_accept_files(target, drop))
        for signal in ("enter", "motion"):
            self.assertEqual(target.emit(signal, 1., 1.), Gdk.DragAction.COPY)
        controller = Mock()
        controller.get_current_drop.return_value = drop
        value = Mock()
        self.assertFalse(_submit_files(controller, value, 1., 1., submit))
        submit.assert_not_called()
        drop.get_actions.return_value = Gdk.DragAction.COPY
        self.assertTrue(_submit_files(controller, value, 1., 1., submit))
        submit.assert_called_once_with(value.get_files())
        drop.get_formats.return_value = Gdk.ContentFormats.new(["text/plain"])
        self.assertFalse(_accept_files(target, drop))
