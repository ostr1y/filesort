import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from gtk_test_support import shell

from filesort.core.planner import Status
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
    def test_profile_switch_stops_monitor_and_invalidates_preview(self):
        if not Gdk.Display.get_default():
            self.skipTest("no display")
        import json
        from unittest.mock import patch
        from filesort.core.operations import Preview
        from filesort.core.planner import build_plan
        from filesort.core.profiles import MAIN, load_profiles
        from filesort.core.rules import parse_rules

        app = Adw.Application(application_id="io.github.ostr1y." + self._testMethodName,
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register()
        with TemporaryDirectory() as directory, patch.dict(os.environ, XDG_CONFIG_HOME=directory):
            root = Path(directory)
            inbox, dest = root / "inbox", root / "dest"
            inbox.mkdir()
            dest.mkdir()
            source = inbox / "sample"
            source.write_text("original")
            primary = load_profiles()
            document = json.dumps({"version": 1, "rules": [
                {"id": "all", "name": "All", "destination": str(dest), "match_all": True},
            ]}).encode()
            primary.path.write_bytes(document)
            profiles = load_profiles().change("create", "Работа").change("select", MAIN)
            rules = parse_rules(document)
            window = Window(app, rules, profiles.path, document, shell, profiles)
            try:
                window.present()
                window.monitor.start([str(inbox)])
                window.monitor.enable(None, "enable", window.monitor.queue)
                self.assertTrue(window.monitor.auto)
                entries = build_plan([source], rules)
                window.finish("Preview", Preview((str(source),), None, rules, entries))
                self.assertTrue(window.apply_button.get_sensitive())
                self.assertFalse(window.editor.delete_profile.get_sensitive())
                window.editor.selector.set_selected(1)
                self.assertIsNone(window.preview)
                self.assertIsNone(window.selection)
                self.assertFalse(window.apply_button.get_sensitive())
                self.assertIsNone(window.monitor.queue)
                self.assertFalse(window.monitor.auto)
                self.assertFalse(window.monitor.watches)
                self.assertEqual(window.rules, ())
                self.assertEqual(load_profiles().active, window.editor.profiles.active)
                self.assertEqual(source.read_text(), "original")
                self.assertEqual(list(dest.iterdir()), [])
                self.assertEqual(primary.path.read_bytes(), document)
                window.editor.delete_profile.emit("clicked")
                self.assertIsNotNone(window.get_visible_dialog())
                window.get_visible_dialog().force_close()
                self.assertEqual(len(load_profiles().names), 2)
            finally:
                window.destroy()

    def test_template_dialog_and_empty_monitor_shutdown(self):
        if not Gdk.Display.get_default():
            self.skipTest("no display")
        from unittest.mock import patch
        from filesort.core.profiles import MAIN, load_profiles
        from filesort.ui.templates import XDG_DIRECTORIES

        app = Adw.Application(application_id="io.github.ostr1y." + self._testMethodName,
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register()
        with TemporaryDirectory() as directory, patch.dict(os.environ, XDG_CONFIG_HOME=directory):
            root = Path(directory)
            inbox, docs = root / "inbox", root / "Документы"
            inbox.mkdir()
            docs.mkdir()
            profiles = load_profiles()
            window = Window(app, (), profiles.path, profiles.document, shell, profiles)
            try:
                window.present()
                window.monitor.start([str(inbox)])
                self.assertFalse(window.monitor.queue.ready)
                window.editor.commit([Rule("pdf", "PDF", str(docs), extensions=("pdf",))])
                self.assertIsNone(window.monitor.queue)
                self.assertFalse(window.monitor.watches)
                original = profiles.path.read_bytes()
                window.monitor.start([str(inbox)])
                with patch.object(GLib, "get_user_special_dir", side_effect=lambda folder:
                                  str(docs) if folder == XDG_DIRECTORIES["documents"] else None):
                    window.editor.template_button.emit("clicked")
                dialog = window.get_visible_dialog()
                self.assertEqual(dialog.rows[0][3].get_text(), str(docs))
                self.assertEqual(dialog.rows[1][3].get_text(), "")
                dialog.create.emit("clicked")
                self.assertTrue(dialog.error.get_text())
                self.assertEqual(load_profiles().active, MAIN)
                self.assertIsNotNone(window.monitor.queue)
                for _, _, include, _ in dialog.rows[1:]:
                    include.set_active(False)
                dialog.create.emit("clicked")
                self.assertIsNone(window.monitor.queue)
                self.assertFalse(window.monitor.watches)
                self.assertIsNone(window.preview)
                self.assertIsNone(window.selection)
                self.assertNotEqual(load_profiles().active, MAIN)
                self.assertEqual(window.rules[0].destination, str(docs))
                self.assertEqual(profiles.path.read_bytes(), original)
                self.assertFalse(list(docs.iterdir()))
            finally:
                window.destroy()

    def test_filtered_preview_and_fresh_folder_rebuild(self):
        if not Gdk.Display.get_default():
            self.skipTest("no display")
        from dataclasses import replace
        from filesort.core.config import encode_rules
        from filesort.core.planner import FolderMode
        from filesort.ui.preview import explanation
        from filesort.ui.editor import rule_summary

        app = Adw.Application(application_id="io.github.ostr1y.preview",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register()
        root = Path(self.enterContext(TemporaryDirectory()))
        inbox, dest, other = (root / name for name in ("Входящие", "Книги", "Архив"))
        for folder in (inbox, dest, other):
            folder.mkdir()
        for name in ("a.pdf", "b.pdf", "c.jpg"):
            (inbox / name).touch()
        occupied = dest / "b.pdf"
        occupied.write_text("занято")
        rules = (Rule("r1", "Документы", str(dest), extensions=("pdf",)),
                 Rule("r2", "Копии", str(other), extensions=("pdf",)))
        self.assertEqual(rule_summary(rules[0]), ".pdf → Книги")
        path = root / "rules.json"
        path.write_bytes(encode_rules(rules))
        win = Window(app, rules, path, path.read_bytes(), shell)
        self.addCleanup(win.destroy)
        win.present()
        self.assertTrue(win.submit([Gio.File.new_for_path(str(inbox))]))
        self.wait_for(win.get_visible_dialog)
        dialog = win.get_visible_dialog()
        dialog.set_close_response("contents")
        dialog.force_close()
        self.wait_for(lambda: not win.busy and not win.get_visible_dialog())
        view = win.plan_view
        self.assertEqual([e.status for e in view.entries], [Status.PLANNED, Status.CONFLICT, Status.UNMATCHED])
        self.assertIn("останется на месте", explanation(view.entries[1]))
        self.assertEqual(set(view.filter_buttons), {None, Status.PLANNED, Status.CONFLICT, Status.UNMATCHED})
        self.assertTrue(view.filter_buttons[None].get_active())
        for status, button in view.filter_buttons.items():
            button.emit("clicked")
            expected = [e for e in view.entries if status is None or e.status == status]
            model = view.listing.get_model()
            self.assertEqual([view.entries[int(i.get_string())] for i in model], expected)
            self.assertEqual([key for key, chip in view.filter_buttons.items() if chip.get_active()], [status])
            self.assertEqual(view.filter_buttons[Status.CONFLICT].get_label(), "Конфликт · 1")
            self.assertIn("заблокирован", win.notice.get_text())
            self.assertFalse(win.apply_button.get_sensitive())
            self.assertIsNone(win.preview)
        view.filter_buttons[None].emit("clicked")
        self.assertEqual(view.listing.get_model().get_n_items(), 3)
        view.filter_buttons[Status.CONFLICT].emit("clicked")
        view.listing.emit("activate", 0)
        dialog = win.get_visible_dialog()
        fields = [box.get_last_child() for box in dialog.get_extra_child()]
        self.assertTrue(all(field.get_selectable() for field in fields))
        self.assertEqual([field.get_text() for field in fields],
                         [str(inbox / "b.pdf"), str(occupied), "Документы", "r1"])
        dialog.force_close()
        self.wait_for(lambda: not win.get_visible_dialog())

        def rebuild():
            win.recalculate.emit("clicked")
            self.wait_for(lambda: not win.busy)

        win.editor.move(None, 1, -1)
        self.assertEqual(win.selection, ((str(inbox),), FolderMode.CONTENTS))
        self.assertFalse(view.get_visible())
        self.assertTrue(win.recalculate.get_visible())
        rebuild()
        self.assertEqual({e.rule_id for e in win.preview.moves}, {"r2"})
        self.assertEqual(len(win.preview.moves), 2)
        win.editor.commit([replace(win.rules[0], name="Архив PDF"), win.rules[1]])
        self.assertFalse(win.apply_button.get_sensitive())
        self.assertIsNone(win.preview)
        win.apply_button.emit("clicked")
        self.assertIsNone(win.get_visible_dialog())
        (inbox / "d.pdf").touch()
        rebuild()
        self.assertEqual(len(win.preview.moves), 3)
        self.assertEqual(view.names["r2"], "Архив PDF")
        win.editor.move(None, 0, 1)
        self.assertIsNone(win.preview)
        self.assertFalse(win.apply_button.get_sensitive())
        rebuild()
        self.assertIsNone(win.preview)
        self.assertEqual(view.filter_buttons[Status.CONFLICT].get_label(), "Конфликт · 1")
        path.write_bytes(b"{}")
        rebuild()
        self.assertIsNone(win.preview)
        self.assertFalse(win.apply_button.get_sensitive())
        self.assertIn("изменены извне", win.notice.get_text())
        self.assertEqual(occupied.read_text(), "занято")
        self.assertEqual(list(other.iterdir()), [])
        self.assertEqual(len(list(inbox.iterdir())), 4)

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
                self.assertIn("хотя бы одно условие", form.field_errors["extensions"].get_text())
                form.fields["extensions"].set_text("jpg, png")
                form.save(None)
                self.wait_for(lambda: window.get_visible_dialog() is None)
            editor.move(None, 1, -1)
            self.assertEqual(load_rules(path)[0].name, "Видео")
            editor.edit(None, 0)
            form = window.get_visible_dialog()
            form.enabled.set_active(False)
            form.all.set_active(True)
            self.assertFalse(form.fields["extensions"].get_sensitive())
            self.assertFalse(form.advanced.get_sensitive())
            self.assertIn("будут исключены", form.all.get_subtitle())
            self.assertEqual(form.build().extensions, ())
            form.all.set_active(False)
            self.assertEqual(form.fields["extensions"].get_text(), "jpg, png")
            self.assertTrue(form.fields["extensions"].get_sensitive())
            form.fields["min_bytes"].set_text("100")
            form.fields["max_bytes"].set_text("99")
            form.save(None)
            self.assertTrue(form.advanced.get_expanded())
            self.assertIn("не меньше", form.field_errors["max_bytes"].get_text())
            form.fields["min_bytes"].set_text("")
            form.fields["max_bytes"].set_text("")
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
            self.assertEqual(window.plan_view.filter_buttons[Status.UNMATCHED].get_label(), "Без правила · 1")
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
            self.assertTrue(window.preview_toolbar.get_vexpand())
            window.stack.set_visible_child_name("rules")
            self.wait_for(lambda: not window.buttons.get_mapped())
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
            self.assertEqual(window.plan_view.entries[0].source, str(source))
            self.assertFalse(window.intro.get_visible())
            self.assertFalse(window.preview_toolbar.get_vexpand())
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
                if mode == "contents":
                    self.assertEqual(window.plan_view.entries[0].source, str(source))
                elif mode == "cancel":
                    self.assertIn(expected, window.notice.get_text())
                else:
                    self.assertEqual(window.plan_view.filter_buttons[Status.UNCHANGED].get_label(), f"{expected} · 1")
                self.assertEqual(window.stack.get_visible_child_name(), "preview")
                self.assertEqual(source.read_text(), "original")
                self.assertFalse((Path(directory) / source.name).exists())

    def wait_for(self, predicate, timeout=3):
        end = time.monotonic() + timeout
        while not predicate():
            self.assertLess(time.monotonic(), end)
            GLib.MainContext.default().iteration(False)
            time.sleep(0.001)

    def test_confirm_apply_and_undo(self):
        if not Gdk.Display.get_default():
            self.skipTest("no display")
        import json
        from unittest.mock import patch
        from filesort.core.rules import parse_rules
        app = Adw.Application(application_id="io.github.ostr1y.applytest",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register()
        root = Path(self.enterContext(TemporaryDirectory()))
        state = root / "state"
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=str(state)))
        dest = root / "out"
        dest.mkdir()
        path = root / "rules.json"
        document = json.dumps({"version": 1, "rules": [
            {"id": "all", "name": "All", "destination": str(dest), "match_all": True}
        ]}).encode()
        path.write_bytes(document)
        source = root / "файл 1"
        source.write_text("data")
        target = dest / source.name
        win = Window(app, parse_rules(document), path, document, shell)
        self.addCleanup(win.destroy)
        win.present()
        files = [Gio.File.new_for_path(str(source))]

        def preview():
            self.assertTrue(win.submit(files))
            self.wait_for(lambda: not win.busy)
            self.assertTrue(win.apply_button.get_sensitive())

        def respond(button, choice):
            button.emit("clicked")
            self.wait_for(win.get_visible_dialog)
            dialog = win.get_visible_dialog()
            self.assertFalse(win.submit(files))
            self.assertFalse(win.editor.get_sensitive())
            button.emit("clicked")
            self.assertIs(win.get_visible_dialog(), dialog)
            self.assertEqual(dialog.get_default_response(), "cancel")
            dialog.set_close_response(choice)
            dialog.force_close()
            self.wait_for(lambda: win.get_visible_dialog() is None and not win.busy)

        preview()
        respond(win.apply_button, "cancel")
        self.assertFalse(state.exists())
        self.assertTrue(source.exists())
        target.write_text("occupied")
        respond(win.apply_button, "confirm")
        self.assertIn("План изменился", win.history.notice.get_text())
        self.assertEqual(target.read_text(), "occupied")
        self.assertTrue(source.exists())
        target.rename(root / "saved")
        preview()
        respond(win.apply_button, "confirm")
        self.assertFalse(win.apply_button.get_sensitive())
        self.assertEqual(win.stack.get_visible_child_name(), "history")
        self.assertEqual(target.read_text(), "data")
        self.assertFalse(source.exists())
        self.assertIn("Выполнено", win.history.output.props.text)
        self.assertTrue(win.history.undo.get_sensitive())
        source.write_text("new")
        respond(win.history.undo, "confirm")
        self.assertIn("Отказ", win.history.output.props.text)
        self.assertEqual(source.read_text(), "new")
        source.rename(root / "saved2")
        respond(win.history.undo, "confirm")
        self.assertEqual(source.read_text(), "data")
        self.assertFalse(target.exists())
        self.assertFalse(win.history.undo.get_sensitive())

        preview()
        win.editor.commit(win.rules)
        self.assertFalse(win.apply_button.get_sensitive())
        preview()
        with patch("filesort.core.journal.Journal.complete", side_effect=OSError("disk")):
            respond(win.apply_button, "confirm")
        self.assertTrue(win.history.pending)
        self.assertIn("Исход неизвестен", win.history.output.props.text)
        self.assertFalse(win.history.undo.get_sensitive())
        self.assertEqual(target.read_text(), "data")
        self.assertFalse(source.exists())

    def test_monitor_session(self):
        if not Gdk.Display.get_default():
            self.skipTest("no display")
        import json
        from unittest.mock import patch
        from filesort.core.rules import parse_rules
        from filesort.core import operations
        app = Adw.Application(application_id="io.github.ostr1y.watchtest",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register()
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=str(root / "state")))
        src, dest = root / "in", root / "out"
        src.mkdir()
        dest.mkdir()
        path = root / "rules.json"
        data = json.dumps({"version": 1, "rules": [
            {"id": "all", "name": "All", "destination": str(dest), "match_all": True}
        ]}).encode()
        path.write_bytes(data)
        win = Window(app, parse_rules(data), path, data, shell)
        self.addCleanup(win.destroy)
        win.present()
        win.stack.set_visible_child_name("monitor")
        panel = win.monitor
        old = src / "old"
        old.touch()
        panel.start([src])
        first = src / "first"
        first.write_text("preview")
        self.wait_for(lambda: first in panel.snapshot, timeout=6)
        self.assertNotIn(old, panel.snapshot)
        self.assertFalse((root / "state").exists())
        self.assertTrue(first.exists())
        panel.auto_button.emit("clicked")
        self.wait_for(win.get_visible_dialog)
        dialog = win.get_visible_dialog()
        self.assertEqual(dialog.get_default_response(), "cancel")
        dialog.set_close_response("enable")
        dialog.force_close()
        self.wait_for(lambda: panel.auto and win.get_visible_dialog() is None)
        # A blocked manual plan also pauses automatic execution.
        occupied = dest / first.name
        occupied.touch()
        self.assertTrue(win.submit([Gio.File.new_for_path(str(first))]))
        self.wait_for(lambda: not win.busy)
        self.assertIsNone(win.preview)
        self.assertIsNotNone(win.selection)
        win.stack.set_visible_child_name("monitor")
        second = src / "second"
        second.write_text("move")
        self.wait_for(lambda: second in panel.queue.ready, timeout=6)
        self.assertTrue(second.exists())
        self.wait_for(panel.resume.get_visible)
        panel.resume.emit("clicked")
        self.assertIsNone(win.selection)
        self.wait_for(lambda: (dest / "second").exists() and not win.busy)
        self.assertTrue(first.exists())
        self.assertEqual(win.stack.get_visible_child_name(), "monitor")
        self.assertEqual(len(operations.history()), 1)
        win.stack.set_visible_child_name("history")
        win.history.undo.emit("clicked")
        self.wait_for(win.get_visible_dialog)
        dialog = win.get_visible_dialog()
        dialog.set_close_response("confirm")
        dialog.force_close()
        self.wait_for(lambda: second.exists() and not win.busy)
        self.assertEqual(second.read_text(), "move")
        third = src / "third"
        third.touch()
        self.wait_for(lambda: (dest / "third").exists() and not win.busy, timeout=6)
        self.assertTrue(second.exists())
        self.assertEqual(len(operations.history()), 3)
        dest.rename(root / "original")
        dest.mkdir()
        fourth = src / "fourth"
        fourth.touch()
        self.wait_for(lambda: not panel.auto, timeout=6)
        self.assertTrue(fourth.exists())
        self.assertFalse((dest / "fourth").exists())
        self.assertIn("Папка изменилась", panel.status.get_text())
        late = src / "late"
        late.touch()
        self.wait_for(lambda: late in panel.queue.pending)
        panel.stop()
        panel.start([src])
        self.assertFalse(panel.auto)
        self.assertFalse(panel.queue.ready)
        self.assertFalse(panel.queue.pending)
        self.assertTrue(late.exists())
        panel.auto_button.emit("clicked")
        self.wait_for(win.get_visible_dialog)
        win.get_visible_dialog().force_close()
        self.wait_for(lambda: win.get_visible_dialog() is None)
        self.assertFalse(panel.auto)
        win.editor.commit(win.rules)
        self.assertIsNone(panel.queue)
        panel.stop()
        self.assertFalse(panel.watches)

    def test_compact_window_with_long_profile(self):
        if not Gdk.Display.get_default():
            self.skipTest("no display")
        from unittest.mock import patch
        from filesort.core.profiles import load_profiles

        app = Adw.Application(application_id="io.github.ostr1y.compact",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register()
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=root))
        profiles = load_profiles().change("create", "Ш" * 80)
        win = Window(app, (), profiles.path, profiles.document, shell, profiles)
        self.addCleanup(win.destroy)
        win.set_default_size(480, 390)
        win.present()
        self.wait_for(lambda: win.get_mapped() and win.get_width() > 0)
        self.assertFalse(win.apply_button.get_visible())
        self.assertFalse(win.history.selector.get_visible())
        win.stack.set_visible_child_name("rules")
        self.wait_for(win.editor.get_mapped)
        self.wait_for(lambda: not win.buttons.get_mapped())
        self.assertLessEqual(win.get_content().measure(Gtk.Orientation.HORIZONTAL, -1).minimum, 480)
        win.editor.create_profile.emit("clicked")
        dialog = win.get_visible_dialog()
        field = dialog.get_extra_child().get_last_child()
        self.assertTrue(dialog.get_focus() == field or dialog.get_focus().is_ancestor(field))
        dialog.force_close()

    def test_theme_tabs_and_cancel_hidden_drop(self):
        if not Gdk.Display.get_default():
            self.skipTest("no display")
        from unittest.mock import Mock
        from filesort.ui import dnd
        app = Adw.Application(application_id="io.github.ostr1y.review",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register()
        root = Path(self.enterContext(TemporaryDirectory()))
        win = Window(app, (), root / "rules.json", b"", shell)
        self.addCleanup(win.destroy)
        win.present()
        self.wait_for(win.get_mapped)
        style = Adw.StyleManager.get_default()
        self.addCleanup(style.set_color_scheme, style.get_color_scheme())
        for dark in (True, False):
            style.set_color_scheme(Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT)
            self.wait_for(lambda: style.get_dark() == dark)
            for page in ("monitor", "history", "rules", "preview"):
                win.stack.set_visible_child_name(page)
                self.wait_for(win.stack.get_visible_child().get_mapped)
            self.assertTrue(win.zone_button.grab_focus())
            win.zone_button.set_active(True)
            self.wait_for(win.zone.get_mapped)
            drop = Mock()
            drop.get_formats.return_value = Gdk.ContentFormats.new(["text/uri-list"])
            submit, report = Mock(), Mock()
            dnd._read_files(win.zone.drop_target, drop, 0, 0, submit, report)
            cancel = drop.read_async.call_args.args[2]
            win.zone_button.set_active(False)
            self.wait_for(cancel.is_cancelled)
            drop.finish.assert_called_once_with(0)
            submit.assert_not_called()
            report.assert_not_called()
