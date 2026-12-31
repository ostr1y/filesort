"""Rule list and modal form. Each confirmed change saves one document."""

from datetime import date
from pathlib import Path
from uuid import uuid4

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from ..core.config import check_destination, save_rules
from ..core.profiles import MAIN
from ..core.rules import Rule, parse_rules
from .templates import TemplateDialog
from .preview import detail, display


ADVANCED = ("min_bytes", "max_bytes", "modified_from", "modified_to")
CONDITIONS = ("extensions", "name_glob", *ADVANCED)

RULE_ERRORS = {
    "name must be a non-empty string": ("name", "Введите название правила."),
    "destination must be a non-empty string": ("destination", "Укажите папку назначения."),
    "extension must be a final suffix, e.g. pdf": ("extensions", "Укажите расширения через запятую, например pdf, txt."),
    "name_glob must match a basename, not a path": ("name_glob", "Укажите маску имени без пути к папке."),
    "size range is reversed": ("max_bytes", "Максимальный размер должен быть не меньше минимального."),
    "date range is reversed": ("modified_to", "Конечная дата должна быть не раньше начальной."),
    "use conditions OR explicit match_all, not both/neither": (
        "extensions", "Задайте хотя бы одно условие или включите «Все объекты»."),
}


class FieldError(ValueError):
    def __init__(self, key, message):
        super().__init__(message)
        self.key = key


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
                         content_width=460, content_height=580)
        self.editor = editor
        self.index = index
        self.rule = None if index is None else editor.window.rules[index]
        self.folder_request = None
        self.connect("closed", self.cancel_folder_request)
        layout = Adw.ToolbarView()
        self.set_child(layout)
        header = Adw.HeaderBar()
        layout.add_top_bar(header)
        save = Gtk.Button(label="Сохранить", css_classes=["suggested-action"])
        save.connect("clicked", self.save)
        header.pack_end(save)
        page = Adw.PreferencesPage()
        layout.set_content(page)
        identity = Adw.PreferencesGroup(title="Название и назначение")
        page.add(identity)
        self.fields = {}
        self.field_errors = {}
        self.add_field(identity.add, "name", "Название")
        self.add_field(identity.add, "destination", "Папка назначения (/… или ~/…)")
        title = "Выбрать папку назначения"
        self.folder_button = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text=title,
                                        valign=Gtk.Align.CENTER, css_classes=["flat"])
        self.folder_button.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self.folder_button.connect("clicked", self.choose_folder)
        self.fields["destination"].add_suffix(self.folder_button)
        enabled = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        self.enabled = Gtk.Switch(active=self.rule is None or self.rule.enabled, valign=Gtk.Align.CENTER)
        self.enabled.update_property([Gtk.AccessibleProperty.LABEL], ["Правило включено"])
        enabled.append(Gtk.Label(label="_Включено", use_underline=True, mnemonic_widget=self.enabled))
        enabled.append(self.enabled)
        identity.set_header_suffix(enabled)

        conditions = Adw.PreferencesGroup(title="Условия")
        page.add(conditions)
        self.all = Adw.SwitchRow(title="Все объекты", active=bool(self.rule and self.rule.match_all))
        conditions.add(self.all)
        self.add_field(conditions.add, "extensions", "Расширения (pdf, txt)")
        self.add_field(conditions.add, "name_glob", "Маска имени (отчёт-*)")
        self.advanced = Adw.ExpanderRow(title="Расширенные условия", subtitle="Размер и дата изменения")
        conditions.add(self.advanced)
        for key, title in (
            ("min_bytes", "Минимальный размер (байт)"),
            ("max_bytes", "Максимальный размер (байт)"),
            ("modified_from", "Изменён с (ГГГГ-ММ-ДД)"),
            ("modified_to", "Изменён по (ГГГГ-ММ-ДД)"),
        ):
            self.add_field(self.advanced.add_row, key, title)
        self.all.connect("notify::active", self.update_conditions)
        self.update_conditions()

        self.error = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["error"],
                               margin_start=12, margin_end=12)
        self.error.connect("notify::label", lambda label, _: label.set_visible(bool(label.get_text())))
        self.error.set_visible(False)
        layout.add_bottom_bar(self.error)
        self.set_focus(self.fields["name"])

    def add_field(self, add, key, title):
        value = getattr(self.rule, key, None)
        if key == "extensions" and value:
            value = ", ".join(value)
        row = Adw.EntryRow(title=title)
        row.set_text("" if value is None or value == () else str(value))
        add(row)
        error = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                          css_classes=["error", "caption"], margin_start=12, margin_end=12,
                          margin_bottom=8)
        message = Adw.PreferencesRow(child=error, activatable=False, selectable=False, visible=False)
        add(message)
        self.fields[key] = row
        self.field_errors[key] = error
        row.connect("changed", lambda _, key=key: self.clear_field_error(key))

    def clear_field_error(self, key):
        row, error = self.fields[key], self.field_errors[key]
        if error.get_text():
            error.set_text("")
            error.get_parent().set_visible(False)
            row.remove_css_class("error")
            row.reset_property(Gtk.AccessibleProperty.DESCRIPTION)

    def show_field_error(self, key, message):
        row, error = self.fields[key], self.field_errors[key]
        error.set_text(message)
        error.get_parent().set_visible(True)
        row.add_css_class("error")
        row.update_property([Gtk.AccessibleProperty.DESCRIPTION], [message])
        if key in ADVANCED:
            self.advanced.set_expanded(True)
        viewport = row.get_ancestor(Gtk.Viewport)
        scroll_to_focus = viewport is not None and viewport.get_scroll_to_focus()
        if scroll_to_focus:
            viewport.set_scroll_to_focus(False)
        row.grab_focus_without_selecting()
        if scroll_to_focus:
            viewport.set_scroll_to_focus(True)
        row.add_tick_callback(self.reveal_error, error)

    def reveal_error(self, row, frame_clock, error):
        scroll = row.get_ancestor(Gtk.ScrolledWindow)
        if scroll is None or not error.get_visible():
            return GLib.SOURCE_REMOVE
        if error.get_height() <= 0:
            return GLib.SOURCE_CONTINUE
        row_found, row_bounds = row.compute_bounds(scroll)
        error_found, error_bounds = error.compute_bounds(scroll)
        if row_found and error_found:
            adjustment = scroll.get_vadjustment()
            offset = adjustment.get_value()
            adjustment.clamp_page(offset + row_bounds.get_y() - 4,
                                  offset + error_bounds.get_y() + error_bounds.get_height() + 8)
        return GLib.SOURCE_REMOVE

    def update_conditions(self, *_):
        match_all = self.all.get_active()
        filled = any(self.fields[key].get_text() for key in CONDITIONS)
        if match_all:
            message = ("При сохранении введённые условия будут исключены. "
                       "Выключите переключатель, чтобы вернуться к ним.") if filled else "Подходит любой файл или папка."
        else:
            message = "Все заданные условия должны совпасть."
        self.all.set_subtitle(message)
        for key in CONDITIONS:
            self.clear_field_error(key)
            self.fields[key].set_sensitive(not match_all)
        self.advanced.set_sensitive(not match_all)

    def choose_folder(self, button):
        if self.folder_request is not None:
            return
        dialog = Gtk.FileDialog(title="Папка назначения", accept_label="Выбрать")
        try:
            initial = Path(self.fields["destination"].get_text()).expanduser()
            if initial.is_absolute() and ".." not in initial.parts:
                dialog.set_initial_folder(Gio.File.new_for_path(str(initial)))
        except (ValueError, RuntimeError):
            pass
        request = Gio.Cancellable()
        self.folder_request = request
        dialog.select_folder(self.editor.window, request, self.folder_chosen, request)

    def cancel_folder_request(self, *_):
        if self.folder_request is not None:
            request, self.folder_request = self.folder_request, None
            request.cancel()

    def folder_chosen(self, dialog, result, request):
        if request is not self.folder_request:
            return
        self.folder_request = None
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error as exc:
            if not (exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED)
                    or exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.CANCELLED)):
                self.show_field_error("destination", "Не удалось выбрать папку. Укажите путь вручную.")
            return
        path = folder.get_path()
        if path is None:
            self.show_field_error("destination", "Выберите локальную папку.")
            return
        self.fields["destination"].set_text(path)
        self.clear_field_error("destination")

    def build(self):
        values = {key: self.fields[key].get_text() for key in ("name", "destination")}
        match_all = self.all.get_active()
        if not match_all:
            values.update({key: self.fields[key].get_text() for key in CONDITIONS})
            for key in ("min_bytes", "max_bytes"):
                raw = values[key]
                try:
                    if raw and not raw.isdecimal():
                        raise ValueError
                    values[key] = int(raw) if raw else None
                except ValueError:
                    raise FieldError(key, "Укажите целое неотрицательное число байт.") from None
            for key in ("modified_from", "modified_to"):
                raw = values[key]
                values[key] = None
                if raw:
                    try:
                        parsed = date.fromisoformat(raw)
                        if parsed.isoformat() != raw:
                            raise ValueError
                    except ValueError:
                        raise FieldError(key, "Укажите существующую дату в формате ГГГГ-ММ-ДД.") from None
                    values[key] = parsed
            values["name_glob"] = values["name_glob"] or None
            raw = values["extensions"]
            if self.rule and raw == ", ".join(self.rule.extensions):
                values["extensions"] = self.rule.extensions
            else:
                values["extensions"] = tuple(ext.strip() for ext in raw.split(",")) if raw else ()

        try:
            rule = Rule(id=self.rule.id if self.rule else uuid4().hex,
                        enabled=self.enabled.get_active(), match_all=match_all, **values)
        except ValueError as exc:
            if str(exc) in RULE_ERRORS:
                raise FieldError(*RULE_ERRORS[str(exc)]) from None
            raise ValueError("Проверьте параметры правила.") from exc
        try:
            check_destination(rule.destination)
        except ValueError as exc:
            raise FieldError("destination", str(exc)) from None
        except FileNotFoundError:
            raise FieldError("destination", "Папка не найдена.") from None
        except PermissionError:
            raise FieldError("destination", "Нет доступа к папке.") from None
        except (OSError, RuntimeError):
            raise FieldError("destination", "Укажите доступную папку без символических ссылок.") from None
        return rule

    def save(self, button):
        self.error.set_text("")
        for key in self.fields:
            self.clear_field_error(key)
        try:
            rule = self.build()
            rules = list(self.editor.window.rules)
            if self.index is None:
                rules.append(rule)
            else:
                rules[self.index] = rule
            self.editor.commit(rules)
        except FieldError as exc:
            self.show_field_error(exc.key, str(exc))
            return
        except OSError:
            self.error.set_text("Не удалось записать правила. Проверьте доступ к файлу настроек.")
            return
        except (ValueError, RuntimeError) as exc:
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
                                     description="Действует первое совпадение.",
                                     tooltip_text=f"Файл правил · {self.path}")
        page.add(group)
        add = Gtk.Button(label="Добавить правило", valign=Gtk.Align.CENTER,
                         css_classes=["suggested-action"])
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
