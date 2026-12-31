import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from filesort.core.rules import Rule

try:
    import gi
except ImportError:
    gi = None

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
            window = Window(app, (Rule("all", "Все", directory, match_all=True),), folder.parent / "rules.json", b"")
            self.addCleanup(window.destroy)
            window.present()
            window.stack.set_visible_child_name("rules")
            self.assertEqual(window.drop_target.get_widget(), window)
            stream = Gio.MemoryInputStream.new_from_data((source.as_uri() + "\r\n").encode())
            results = []
            Gdk.content_deserialize_async(stream, "text/uri-list", Gdk.FileList,
                                          GLib.PRIORITY_DEFAULT, None,
                                          lambda obj, result: results.append(result))
            self.wait_for(lambda: bool(results))
            ok, selection = Gdk.content_deserialize_finish(results.pop())
            self.assertTrue(ok)
            self.assertTrue(window.drop_target.emit("drop", selection, 0., 0.))
            self.wait_for(lambda: not window.busy)
            self.assertEqual(window.stack.get_visible_child_name(), "preview")
            self.assertIn("a b.txt", window.output.props.text)
            files = Gdk.FileList.new_from_array([Gio.File.new_for_path(str(folder))])
            for mode, expected in (("cancel", "отменён"), ("contents", "a b.txt"),
                                   ("whole", "Без изменений")):
                self.assertTrue(window.drop_target.emit("drop", files, 0., 0.))
                self.assertFalse(window.submit([]))
                self.wait_for(window.get_visible_dialog)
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
