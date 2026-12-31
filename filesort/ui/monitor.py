"""Opt-in GIO directory watches. All queue changes run on the GTK thread."""

from pathlib import Path
from threading import Thread
from time import monotonic
from uuid import uuid4

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from ..core import operations
from .preview import explanation
from ..core.config import check_destination, read_config
from ..core.planner import Status, build_plan
from ..core.watch import Queue, identity, validate_roots

Event = Gio.FileMonitorEvent


class Monitor(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.owner = owner
        self.watches = []
        self.queue = None
        self.timer = None
        self.auto = False
        self.planning = False
        self.snapshot = {}
        bar = Gtk.FlowBox(column_spacing=6, row_spacing=6, halign=Gtk.Align.CENTER,
                          selection_mode=Gtk.SelectionMode.NONE, min_children_per_line=1)
        self.append(bar)
        self.start_button = Gtk.Button(label="Наблюдать за папками…")
        self.stop_button = Gtk.Button(label="Остановить")
        self.auto_button = Gtk.Button(label="Автосортировка…")
        self.review = Gtk.Button(label="Открыть план")
        for button, handler in ((self.start_button, self.choose), (self.stop_button, self.stop),
                                (self.auto_button, self.request_auto), (self.review, self.open_plan)):
            button.connect("clicked", handler)
            bar.append(button)
        self.roots = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
        self.status = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.resume = Gtk.Button(label="Сбросить ручной план и продолжить авто", visible=False,
                                 halign=Gtk.Align.CENTER)
        self.resume.connect("clicked", self.resume_auto)
        self.append(self.resume)
        self.append(self.roots)
        self.append(self.status)
        view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=12)
        self.output = view.get_buffer()
        self.append(Gtk.ScrolledWindow(child=view, vexpand=True))
        self.stop()

    def show_controls(self, watching):
        self.start_button.get_parent().set_visible(not watching)
        for control in (self.stop_button, self.auto_button, self.review):
            control.get_parent().set_visible(watching)
        self.start_button.set_sensitive(not watching)

    def choose(self, button):
        Gtk.FileDialog(title="Наблюдать только за новыми событиями").select_multiple_folders(
            self.owner, None, self.chosen)

    def chosen(self, dialog, result):
        try:
            files = dialog.select_multiple_folders_finish(result)
            if any(not item.get_path() for item in files):
                raise ValueError("Выберите локальные папки.")
            self.start([item.get_path() for item in files])
        except (GLib.Error, OSError, ValueError, RuntimeError) as exc:
            self.stop(message=str(exc))

    def start(self, paths):
        self.stop()
        roots = validate_roots(paths, self.owner.rules, self.owner.editor.path)
        self.queue = Queue(roots)
        try:
            for root in roots:
                watch = Gio.File.new_for_path(str(root)).monitor_directory(
                    Gio.FileMonitorFlags.WATCH_MOVES, None)
                self.watches.append(watch)
                watch.connect("changed", self.changed)
        except Exception:
            self.stop()
            raise
        self.roots.set_text("\n".join(str(p) for p in roots))
        self.show_controls(True)
        self.stop_button.set_sensitive(True)
        self.auto_button.set_sensitive(True)
        self.status.set_text("Только предпросмотр · Ожидание новых событий без обхода подпапок.")
        self.timer = GLib.timeout_add(500, self.poll)

    def stop(self, button=None, *, message="Наблюдение выключено."):
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = None
        self.queue = None
        for watch in self.watches:
            watch.cancel()
        self.watches.clear()
        self.auto = False
        self.snapshot = {}
        self.show_controls(False)
        self.resume.set_visible(False)
        self.stop_button.set_sensitive(False)
        self.auto_button.set_sensitive(False)
        self.auto_button.set_label("Автосортировка…")
        self.review.set_sensitive(False)
        self.output.set_text("")
        self.roots.set_text("")
        self.status.set_text(message)

    def changed(self, watch, file, other, event):
        if not self.queue or watch not in self.watches:
            return
        path = Path(file.get_path())
        if event in (Event.PRE_UNMOUNT, Event.UNMOUNTED) or path in self.queue.roots:
            self.stop(message="Наблюдаемая папка недоступна или изменилась.")
            return
        if event in (Event.DELETED, Event.MOVED_OUT, Event.RENAMED):
            self.queue.remove(path)
            if event != Event.RENAMED or not other:
                return
            path = Path(other.get_path())
        try:
            self.queue.changed(path, monotonic(), auto=self.auto,
                               arrival=event in (Event.CREATED, Event.MOVED_IN, Event.RENAMED))
        except UnicodeError:
            self.status.set_text("Пропущено имя вне UTF-8.")

    def request_auto(self, button):
        if self.auto:
            self.disable_auto("Только предпросмотр.")
            return
        dialog = Adw.AlertDialog(heading="Включить автосортировку?",
            body="Новые файлы в выбранных папках будут перемещаться без запроса по текущим "
                 "правилам. Только до остановки или закрытия. Отмена доступна в журнале.")
        dialog.add_response("cancel", "Отмена")
        dialog.add_response("enable", "Включить")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self.enable, self.queue)
        dialog.present(self.owner)

    def enable(self, dialog, response, queue):
        if response != "enable" or not queue or queue is not self.queue or self.owner.busy:
            return
        try:
            if self.owner.history.pending or not any(r.enabled for r in self.owner.rules):
                raise ValueError("Проверьте журнал и активные правила.")
            if read_config(self.owner.editor.path) != self.owner.editor.document:
                raise ValueError("Правила изменились. Откройте их заново.")
            destinations = {}
            for rule in self.owner.rules:
                if rule.enabled:
                    check_destination(rule.destination)
                    path = Path(rule.destination).expanduser()
                    destinations[path] = identity(path)
            if set(destinations.values()).intersection(queue.roots.values()):
                raise ValueError("Назначение совпадает с наблюдаемой папкой.")
            self.destinations = destinations
        except (OSError, ValueError, RuntimeError) as exc:
            self.disable_auto(str(exc))
            return
        self.auto = True
        self.auto_button.set_label("Выключить авто")
        self.status.set_text("Автосортировка включена только для новых поступлений.")

    def disable_auto(self, message):
        self.auto = False
        self.resume.set_visible(False)
        if self.queue:
            self.queue.automatic.clear()
        self.auto_button.set_label("Автосортировка…")
        self.status.set_text(message)

    def resume_auto(self, button):
        if self.idle() and self.auto and self.owner.selection:
            self.owner.invalidate("Ручной план сброшен.")
            self.resume.set_visible(False)

    def idle(self):
        return not self.owner.busy and self.owner.get_visible_dialog() is None

    def poll(self):
        q = self.queue
        if not q:
            return False
        try:
            if any(identity(p) != key for p, key in q.roots.items()):
                raise ValueError("Папка заменена.")
            q.poll(monotonic())
        except (ValueError, OSError) as exc:
            self.timer = None
            self.stop(message=str(exc))
            return False
        if self.planning or not self.idle():
            return True
        self.resume.set_visible(self.auto and self.owner.selection is not None)
        candidates = q.automatic.intersection(q.ready)
        automatic = bool(self.auto and candidates and self.owner.selection is None)
        if not automatic and self.snapshot == q.ready:
            return True
        snapshot = {p: fp for p, fp in q.ready.items() if not automatic or p in candidates}
        self.planning = True
        Thread(target=self.plan, args=(q, snapshot, self.owner.rules, automatic), daemon=True).start()
        return True

    def plan(self, queue, snapshot, rules, automatic):
        paths = tuple(map(str, snapshot))
        try:
            entries = build_plan(paths, rules)
            preview = operations.Preview(paths, None, rules, entries)
        except Exception as exc:
            GLib.idle_add(self.planned, queue, snapshot, None, automatic, str(exc))
            return
        GLib.idle_add(self.planned, queue, snapshot, preview, automatic, "")

    def planned(self, queue, snapshot, preview, automatic, error):
        self.planning = False
        if queue is not self.queue or not self.idle():
            return
        if error:
            self.stop(message=error)
            return
        if any(queue.ready.get(p) != fp for p, fp in snapshot.items()):
            return
        for entry in preview.entries:
            path = Path(entry.source)
            if entry.fingerprint != snapshot.get(path):
                queue.remove(path)
                self.status.set_text("Файл изменился или недоступен. Пропущен.")
                return
        if automatic:
            if not self.auto or self.owner.selection or not snapshot.keys() <= queue.automatic:
                return
            queue.automatic.difference_update(snapshot)
            if not preview.moves and all(e.status == Status.UNMATCHED for e in preview.entries):
                return
            if preview.blocked() or self.owner.history.pending:
                self.disable_auto("Автосортировка остановлена. Проверьте план и журнал.")
                return
            for entry in preview.moves:
                if (not entry.parents or entry.parents[:2] != queue.roots.get(Path(entry.source).parent)
                        or entry.parents[2:] != self.destinations.get(Path(entry.target).parent)):
                    self.disable_auto("Папка изменилась. Проверьте назначения и включите авто заново.")
                    return
            for entry in preview.moves:
                queue.remove(Path(entry.source))
            self.owner.auto_apply(preview, uuid4().hex)
            return
        self.snapshot = snapshot
        self.review.set_sensitive(bool(snapshot))
        self.output.set_text("\n".join(f"{e.source!r} → {e.target!r}" if e.status == Status.PLANNED
                                      else f"{e.source!r} · {explanation(e)}" for e in preview.entries))

    def open_plan(self, button):
        if self.queue and self.snapshot and self.snapshot == self.queue.ready and self.idle():
            paths = tuple(self.snapshot)
            for p in paths:
                self.queue.remove(p)
            self.owner.submit([Gio.File.new_for_path(str(p)) for p in paths])
