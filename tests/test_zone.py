import unittest
from unittest.mock import Mock, call, patch

from filesort.ui.zone import configure_layer, create_zone, load_layer_shell


class ZoneTests(unittest.TestCase):
    def test_missing_library(self):
        with patch("filesort.ui.zone.CDLL", side_effect=OSError):
            self.assertIsNone(load_layer_shell())

    def test_unsupported(self):
        shell = Mock()
        shell.is_supported.return_value = False
        self.assertFalse(configure_layer(Mock(), shell))
        shell.init_for_window.assert_not_called()

    def test_layer_configuration(self):
        shell, window = Mock(), Mock()
        self.assertTrue(configure_layer(window, shell))
        shell.init_for_window.assert_called_once_with(window)
        shell.set_namespace.assert_called_once_with(window, "filesort-drop-zone")
        shell.set_layer.assert_called_once_with(window, shell.Layer.TOP)
        edges = (shell.Edge.BOTTOM, shell.Edge.RIGHT)
        self.assertEqual(shell.set_anchor.call_args_list, [call(window, e, True) for e in edges])
        self.assertEqual(shell.set_margin.call_args_list, [call(window, e, 20) for e in edges])
        shell.set_keyboard_mode.assert_called_once_with(window, shell.KeyboardMode.NONE)
        shell.set_exclusive_zone.assert_called_once_with(window, 0)

    def test_fallback_drop_routes_to_owner(self):
        try:
            from filesort.ui import dnd
        except (ImportError, ValueError):
            self.skipTest("GTK required")
        owner = Mock(busy=False)
        owner.get_visible_dialog.return_value = None
        owner.submit.return_value = True
        with patch.object(dnd, "Gtk") as gtk, patch.object(dnd, "file_drop_target") as target:
            window = create_zone(owner, None)
            self.assertIs(window, gtk.Window.return_value)
            window.set_transient_for.assert_called_once_with(owner)
            window.set_decorated.assert_not_called()
            window.add_controller.assert_called_once_with(target.return_value)
            submit, report = target.call_args.args
            files = [Mock()]
            with patch.object(dnd.GLib, "idle_add") as idle:
                self.assertTrue(submit(files))
                owner.present.assert_not_called()
                idle.call_args.args[0]()
            owner.present.assert_called_once()
            owner.submit.assert_called_once_with(files)
            report("Ошибка")
            owner.show_text.assert_called_once_with("Ошибка")
            owner.busy = True
            self.assertFalse(submit(files))
            owner.busy = False
            owner.get_visible_dialog.return_value = Mock()
            self.assertFalse(submit(files))
            owner.submit.assert_called_once()

    def test_dialog_dismisses_zone_until_reopened(self):
        try:
            from filesort.ui.window import Window
        except (ImportError, ValueError):
            self.skipTest("GTK and libadwaita required")
        owner = Mock()
        Window.dialog_changed(owner, owner, None)
        owner.zone_button.set_active.assert_called_once_with(False)
        owner.get_visible_dialog.return_value = None
        Window.dialog_changed(owner, owner, None)
        owner.zone_button.set_active.assert_called_once_with(False)
