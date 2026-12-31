"""Rule list and modal form. Each confirmed change saves one document."""

from datetime import date
from uuid import uuid4

from gi.repository import Adw, Gtk

from ..core.config import check_destination, save_rules
from ..core.rules import Rule


FIELDS = {
    "name": "Название",
    "destination": "Каталог назначения (/… или ~/…)",
    "extensions": "Расширения через запятую (pdf, txt)",
    "name_glob": "Маска имени (например, отчёт-*)",
    "min_bytes": "Минимум байт",
    "max_bytes": "Максимум байт",
    "modified_from": "Изменён с (ГГГГ-ММ-ДД)",
    "modified_to": "Изменён по (ГГГГ-ММ-ДД)",
}


class Form(Adw.Dialog):
    def __init__(self, editor, index):
        super().__init__(title="Новое правило" if index is None else "Изменить правило",
                         content_width=460, content_height=640)
        self.editor = editor
        self.index = index
        self.rule = None if index is None else editor.window.rules[index]
        layout = Adw.ToolbarView()
        self.set_child(layout)
        header = Adw.HeaderBar()
        layout.add_top_bar(header)
        save = Gtk.Button(label="Сохранить", css_classes=["suggested-action"])
        save.connect("clicked", self.save)
        header.pack_end(save)
        page = Adw.PreferencesPage()
        layout.set_content(page)
        group = Adw.PreferencesGroup(description="Все заполненные условия действуют одновременно.")
        page.add(group)
        self.enabled = Adw.SwitchRow(title="Включено", active=self.rule is None or self.rule.enabled)
        group.add(self.enabled)
        self.fields = {}
        for key, title in FIELDS.items():
            value = getattr(self.rule, key, None)
            if key == "extensions" and value:
                value = ", ".join(value)
            row = Adw.EntryRow(title=title)
            row.set_text("" if value is None or value == () else str(value))
            group.add(row)
            self.fields[key] = row
        self.all = Adw.SwitchRow(title="Все объекты без условий",
                                 active=bool(self.rule and self.rule.match_all))
        group.add(self.all)
        self.error = Gtk.Label(wrap=True, css_classes=["error"])
        layout.add_bottom_bar(self.error)

    def build(self):
        values = {k: row.get_text() for k, row in self.fields.items()}
        for key in ("min_bytes", "max_bytes"):
            if values[key] and not values[key].isdecimal():
                raise ValueError(f"{FIELDS[key]} — укажите целое неотрицательное число.")
            values[key] = int(values[key]) if values[key] else None
        for key in ("modified_from", "modified_to"):
            if values[key]:
                parsed = date.fromisoformat(values[key])
                if parsed.isoformat() != values[key]:
                    raise ValueError(FIELDS[key])
                values[key] = parsed
            else:
                values[key] = None
        values["name_glob"] = values["name_glob"] or None
        raw = values["extensions"]
        if self.rule and raw == ", ".join(self.rule.extensions):
            values["extensions"] = self.rule.extensions
        else:
            values["extensions"] = tuple(ext.strip() for ext in raw.split(",")) if raw else ()
        rule = Rule(id=self.rule.id if self.rule else uuid4().hex,
                    enabled=self.enabled.get_active(), match_all=self.all.get_active(), **values)
        check_destination(rule.destination)
        return rule

    def save(self, button):
        try:
            rule = self.build()
            rules = list(self.editor.window.rules)
            if self.index is None:
                rules.append(rule)
            else:
                rules[self.index] = rule
            self.editor.commit(rules)
        except (ValueError, OSError, RuntimeError) as exc:
            self.error.set_text(str(exc))
            return
        self.close()


class Editor(Gtk.Box):
    def __init__(self, window, path, document):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.window = window
        self.path = path
        self.document = document
        self.error = Gtk.Label(wrap=True, css_classes=["error"])
        self.append(self.error)
        self.scroll = Gtk.ScrolledWindow(vexpand=True)
        self.append(self.scroll)
        self.refresh()

    def refresh(self):
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(title="Первое совпадение определяет назначение",
                                     description=f"Изменения сохраняются сразу в {self.path}")
        page.add(group)
        add = Gtk.Button(label="Добавить")
        add.connect("clicked", self.edit, None)
        group.set_header_suffix(add)
        for i, rule in enumerate(self.window.rules):
            title = f"{i + 1}. {rule.name}" + ("" if rule.enabled else " · отключено")
            row = Adw.ActionRow(use_markup=False, title=title, subtitle=f"{rule.id} → {rule.destination}")
            group.add(row)
            for icon, label, handler, extra in (
                ("go-up-symbolic", "Выше", self.move, (-1,)),
                ("go-down-symbolic", "Ниже", self.move, (1,)),
                ("document-edit-symbolic", "Изменить", self.edit, ()),
                ("user-trash-symbolic", "Удалить", self.remove_rule, ()),
            ):
                button = Gtk.Button(icon_name=icon, tooltip_text=label, valign=Gtk.Align.CENTER,
                                    css_classes=["flat"])
                if extra:
                    button.set_sensitive(0 <= i + extra[0] < len(self.window.rules))
                button.connect("clicked", handler, i, *extra)
                row.add_suffix(button)
                if icon == "document-edit-symbolic":
                    row.set_activatable_widget(button)
        self.scroll.set_child(page)

    def edit(self, button, index):
        Form(self, index).present(self.window)

    def commit(self, rules):
        if self.window.busy:
            raise RuntimeError("Дождитесь завершения операции.")
        self.document = save_rules(self.path, rules, self.document)
        self.window.rules = tuple(rules)
        self.window.invalidate()
        if self.window.monitor.queue:
            self.window.monitor.stop(message="Правила изменились. Выберите папки заново.")
        self.window.output.set_text("Правила изменены. Выберите объекты заново.")
        self.error.set_text("")
        self.refresh()

    def move(self, button, index, delta):
        rules = list(self.window.rules)
        rules.insert(index + delta, rules.pop(index))
        self.try_commit(rules)

    def try_commit(self, rules):
        try:
            self.commit(rules)
        except (ValueError, OSError, RuntimeError) as exc:
            self.error.set_text(str(exc))

    def remove_rule(self, button, index):
        rules = list(self.window.rules)
        removed = rules.pop(index)
        dialog = Adw.AlertDialog(heading="Удалить правило?", body=removed.name)
        dialog.add_response("cancel", "Отмена")
        dialog.add_response("delete", "Удалить")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _, choice: self.try_commit(rules) if choice == "delete" else None)
        dialog.present(self.window)
