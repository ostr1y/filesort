"""Presentation of immutable plan entries. Filters never affect execution."""

from collections import Counter
from pathlib import Path

from gi.repository import Adw, Gtk, Pango

from ..core.planner import Status


LABELS = {
    Status.PLANNED: "К перемещению",
    Status.CONFLICT: "Конфликт",
    Status.ERROR: "Ошибка",
    Status.SKIPPED: "Пропущено",
    Status.UNMATCHED: "Без правила",
    Status.UNCHANGED: "Без изменений",
    Status.NEEDS_CHOICE: "Нужен выбор",
}
ICONS = {
    Status.PLANNED: "go-next-symbolic",
    Status.CONFLICT: "dialog-warning-symbolic",
    Status.ERROR: "dialog-error-symbolic",
    Status.SKIPPED: "media-skip-forward-symbolic",
    Status.UNMATCHED: "dialog-question-symbolic",
    Status.UNCHANGED: "emblem-ok-symbolic",
    Status.NEEDS_CHOICE: "folder-symbolic",
}
REASONS = {
    "matched rule": "Правило подходит. Перемещение возможно только после проверки всего плана.",
    "Cannot verify mount identity": "Не удалось проверить точку монтирования.",
    "Folder identity changed": "Во время проверки папка изменилась.",
    "Folder contents changed during verification": "Содержимое папки изменилось во время проверки.",
    "File grew during folder verification": "Размер файла изменился во время проверки.",
    "Short read during folder verification": "Не удалось полностью прочитать файл.",
    "no matching rule": "Нет подходящего правила. Объект останется на месте.",
    "already in destination": "Уже в папке назначения. Перемещение не требуется.",
    "choose contents or whole folder": "Выберите папку целиком или её содержимое.",
    "destination already exists": "В папке назначения уже есть объект с таким именем.",
    "another planned item has the same target": "Два объекта получат один и тот же путь.",
    "destination is inside a selected whole folder": "Назначение внутри выбранной папки.",
    "cross-device move is not supported in this MVP": "Перемещение между файловыми системами недоступно.",
    "not a regular file or directory": "Поддерживаются только обычные файлы и папки.",
    "symbolic links are not supported": "Символические ссылки не поддерживаются.",
    "parent is not a directory": "Один из компонентов пути не является папкой.",
    "parent traversal is not supported": "Путь содержит переход к родительской папке.",
    "filesystem root is not a supported source": "Нельзя перемещать корень файловой системы.",
    "filesystem root is not a supported destination": "Нельзя перемещать в корень файловой системы.",
    "destination must be an existing directory": "Назначение должно быть существующей папкой.",
    "destination must be absolute (or start with ~)": "Укажите полный путь назначения или путь от ~.",
}


def display(value):
    return repr(value)[1:-1]


def explanation(entry):
    cause = entry.reason.removeprefix("invalid destination: ")
    reason = REASONS.get(cause)
    if entry.status == Status.ERROR:
        if cause.startswith("[Errno 2]"):
            reason = "Файл или папка не найдены."
        elif cause.startswith(("[Errno 13]", "[Errno 1]")):
            reason = "Недостаточно прав доступа."
        if cause.startswith(("В ", "Слишком ", "Превышен ", "Содержимое ", "Вложенные ", "Нельзя ")):
            reason = display(cause)
        where = "назначение" if cause != entry.reason else "источник"
        return f"Проверьте {where}. " + (reason or "Не удалось проверить путь.") + " Перемещение заблокировано."
    if entry.status in (Status.SKIPPED, Status.CONFLICT):
        return (reason or LABELS[entry.status] + ".") + " Объект останется на месте."
    return reason or LABELS[entry.status]


def detail(title, value):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    header = Gtk.Box(spacing=6)
    header.append(Gtk.Label(label=title, xalign=0, hexpand=True, css_classes=["heading"]))
    if not any(0xD800 <= ord(c) <= 0xDFFF for c in value):
        copy = Gtk.Button(icon_name="edit-copy-symbolic", css_classes=["flat"],
                          tooltip_text=f"Копировать · {title}")
        copy.update_property([Gtk.AccessibleProperty.LABEL], [f"Копировать · {title}"])
        copy.connect("clicked", lambda button: button.get_clipboard().set(value))
        header.append(copy)
    box.append(header)
    box.append(Gtk.Label(label=display(value), xalign=0, selectable=True, wrap=True,
                         wrap_mode=Pango.WrapMode.WORD_CHAR))
    return box


class PlanView(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                         margin_start=16, margin_end=16, vexpand=True)
        self.filters = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=6,
                                   row_spacing=6, valign=Gtk.Align.START)
        self.filters.update_property([Gtk.AccessibleProperty.LABEL], ["Фильтр по статусу"])
        self.append(self.filters)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self.setup)
        factory.connect("bind", self.bind)
        self.listing = Gtk.ListView(factory=factory, single_click_activate=True,
                                    css_classes=["boxed-list"])
        self.listing.connect("activate", self.details)
        self.scroll = Gtk.ScrolledWindow(child=self.listing, vexpand=True,
                                         hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.append(self.scroll)
        self.empty = Gtk.Label(label="В подборке нет записей.", vexpand=True)
        self.append(self.empty)
        self.clear()

    def clear(self):
        self.listing.set_model(None)
        self.entries = ()
        self.names = {}
        self.filter_buttons = {}
        while child := self.filters.get_first_child():
            self.filters.remove(child)
        self.set_visible(False)

    def show_plan(self, preview):
        self.clear()
        self.entries = preview.entries
        self.names = {rule.id: rule.name for rule in preview.rules}
        counts = Counter(e.status for e in self.entries)
        self.add_filter(None, "Все", len(self.entries))
        for status, label in LABELS.items():
            if counts[status]:
                self.add_filter(status, label, counts[status])
        self.select_filter(self.filter_buttons[None], None)
        self.set_visible(True)

    def add_filter(self, status, label, count):
        button = Gtk.ToggleButton(label=f"{label} · {count}")
        if status is not None:
            button.set_group(self.filter_buttons[None])
        button.connect("clicked", self.select_filter, status)
        self.filters.append(button)
        button.get_parent().set_focusable(False)
        self.filter_buttons[status] = button

    def select_filter(self, button, status):
        # Keep one active filter, including when «Все» is the only button.
        if not button.get_active():
            button.set_active(True)
        for candidate in self.filter_buttons.values():
            if candidate == button:
                candidate.add_css_class("suggested-action")
            else:
                candidate.remove_css_class("suggested-action")
        items = [str(i) for i, e in enumerate(self.entries) if not status or status == e.status]
        self.listing.set_model(Gtk.NoSelection(model=Gtk.StringList.new(items)))
        self.empty.set_visible(not items)
        self.scroll.set_visible(bool(items))
        self.scroll.get_vadjustment().set_value(0)

    def setup(self, factory, item):
        row = Gtk.Box(spacing=12, margin_start=12, margin_end=12, margin_top=8, margin_bottom=8)
        row.icon = Gtk.Image()
        row.append(row.icon)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
        row.title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, css_classes=["heading"])
        row.subtitle = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        row.reason = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["caption"])
        for field in (row.title, row.subtitle, row.reason):
            text.append(field)
        row.append(text)
        row.append(Gtk.Image(icon_name="go-next-symbolic", tooltip_text="Подробности"))
        item.set_child(row)

    def bind(self, factory, item):
        entry = self.entries[int(item.get_item().get_string())]
        row = item.get_child()
        row.icon.set_from_icon_name(ICONS[entry.status])
        row.icon.set_css_classes({Status.ERROR: ["error"], Status.CONFLICT: ["warning"],
                                  Status.PLANNED: ["accent"]}.get(entry.status, []))
        row.title.set_text(display(Path(entry.source).name or entry.source))
        parts = [LABELS[entry.status]]
        if entry.target:
            folder = Path(entry.target).parent
            parts.append("→ " + display(folder.name or str(folder)))
        if entry.rule_id:
            parts.append("Правило «" + display(self.names.get(entry.rule_id, "не найдено")) + "»")
        row.subtitle.set_text("   ".join(parts))
        row.reason.set_visible(entry.status != Status.PLANNED)
        row.reason.set_text(explanation(entry))
        label = f"{row.title.get_text()}. {row.subtitle.get_text()}. {row.reason.get_text()} Подробности"
        row.update_property([Gtk.AccessibleProperty.LABEL], [label])

    def details(self, listing, position):
        entry = self.entries[int(listing.get_model().get_item(position).get_string())]
        dialog = Adw.AlertDialog(heading=LABELS[entry.status], body=explanation(entry))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(detail("Откуда", entry.source))
        if entry.target:
            box.append(detail("Куда", entry.target))
        if entry.rule_id:
            box.append(detail("Правило", self.names.get(entry.rule_id, "Не найдено")))
            box.append(detail("ID правила", entry.rule_id))
        if entry.status == Status.ERROR:
            box.append(detail("Технические сведения", entry.reason))
        dialog.set_extra_child(box)
        dialog.add_response("close", "Закрыть")
        dialog.present(self)
