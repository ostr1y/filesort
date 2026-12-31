"""Native read-only preview. All widget updates happen on the main loop."""

from threading import Thread

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from ..core.planner import FolderMode, Status, build_plan
from .dnd import file_drop_target
from .editor import Editor
from .zone import create_zone


LABELS = {
    Status.PLANNED: "Запланировано",
    Status.CONFLICT: "Конфликт",
    Status.UNMATCHED: "Нет подходящего правила",
    Status.UNCHANGED: "Без изменений",
    Status.SKIPPED: "Пропущено",
    Status.ERROR: "Ошибка",
}


def local_paths(files):
    paths = tuple(item.get_path() for item in files)
    if not paths or not all(paths):
        raise ValueError("Выберите только локальные файлы и папки.")
    return paths


def display(value):
    # Escape control characters and undecodable Linux filenames before GTK.
    return repr(value)[1:-1]


def describe(entry):
    lines = [f"{LABELS[entry.status]}  ·  {display(entry.source)}"]
    if entry.target:
        lines.append(f"→ {display(entry.target)}")
    if entry.rule_id:
        lines.append(f"Правило · {display(entry.rule_id)}")
    if entry.status in (Status.ERROR, Status.CONFLICT, Status.SKIPPED):
        lines.append(display(entry.reason))
    return "\n".join(lines)


def text_page():
    view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                        left_margin=20, right_margin=20, top_margin=16, bottom_margin=16)
    return Gtk.ScrolledWindow(child=view, vexpand=True), view.get_buffer()


class Window(Adw.ApplicationWindow):
    def __init__(self, app, rules, path, document, shell=None):
        super().__init__(application=app, title="filesort", default_width=720, default_height=520)
        self.rules = rules
        self.busy = False
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.set_content(box)
        self.stack = Gtk.Stack()
        header = Adw.HeaderBar()
        header.set_title_widget(Gtk.StackSwitcher(stack=self.stack))
        self.zone = None
        self.zone_button = Gtk.ToggleButton(icon_name="folder-download-symbolic",
                                            tooltip_text="Показать или скрыть зону сброса")
        self.zone_button.connect("toggled", self.toggle_zone, shell)
        header.pack_start(self.zone_button)
        self.connect("notify::visible-dialog", self.dialog_changed)
        box.append(header)
        box.append(Gtk.Label(label="Перетащите сюда файлы или папки. Предпросмотр ничего не изменит.",
                             wrap=True, justify=Gtk.Justification.CENTER))
        self.buttons = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        for label, folders in (("_Файлы…", False), ("_Папки…", True)):
            button = Gtk.Button(label=label, use_underline=True)
            button.connect("clicked", self.choose, folders)
            self.buttons.append(button)
        box.append(self.buttons)
        box.append(self.stack)
        page, self.output = text_page()
        self.stack.add_titled(page, "preview", "Предпросмотр")
        self.editor = Editor(self, path, document)
        self.stack.add_titled(self.editor, "rules", "Правила")
        self.drop_target = file_drop_target(self.submit, self.show_text)
        self.add_controller(self.drop_target)

    def toggle_zone(self, button, shell):
        if button.get_active():
            if self.zone is None:
                self.zone = create_zone(self, shell)
                self.zone.connect("close-request", self.hide_zone)
                self.connect("unrealize", lambda owner: self.zone.destroy())
            self.zone.set_visible(True)
        elif self.zone is not None:
            self.zone.set_visible(False)

    def dialog_changed(self, owner, pspec):
        # A transient window can cover an embedded Adw.Dialog on small screens.
        if owner.get_visible_dialog() is not None:
            self.zone_button.set_active(False)

    def hide_zone(self, window):
        self.zone_button.set_active(False)
        return True

    def show_text(self, message):
        self.stack.set_visible_child_name("preview")
        self.output.set_text(message)

    def choose(self, button, folders):
        dialog = Gtk.FileDialog()
        start = dialog.select_multiple_folders if folders else dialog.open_multiple
        start(self, None, self.chosen, folders)

    def chosen(self, dialog, result, folders):
        finish = dialog.select_multiple_folders_finish if folders else dialog.open_multiple_finish
        try:
            self.submit(finish(result))
        except GLib.Error as exc:
            if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self.show_text(display(str(exc)))

    def submit(self, files):
        if self.busy:
            return False
        try:
            paths = local_paths(files)
        except ValueError as exc:
            self.show_text(str(exc))
            return False
        self.busy = True
        self.buttons.set_sensitive(False)
        self.editor.set_sensitive(False)
        self.start(paths)
        return True

    def start(self, paths, mode=None):
        self.show_text("Подготовка предпросмотра…")
        Thread(target=self.plan, args=(paths, mode), daemon=True).start()

    def plan(self, paths, mode):
        try:
            entries = build_plan(paths, self.rules, mode)
            if any(item.status == Status.NEEDS_CHOICE for item in entries):
                GLib.idle_add(self.ask_mode, paths)
                return
            count = sum(item.status == Status.PLANNED for item in entries)
            message = f"Всего записей · {len(entries)}    К перемещению · {count}\n\n"
            message += "\n\n".join(map(describe, entries))
        except Exception as exc:
            message = f"Ошибка предпросмотра · {display(str(exc))}"
        GLib.idle_add(self.finish, message)

    def ask_mode(self, paths):
        dialog = Adw.AlertDialog(heading="Как обработать папки?",
                                 body="Выбор действует для всех папок в этой подборке.")
        dialog.add_response("cancel", "Отмена")
        dialog.add_response("contents", "Файлы во всех подпапках")
        dialog.add_response("whole", "Папки целиком")
        dialog.set_close_response("cancel")
        dialog.connect("response", self.respond, paths)
        dialog.present(self)

    def respond(self, dialog, response, paths):
        if response == "cancel":
            self.finish("Предпросмотр отменён.")
        else:
            self.start(paths, FolderMode(response))

    def finish(self, message):
        self.busy = False
        self.buttons.set_sensitive(True)
        self.editor.set_sensitive(True)
        self.show_text(message)


def run(rules, path, document, shell=None):
    if not hasattr(Gtk, "FileDialog") or not hasattr(Adw, "AlertDialog"):
        raise RuntimeError("GUI requires GTK 4.10+ and libadwaita 1.5+")
    if Gdk.Display.get_default() is None:
        raise RuntimeError("GTK display unavailable")
    app = Adw.Application(application_id="io.github.ostr1y.filesort",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", lambda application: Window(application, rules, path, document, shell).present())
    return app.run(["filesort"])
