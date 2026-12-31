from unittest.mock import Mock
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import gtk_test_support  # Load Layer Shell before importing GTK.

try:
    import gi
    gi.require_version("Gtk", "4.0")
except (ImportError, ValueError):
    Gtk = None
else:
    from filesort.ui.dnd import Gdk, Gtk, file_drop_target, _read_files, _accept_files
    from gi.repository import Gio, GLib


@unittest.skipUnless(Gtk and hasattr(Gdk, "FileList"), "GTK with Gdk.FileList required")
class DropTests(unittest.TestCase):
    def setUp(self):
        self.submit = Mock(return_value=True)
        self.error = Mock()
        self.target = file_drop_target(self.submit, self.error)
        self.drop = Mock()
        self.drop.get_actions.return_value = Gdk.DragAction.MOVE
        self.drop.get_formats.return_value = Gdk.ContentFormats.new(
            ["application/vnd.portal.filetransfer", "text/uri-list", "x-special/gnome-copied-files"])

    def deliver(self, payload):
        stream = Gio.MemoryInputStream.new_from_data(payload)
        self.drop.read_finish.return_value = (stream, "text/uri-list")
        self.assertTrue(_accept_files(self.target, self.drop))
        self.assertTrue(_read_files(self.target, self.drop, 0, 0, self.submit, self.error))
        formats, _, _, callback = self.drop.read_async.call_args.args
        self.assertEqual(formats, ["text/uri-list"])
        callback(self.drop, None)
        for _ in range(100):
            if self.drop.finish.called:
                break
            GLib.MainContext.default().iteration(False)
        self.drop.finish.assert_called_once()

    def test_dux_files_move_previews_without_acknowledging_move(self):
        self.assertEqual(self.target.get_propagation_phase(), Gtk.PropagationPhase.CAPTURE)
        self.assertEqual(self.target.get_actions(), Gdk.DragAction.COPY)
        with TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ("файл 1.txt", "b#2")]
            self.deliver("".join(path.as_uri() + "\r\n" for path in paths).encode())
            self.error.assert_not_called()
            self.assertEqual([f.get_path() for f in self.submit.call_args.args[0]], list(map(str, paths)))
            self.drop.finish.assert_called_once_with(0)

    def test_copy(self):
        self.drop.get_actions.return_value = Gdk.DragAction.COPY
        self.deliver(b"file:///tmp/test\r\n")
        self.submit.assert_called_once()
        self.drop.finish.assert_called_once_with(Gdk.DragAction.COPY)

    def test_mixed_remote_rejected(self):
        self.deliver(b"file:///tmp/test\r\nfile://other/tmp/test\r\n")
        self.submit.assert_not_called()
        self.error.assert_called_once()
        self.drop.finish.assert_called_once_with(0)

    def test_file_list_fallback(self):
        self.drop.get_formats.return_value = Gdk.ContentFormats.new_for_gtype(Gdk.FileList)
        _read_files(self.target, self.drop, 0, 0, self.submit, self.error)
        self.drop.read_value_async.call_args.args[-1](self.drop, None)
        self.submit.assert_called_once_with(self.drop.read_value_finish.return_value.get_files())
        self.drop.finish.assert_called_once_with(0)

    def test_failed_preview_still_finishes_transfer(self):
        self.drop.get_formats.return_value = Gdk.ContentFormats.new_for_gtype(Gdk.FileList)
        self.drop.get_actions.return_value = Gdk.DragAction.COPY
        self.submit.side_effect = RuntimeError("preview failed")
        _read_files(self.target, self.drop, 0, 0, self.submit, self.error)
        with self.assertRaisesRegex(RuntimeError, "preview failed"):
            self.drop.read_value_async.call_args.args[-1](self.drop, None)
        self.drop.finish.assert_called_once_with(0)

    def test_timeout_cancels_and_ignores_late_uri(self):
        from unittest.mock import patch
        import time
        with patch("filesort.ui.dnd._TIMEOUT_MS", 10):
            _read_files(self.target, self.drop, 0, 0, self.submit, self.error)
        _, _, cancel, callback = self.drop.read_async.call_args.args
        deadline = time.monotonic() + 2
        while not self.drop.finish.called:
            self.assertLess(time.monotonic(), deadline)
            GLib.MainContext.default().iteration(False)
        self.assertTrue(cancel.is_cancelled())
        stream = Gio.MemoryInputStream.new_from_data(b"file:///tmp/a\r\n")
        self.drop.read_finish.return_value = (stream, "text/uri-list")
        callback(self.drop, None)
        self.drop.finish.assert_called_once_with(0)
        self.submit.assert_not_called()
        self.error.assert_called_once()
