"""Native sorting window. All widget updates happen on the main loop."""

from threading import Thread
from uuid import uuid4

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from ..core.planner import FolderMode, Status, build_plan
from ..core import operations
from ..core.config import directory, read_config
from ..core.profiles import index_at
from .preview import PlanView, display
from .history import History
from .monitor import Monitor
from .dnd import file_drop_target
from .editor import Editor
from .zone import create_zone


def local_paths(files):
    paths = tuple(item.get_path() for item in files)
    if not paths or not all(paths):
        raise ValueError("Выберите только локальные файлы и папки.")
    return paths


class Window(Adw.ApplicationWindow):
    def __init__(self, app, rules, path, document, shell=None, profiles=None):
        super().__init__(application=app, title="filesort", default_width=820, default_height=520)
        self.rules = rules
        self.busy = False
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.set_content(box)
        self.stack = Adw.ViewStack(vexpand=True)
        header = Adw.HeaderBar()
        switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        title = Adw.WindowTitle(title="filesort", visible=False)
        titles = Gtk.Box()
        titles.append(switcher)
        titles.append(title)
        header.set_title_widget(titles)
        self.zone = None
        self.zone_button = Gtk.ToggleButton(icon_name="folder-download-symbolic",
                                            tooltip_text="Показать или скрыть зону сброса")
        self.zone_button.update_property([Gtk.AccessibleProperty.LABEL], ["Зона сброса"])
        self.zone_button.connect("toggled", self.toggle_zone, shell)
        header.pack_start(self.zone_button)
        self.connect("notify::visible-dialog", self.dialog_changed)
        box.append(header)
        box.append(self.stack)
        bottom = Adw.ViewSwitcherBar(stack=self.stack)
        box.append(bottom)
        self.set_size_request(460, 340)
        compact = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 760px"))
        compact.add_setter(switcher, "visible", False)
        compact.add_setter(title, "visible", True)
        compact.add_setter(bottom, "reveal", True)
        self.add_breakpoint(compact)

        preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_bottom=12)
        toolbar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                          margin_start=16, margin_end=16, valign=Gtk.Align.CENTER, vexpand=True)
        intro = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        intro.append(Gtk.Image(icon_name="folder-open-symbolic", pixel_size=48,
                               css_classes=["dim-label"]))
        intro.append(Gtk.Label(label="Перетащите файлы или папки", css_classes=["title-2"]))
        intro.append(Gtk.Label(label="До подтверждения файлы останутся на месте."))
        toolbar.append(intro)
        self.buttons = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        for label, folders in (("_Файлы…", False), ("_Папки…", True)):
            button = Gtk.Button(label=label, use_underline=True)
            button.connect("clicked", self.choose, folders)
            self.buttons.append(button)
        toolbar.append(self.buttons)
        preview.append(toolbar)
        self.preview_toolbar = toolbar
        self.intro = intro
        self.notice = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                selectable=True, visible=False)
        toolbar.append(self.notice)
        self.plan_view = PlanView()
        preview.append(self.plan_view)
        self.recalculate = Gtk.Button(label="Пересчитать", visible=False)
        self.recalculate.connect("clicked", self.rebuild)
        self.buttons.append(self.recalculate)
        self.apply_button = Gtk.Button(label="Переместить…", sensitive=False, visible=False,
                                       halign=Gtk.Align.CENTER)
        self.apply_button.connect("clicked", self.confirm, False)
        preview.append(self.apply_button)
        self.selection = None
        self.preview = None
        self.stack.add_titled_with_icon(preview, "preview", "Предпросмотр", "folder-open-symbolic")
        self.editor = Editor(self, path, document, profiles, compact)
        self.stack.add_titled_with_icon(self.editor, "rules", "Правила", "view-list-symbolic")
        self.history = History(self.refresh, lambda button: self.confirm(button, True))
        self.stack.add_titled_with_icon(self.history, "history", "Журнал", "document-open-recent-symbolic")
        self.monitor = Monitor(self)
        self.stack.add_titled_with_icon(self.monitor, "monitor", "Наблюдение", "view-refresh-symbolic")
        self.connect("unrealize", lambda *_: self.monitor.stop())
        self.connect("close-request", lambda *_: self.busy and self.get_visible_dialog() is None)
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

    def invalidate(self, message="", *, retain=False):
        self.preview = None
        if not retain:
            self.selection = None
        self.plan_view.clear()
        self.recalculate.set_visible(self.selection is not None)
        self.apply_button.set_sensitive(False)
        self.apply_button.set_visible(False)
        self.notice.set_text(message)
        self.notice.set_visible(bool(message))
        self.update_preview_toolbar()

    def update_preview_toolbar(self):
        empty = self.selection is None and not self.busy
        self.intro.set_visible(empty)
        self.preview_toolbar.set_vexpand(empty)
        self.buttons.set_halign(Gtk.Align.CENTER if empty else Gtk.Align.START)

    def show_text(self, message):
        self.invalidate(message)
        self.stack.set_visible_child_name("preview")

    def rebuild(self, button):
        if self.busy or self.get_visible_dialog() or self.selection is None:
            return
        paths, mode = self.selection
        self.set_busy(True)
        self.start(paths, mode, recheck=True)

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
        if self.busy or self.get_visible_dialog() is not None:
            return False
        try:
            paths = local_paths(files)
        except ValueError as exc:
            self.show_text(str(exc))
            return False
        self.set_busy(True)
        self.start(paths)
        return True

    def start(self, paths, mode=None, *, recheck=False):
        self.show_text("Подготовка предпросмотра…")
        config = (self.editor.path, self.editor.document, self.editor.profiles) if recheck else None
        Thread(target=self.plan, args=(paths, mode, self.rules, config), daemon=True).start()

    def plan(self, paths, mode, rules, config):
        try:
            if config:
                path, document, profiles = config
                if profiles:
                    with directory(profiles.root) as fd:
                        if index_at(fd) != profiles.original:
                            raise ValueError("Профили изменены извне. Откройте приложение заново.")
                if read_config(path) != document:
                    raise ValueError("Правила изменены извне. Откройте приложение заново.")
            entries = build_plan(paths, rules, mode)
            if any(item.status == Status.NEEDS_CHOICE for item in entries):
                GLib.idle_add(self.ask_mode, paths)
                return
            preview = operations.Preview(paths, mode, rules, entries)
            message = ""
        except Exception as exc:
            preview = None
            message = f"Ошибка предпросмотра · {display(str(exc))}"
        GLib.idle_add(self.finish, message, preview)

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

    def set_busy(self, busy):
        self.busy = busy
        self.update_preview_toolbar()
        for widget in (self.buttons, self.editor, self.history, self.zone_button, self.monitor):
            widget.set_sensitive(not busy)
        self.apply_button.set_sensitive(not busy and self.preview is not None and not self.history.pending)

    def finish(self, message, preview=None):
        self.show_text(message)
        if preview is None and self.monitor.auto:
            self.monitor.disable_auto("Автосортировка остановлена. Проверьте предпросмотр.")
        if preview is not None:
            self.selection = (preview.paths, preview.mode)
            self.recalculate.set_visible(True)
            self.plan_view.show_plan(preview)
            reason = preview.blocked()
            if any(e.status in (Status.ERROR, Status.CONFLICT, Status.SKIPPED) for e in preview.entries):
                reason = "Весь план заблокирован. Проверьте причины."
            self.notice.set_text(reason)
            self.notice.set_visible(bool(reason))
            self.apply_button.set_visible(True)
            self.apply_button.set_label(f"Переместить по плану ({len(preview.moves)})…")
            if not reason:
                self.preview = preview
        self.set_busy(False)

    def confirm(self, button, reverse):
        if self.busy or self.get_visible_dialog() or self.history.pending:
            return
        page = self.stack.get_visible_child_name()
        if reverse:
            rows = self.history.selected()
            moves = operations.reversible(rows)
            if page != "history" or not moves:
                return
            batch = rows[0].batch
            heading = "Вернуть файлы?"
            action = "Вернуть"
            job = (operations.undo_confirmed, rows, self.editor.path)
        else:
            if page != "preview" or self.preview is None:
                return
            moves = self.preview.moves
            batch = uuid4().hex
            heading = "Переместить файлы?"
            action = "Переместить"
            job = (operations.apply_confirmed, self.preview, self.editor.path,
                   self.editor.document, batch)
        self.set_busy(True)
        folders = sum(bool(move.tree) for move in moves)
        if folders and self.monitor.watches:
            self.set_busy(False)
            self.show_text("Перед перемещением папок целиком остановите наблюдение.")
            return
        body = f"Объектов: {len(moves)}. Без перезаписи. Возможен частичный результат."
        if folders:
            heading = "Вернуть подборку?" if reverse else "Переместить подборку?"
            body += f" Папок со всем содержимым — {folders}."
        if reverse:
            body += f"\nПодборка {display(batch[:12])}…"
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", "Отмена")
        dialog.add_response("confirm", action)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self.confirmed, job, batch)
        dialog.present(self)

    def confirmed(self, dialog, response, job, batch):
        if response != "confirm" or (job[0] == operations.apply_confirmed and self.preview is not job[1]):
            self.set_busy(False)
            return
        self.invalidate()
        self.start_job(job, batch)

    def refresh(self, button):
        if not self.busy:
            self.set_busy(True)
            self.start_job(None, None)

    def start_job(self, job, batch):
        self.stack.set_visible_child_name("history")
        self.history.notice.set_text("Выполнение…" if job else "Чтение журнала…")
        Thread(target=self.work, args=(job, batch)).start()

    def auto_apply(self, preview, batch):
        self.set_busy(True)
        self.monitor.status.set_text("Автосортировка…")
        job = (operations.apply_confirmed, preview, self.editor.path, self.editor.document, batch)
        Thread(target=self.work, args=(job, batch, True)).start()

    def work(self, job, batch, automatic=False):
        message = ""
        if job:
            try:
                if automatic:
                    job[0](*job[1:], monitored=True)
                else:
                    job[0](*job[1:])
            except Exception as exc:
                message = f"Остановлено · {display(str(exc))}. Проверьте журнал."
        try:
            records = operations.history()
            if job and message:
                current = [row for row in records if row.batch == batch]
                if job[0] == operations.apply_confirmed:
                    attempted = {row.source for row in current}
                    missing = [e.source for e in job[1].moves if e.source not in attempted]
                else:
                    known = {row.id for row in job[1]}
                    attempted = {row.undo_of for row in current if row.id not in known}
                    missing = [e.target for e in operations.reversible(job[1]) if e.id not in attempted]
                if missing:
                    message += f"\nБез новой записи: {len(missing)}."
                if not current and records:
                    message += " Ниже предыдущие подборки."
        except Exception as exc:
            records = []
            message += f"\nЖурнал недоступен · {display(str(exc))}"
        GLib.idle_add(self.result, records, batch, message, automatic)

    def result(self, records, batch, message, automatic):
        if self.monitor.queue:
            self.monitor.queue.remember(records)
            if automatic:
                rows = [r for r in records if r.batch == batch]
                if message or not rows or any(r.state != "completed" for r in rows):
                    self.monitor.disable_auto("Автосортировка остановлена. Проверьте журнал. " + message)
                else:
                    self.monitor.status.set_text(f"Автосортировка включена · Перемещено: {len(rows)}")
            elif self.monitor.auto and (message or any(r.state == "intent" for r in records)):
                self.monitor.disable_auto("Автосортировка остановлена. Проверьте журнал.")
        if automatic and self.stack.get_visible_child_name() == "history":
            selected = self.history.selected()
            if selected:
                batch = selected[0].batch
        self.history.update(records, batch, message)
        if not automatic:
            self.stack.set_visible_child_name("history")
        self.set_busy(False)


def run(rules, path, document, shell=None, profiles=None):
    if not hasattr(Gtk, "FileDialog") or not hasattr(Adw, "AlertDialog"):
        raise RuntimeError("GUI requires GTK 4.10+ and libadwaita 1.5+")
    if Gdk.Display.get_default() is None:
        raise RuntimeError("GTK display unavailable")
    app = Adw.Application(application_id="io.github.ostr1y.filesort",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", lambda application: Window(application, rules, path, document, shell, profiles).present())
    return app.run(["filesort"])
