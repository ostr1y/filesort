import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from filesort.core.rules import Rule

try:
    import gi
except ImportError:
    gi = None

shell = None
if os.environ.get("FILESORT_TEST_LAYER") == "1":
    from filesort.ui.zone import load_layer_shell
    shell = load_layer_shell()
    if shell is None:
        raise RuntimeError("GTK4 Layer Shell required for layer test")

available = False
if gi:
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except ValueError:
        pass
    else:
        from filesort.ui.window import Adw, Gdk, Gio, GLib, Gtk, Window, local_paths
        available = hasattr(Gtk, "FileDialog") and hasattr(Adw, "AlertDialog")


@unittest.skipUnless(available, "GTK 4.10+ and libadwaita 1.5+ required")
class WindowTests(unittest.TestCase):
    def test_editor(self):
        if not Gdk.Display.get_default():
            self.skipTest("no display")
        from filesort.core.rules import load_rules
        app = Adw.Application(application_id="io.github.ostr1y." + self._testMethodName, flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            path.write_bytes(b'{"version":1,"rules":[]}')
            window = Window(app, (), path, path.read_bytes())
            self.addCleanup(window.destroy)
            window.present()
            window.stack.set_visible_child_name("rules")
            editor = window.editor
            for name in ("Фото", "Видео"):
                editor.edit(None, None)
                form = window.get_visible_dialog()
                form.fields["name"].set_text(name)
                form.fields["destination"].set_text(directory)
                form.save(None)
                self.assertTrue(form.error.get_text())
                form.fields["extensions"].set_text("jpg, png")
                form.save(None)
                self.wait_for(lambda: window.get_visible_dialog() is None)
            editor.move(None, 1, -1)
            self.assertEqual(load_rules(path)[0].name, "Видео")
            editor.edit(None, 0)
            form = window.get_visible_dialog()
            form.enabled.set_active(False)
            form.save(None)
            self.wait_for(lambda: window.get_visible_dialog() is None)
            self.assertFalse(load_rules(path)[0].enabled)
            editor.remove_rule(None, 1)
            dialog = window.get_visible_dialog()
            dialog.set_close_response("delete")
            dialog.force_close()
            self.wait_for(lambda: window.get_visible_dialog() is None)
            self.assertEqual(load_rules(path), window.rules)
            self.assertEqual(len(window.rules), 1)
            source = path.with_name("sample.jpg")
            source.touch()
            self.assertTrue(window.submit([Gio.File.new_for_path(str(source))]))
            self.wait_for(lambda: not window.busy)
            self.assertIn("Нет подходящего правила", window.output.props.text)
            saved = window.rules
            path.write_bytes(b"{}")
            editor.try_commit([])
            self.assertTrue(editor.error.get_text())
            self.assertEqual(window.rules, saved)
            self.assertEqual(path.read_bytes(), b"{}")

    def test_remote_rejected(self):
        with self.assertRaises(ValueError):
            local_paths([Gio.File.new_for_uri("https://example.org/file")])

    def test_drop_and_folder_choices(self):
        if not Gdk.Display.get_default():
            self.skipTest("no display")
        app = Adw.Application(application_id="io.github.ostr1y." + self._testMethodName, flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register()
        with TemporaryDirectory() as directory:
            folder = Path(directory) / "папка"
            folder.mkdir()
            source = folder / "a b.txt"
            source.write_text("original")
            window = Window(app, (Rule("all", "Все", directory, match_all=True),), folder.parent / "rules.json", b"", shell)
            self.addCleanup(window.destroy)
            window.present()
            window.stack.set_visible_child_name("rules")
            self.assertEqual(window.drop_target.get_widget(), window)
            from unittest.mock import Mock, patch
            from filesort.ui import dnd
            with patch.object(dnd, "file_drop_target", wraps=dnd.file_drop_target) as factory:
                window.zone_button.set_active(True)
            zone = window.zone
            self.assertTrue(zone.get_visible())
            if shell is None:
                self.assertEqual(zone.get_transient_for(), window)
            else:
                self.assertTrue(shell.is_layer_window(zone))
                self.assertEqual(shell.get_keyboard_mode(zone), shell.KeyboardMode.NONE)
                self.assertEqual(shell.get_exclusive_zone(zone), 0)
                self.assertEqual(shell.get_layer(zone), shell.Layer.TOP)
                for edge in (shell.Edge.BOTTOM, shell.Edge.RIGHT):
                    self.assertTrue(shell.get_anchor(zone, edge))
            self.assertEqual(zone.drop_target.get_widget(), zone)
            zone.close()
            self.assertFalse(window.zone_button.get_active())
            window.zone_button.set_active(True)
            self.assertIs(window.zone, zone)

            def deliver(path, receiver):
                drop = Mock()
                drop.get_formats.return_value = Gdk.ContentFormats.new(["text/uri-list"])
                drop.get_actions.return_value = Gdk.DragAction.COPY
                stream = Gio.MemoryInputStream.new_from_data((path.as_uri() + "\r\n").encode())
                drop.read_finish.return_value = (stream, "text/uri-list")
                handlers = factory.call_args.args if receiver is zone else (window.submit, window.show_text)
                dnd._read_files(receiver.drop_target, drop, 0, 0, *handlers)
                drop.read_async.call_args.args[-1](drop, None)
                self.wait_for(lambda: drop.finish.called)
                drop.finish.assert_called_once_with(Gdk.DragAction.COPY)

            deliver(source, window)
            self.wait_for(lambda: not window.busy)
            self.assertEqual(window.stack.get_visible_child_name(), "preview")
            self.assertIn("a b.txt", window.output.props.text)
            for mode, expected in (("cancel", "отменён"), ("contents", "a b.txt"),
                                   ("whole", "Без изменений")):
                window.zone_button.set_active(True)
                deliver(folder, zone)
                self.assertFalse(window.submit([]))
                self.wait_for(window.get_visible_dialog)
                self.assertFalse(zone.get_visible())
                self.assertFalse(window.zone_button.get_active())
                dialog = window.get_visible_dialog()
                dialog.set_close_response(mode)
                dialog.force_close()
                self.wait_for(lambda: window.get_visible_dialog() is None)
                self.wait_for(lambda: not window.busy)
                self.assertIn(expected, window.output.props.text)
                self.assertEqual(window.stack.get_visible_child_name(), "preview")
                self.assertEqual(source.read_text(), "original")
                self.assertFalse((Path(directory) / source.name).exists())

    def wait_for(self, predicate):
        end = time.monotonic() + 3
        while not predicate():
            self.assertLess(time.monotonic(), end)
            GLib.MainContext.default().iteration(False)
            time.sleep(0.001)
