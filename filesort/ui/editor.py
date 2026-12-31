"""Rule list and modal form. Each confirmed change saves one document."""

from datetime import date
from pathlib import Path
from uuid import uuid4

from gi.repository import Adw, Gtk, Pango

from ..core.config import check_destination, save_rules
from ..core.profiles import MAIN
from ..core.rules import Rule, parse_rules
from .templates import TemplateDialog
from .preview import detail, display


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


def rule_summary(rule):
    parts = ["Все объекты"] if rule.match_all else []
    if rule.extensions:
        parts.append(", ".join("." + display(ext) for ext in rule.extensions))
    if rule.name_glob:
        parts.append(display(rule.name_glob))
    for key, prefix, unit in (("min_bytes", "от", " Б"), ("max_bytes", "до", " Б"),
                              ("modified_from", "с", ""), ("modified_to", "по", "")):
        value = getattr(rule, key)
        if value is not None:
            parts.append(f"{prefix} {value}{unit}")
    return " · ".join(parts) + " → " + display(Path(rule.destination).name or rule.destination)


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
        self.error = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["error"])
        self.error.connect("notify::label", lambda label, _: label.set_visible(bool(label.get_text())))
        self.error.set_visible(False)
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


def profile_factory():
    def setup(factory, item):
        item.set_child(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE))

    def bind(factory, item):
        name = item.get_item().get_string()
        item.get_child().set_text(name)
        item.get_child().set_tooltip_text(name)

    factory = Gtk.SignalListItemFactory()
    factory.connect("setup", setup)
    factory.connect("bind", bind)
    return factory


class Editor(Gtk.Box):
    def __init__(self, window, path, document, profiles, compact):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.window = window
        self.path = path
        self.document = document
        self.profiles = profiles
        if profiles:
            bar = Gtk.Box(spacing=6, margin_top=8, margin_start=12, margin_end=12)
            current = Gtk.Box(spacing=6, hexpand=True)
            actions = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
            bar.append(current)
            bar.append(actions)
            compact.add_setter(bar, "orientation", Gtk.Orientation.VERTICAL)
            label = Gtk.Label(label="_Профиль", use_underline=True)
            self.selector = Gtk.DropDown(hexpand=True, factory=profile_factory())
            label.set_mnemonic_widget(self.selector)
            current.append(label)
            current.append(self.selector)
            for action, title in (("create", "Новый…"), ("rename", "Переименовать профиль"),
                                  ("delete", "Удалить профиль")):
                if action == "create":
                    button = Gtk.Button(label=title)
                else:
                    icon = "document-edit-symbolic" if action == "rename" else "user-trash-symbolic"
                    button = Gtk.Button(icon_name=icon, tooltip_text=title)
                    button.update_property([Gtk.AccessibleProperty.LABEL], [title])
                button.connect("clicked", self.profile_dialog, action)
                setattr(self, action + "_profile", button)
                (actions if action == "create" else current).append(button)
            self.template_button = Gtk.Button(label="Из шаблона…")
            self.template_button.connect("clicked", self.open_template)
            actions.append(self.template_button)
            self.select_signal = self.selector.connect("notify::selected", self.select_profile)
            self.refresh_profiles()
            self.append(bar)
        self.error = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["error"])
        self.error.connect("notify::label", lambda label, _: label.set_visible(bool(label.get_text())))
        self.error.set_visible(False)
        self.append(self.error)
        self.scroll = Gtk.ScrolledWindow(vexpand=True)
        self.append(self.scroll)
        self.refresh()

    def refresh_profiles(self, rebuild=True):
        ids = [key for key, _ in self.profiles.names]
        self.selector.handler_block(self.select_signal)
        try:
            if rebuild:
                self.selector.set_model(Gtk.StringList.new([name for _, name in self.profiles.names]))
            self.selector.set_selected(ids.index(self.profiles.active))
        finally:
            self.selector.handler_unblock(self.select_signal)
        custom = self.profiles.active != MAIN
        self.rename_profile.set_sensitive(custom)
        self.delete_profile.set_sensitive(custom)

    def select_profile(self, selector, _):
        index = selector.get_selected()
        if index < len(self.profiles.names):
            key = self.profiles.names[index][0]
            if key != self.profiles.active:
                self.change_profile("select", key)

    def profile_dialog(self, button, action):
        if self.window.busy or self.window.get_visible_dialog() is not None:
            return
        titles = {"create": "Новый профиль", "rename": "Переименовать профиль",
                  "delete": "Удалить профиль?"}
        name = dict(self.profiles.names)[self.profiles.active]
        dialog = Adw.AlertDialog(heading=titles[action])
        field = None
        if action == "delete":
            dialog.set_body(f"Правила профиля «{name}» будут удалены. Откроется основной профиль.")
        else:
            field = Gtk.Entry(max_length=80, activates_default=True)
            if action == "rename":
                field.set_text(name)
            form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            form.append(Gtk.Label(label="_Название профиля", use_underline=True,
                                  mnemonic_widget=field, xalign=0))
            form.append(field)
            dialog.set_extra_child(form)
            dialog.set_focus(field)
        dialog.add_response("cancel", "Отмена")
        dialog.add_response("confirm", "Удалить" if action == "delete" else "Сохранить")
        if action == "delete":
            dialog.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
        else:
            dialog.set_response_appearance("confirm", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel" if action == "delete" else "confirm")
        dialog.set_close_response("cancel")
        dialog.connect("response", self.profile_response, action, field)
        dialog.present(self.window)

    def profile_response(self, dialog, response, action, field):
        if response == "confirm":
            self.change_profile(action, field.get_text() if field else "")

    def open_template(self, button):
        if not self.window.busy and self.window.get_visible_dialog() is None:
            TemplateDialog(self).present(self.window)

    def change_profile(self, action, value="", *, rules=None, error=None):
        try:
            if self.window.busy:
                raise RuntimeError("Дождитесь завершения операции.")
            profiles = self.profiles.change(action, value, document=self.document, rules=rules)
        except (OSError, ValueError, RuntimeError) as exc:
            if action == "select" and not self.window.busy:
                self.window.invalidate("Не удалось сменить профиль. Проверьте настройки.")
                self.window.monitor.stop()
            (self.error if error is None else error).set_text(str(exc))
            self.refresh_profiles(rebuild=False)
            return False
        self.profiles = profiles
        self.path, self.document = profiles.path, profiles.document
        self.window.rules = parse_rules(self.document)
        self.window.invalidate("Профиль изменён. Выберите объекты заново.")
        self.window.monitor.stop(message="Профиль изменён. Выберите папки заново.")
        self.error.set_text(profiles.warning)
        self.refresh_profiles(rebuild=action != "select")
        self.refresh()
        return True

    def refresh(self):
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(title="Порядок правил",
                                     description=f"Действует первое совпадение. Изменения сохраняются сразу в {self.path}")
        page.add(group)
        add = Gtk.Button(label="Добавить…", valign=Gtk.Align.CENTER)
        add.connect("clicked", self.edit, None)
        group.set_header_suffix(add)
        for i, rule in enumerate(self.window.rules):
            title = f"{i + 1}. {rule.name}" + ("" if rule.enabled else " · отключено")
            row = Adw.ExpanderRow(use_markup=False, title=title, subtitle=rule_summary(rule),
                                tooltip_text=f"{rule.id} → {rule.destination}")
            for label, value in (("Папка назначения", rule.destination), ("ID правила", rule.id)):
                field = detail(label, value)
                field.set_margin_start(12)
                field.set_margin_end(12)
                field.set_margin_top(8)
                field.set_margin_bottom(8)
                row.add_row(field)
            group.add(row)
            for icon, label, handler, extra in (
                ("go-up-symbolic", "Выше", self.move, (-1,)),
                ("go-down-symbolic", "Ниже", self.move, (1,)),
                ("document-edit-symbolic", "Изменить", self.edit, ()),
                ("user-trash-symbolic", "Удалить", self.remove_rule, ()),
            ):
                button = Gtk.Button(icon_name=icon, tooltip_text=label, valign=Gtk.Align.CENTER,
                                    css_classes=["flat"])
                button.update_property([Gtk.AccessibleProperty.LABEL], [f"{label} · {rule.name}"])
                if extra:
                    button.set_sensitive(0 <= i + extra[0] < len(self.window.rules))
                button.connect("clicked", handler, i, *extra)
                row.add_suffix(button)
        self.scroll.set_child(page)

    def edit(self, button, index):
        Form(self, index).present(self.window)

    def commit(self, rules):
        if self.window.busy:
            raise RuntimeError("Дождитесь завершения операции.")
        try:
            self.document = save_rules(self.path, rules, self.document)
        except (OSError, ValueError, RuntimeError):
            self.window.invalidate("Не удалось сохранить правила. Проверьте настройки.")
            self.window.monitor.stop()
            raise
        self.window.rules = tuple(rules)
        if self.window.selection:
            self.window.invalidate("Правила изменены. Пересчитайте план для этой подборки.", retain=True)
        else:
            self.window.invalidate()
        if self.window.monitor.queue:
            self.window.monitor.stop(message="Правила изменились. Выберите папки заново.")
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
