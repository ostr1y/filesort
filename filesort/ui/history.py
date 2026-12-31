"""GTK view for a snapshot of the durable journal."""

import stat

from gi.repository import Gtk

from ..core.operations import reversible


def escaped(text):
    return repr(text)[1:-1]


class History(Gtk.Box):
    def __init__(self, refresh, confirm):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.batches = {}
        self.pending = False
        bar = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        self.selector = Gtk.DropDown(visible=False, margin_start=16, margin_end=16)
        self.selector.update_property([Gtk.AccessibleProperty.LABEL], ["Подборка"])
        self.selector.connect("notify::selected", self.render)
        self.append(self.selector)
        reload = Gtk.Button(label="Обновить")
        reload.connect("clicked", refresh)
        bar.append(reload)
        self.undo = Gtk.Button(label="Отменить подборку…", sensitive=False)
        self.undo.connect("clicked", confirm)
        bar.append(self.undo)
        self.append(bar)
        self.undo.set_visible(False)
        self.notice = Gtk.Label(label="Нажмите «Обновить», чтобы открыть журнал.", wrap=True)
        self.append(self.notice)
        view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                            left_margin=16, right_margin=16)
        self.output = view.get_buffer()
        self.append(Gtk.ScrolledWindow(child=view, vexpand=True))

    def update(self, records, batch, message):
        self.batches = {}
        for row in records:
            self.batches.setdefault(row.batch, []).append(row)
        self.pending = any(row.state == "intent" for row in records)
        if self.pending:
            message += "\nЕсть незавершённые операции. До ручной проверки действия заблокированы."
        self.notice.set_text(message.strip())
        keys = list(self.batches)
        self.selector.set_model(Gtk.StringList.new([escaped(k) for k in keys]))
        self.selector.set_visible(bool(keys))
        self.undo.set_visible(bool(keys))
        if batch in keys:
            self.selector.set_selected(keys.index(batch))
        self.render()

    def selected(self):
        index = self.selector.get_selected()
        if index >= len(self.batches):
            return ()
        return tuple(list(self.batches.values())[index])

    def render(self, *_):
        rows = self.selected()
        self.undo.set_sensitive(not self.pending and bool(reversible(rows)))
        lines = []
        for row in rows:
            status = {"intent": "Исход неизвестен — проверьте вручную",
                      "completed": "Выполнено", "failed": "Отказ"}[row.state]
            if row.state == "completed" and row.parents is None and row.undo_of is None:
                status += " · Нет снимка каталогов, возврат только вручную"
            elif (row.state == "completed" and row.undo_of is None
                  and stat.S_ISDIR(row.result.mode) and not row.tree):
                status += " · Нет снимка дерева, возврат только вручную"
            action = f"Отмена №{row.undo_of}" if row.undo_of else "Перемещение"
            lines.append(f"№{row.id} · {action} · {status}\n{escaped(row.source)}\n"
                         f"→ {escaped(row.target)}" + (f"\n{escaped(row.error)}" if row.error else ""))
        self.output.set_text("\n\n".join(lines) or "Нет записей.")
