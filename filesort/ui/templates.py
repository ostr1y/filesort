"""Preview and customize a built-in rules template in the profile editor."""

from pathlib import Path

from gi.repository import Adw, GLib, Gtk, Pango

from ..core.templates import TEMPLATES, suggested_destination, template_rules


XDG_DIRECTORIES = {
    "documents": GLib.UserDirectory.DIRECTORY_DOCUMENTS,
    "pictures": GLib.UserDirectory.DIRECTORY_PICTURES,
    "music": GLib.UserDirectory.DIRECTORY_MUSIC,
    "videos": GLib.UserDirectory.DIRECTORY_VIDEOS,
}


class TemplateDialog(Adw.Dialog):
    def __init__(self, editor):
        super().__init__(title="Профиль из шаблона", content_width=590, content_height=560)
        self.editor = editor
        self.profiles = editor.profiles
        layout = Adw.ToolbarView()
        self.set_child(layout)
        header = Adw.HeaderBar()
        layout.add_top_bar(header)
        self.create = Gtk.Button(label="Создать", css_classes=["suggested-action"])
        self.create.connect("clicked", self.save)
        header.pack_end(self.create)
        page = Adw.PreferencesPage()
        layout.set_content(page)
        options = Adw.PreferencesGroup()
        page.add(options)
        self.template = Adw.ComboRow(title="Шаблон", model=Gtk.StringList.new(list(TEMPLATES)))
        options.add(self.template)
        self.name = Adw.EntryRow(title="Название нового профиля")
        options.add(self.name)
        self.categories = Adw.PreferencesGroup(
            title="Категории и папки назначения",
            description="Выберите существующую папку или снимите отметку с категории.",
        )
        page.add(self.categories)
        self.error = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                               css_classes=["error"], margin_start=12, margin_end=12, margin_bottom=8)
        layout.add_bottom_bar(self.error)
        self.rows = []
        self.template.connect("notify::selected", self.refresh)
        self.refresh()

    def refresh(self, *_):
        for row, *_ in self.rows:
            self.categories.remove(row)
        self.rows.clear()
        title = tuple(TEMPLATES)[self.template.get_selected()]
        self.name.set_text(title)
        for category in TEMPLATES[title]:
            row = Adw.ExpanderRow(title=category.title, subtitle=", ".join(category.extensions),
                                  expanded=True)
            include = Gtk.CheckButton(active=True, valign=Gtk.Align.CENTER)
            include.update_property([Gtk.AccessibleProperty.LABEL],
                                    [f"Включить категорию «{category.title}»"])
            row.add_prefix(include)
            target = Adw.EntryRow(title="Папка назначения")
            target.set_text(suggested_destination(
                GLib.get_user_special_dir(XDG_DIRECTORIES[category.destination]), Path(GLib.get_home_dir()),
            ))
            choose = Gtk.Button(label="Выбрать…", valign=Gtk.Align.CENTER)
            choose.update_property([Gtk.AccessibleProperty.LABEL],
                                   [f"Выбрать папку для категории «{category.title}»"])
            choose.connect("clicked", self.choose, target)
            target.add_suffix(choose)
            include.bind_property("active", target, "sensitive", 0)
            row.add_row(target)
            self.categories.add(row)
            self.rows.append((row, category, include, target))
        self.error.set_text("")

    def choose(self, button, target):
        dialog = Gtk.FileDialog(title="Папка назначения")
        dialog.select_folder(self.editor.window, None, self.chosen, target)

    def chosen(self, dialog, result, target):
        try:
            path = dialog.select_folder_finish(result).get_path()
            if not path:
                raise ValueError("Выберите локальную папку.")
            if any(entry is target for _, _, _, entry in self.rows):
                target.set_text(path)
        except GLib.Error as exc:
            if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self.error.set_text(str(exc))
        except ValueError as exc:
            self.error.set_text(str(exc))

    def save(self, button):
        try:
            if self.editor.profiles is not self.profiles:
                raise ValueError("Список профилей изменился. Откройте шаблон заново.")
            categories = tuple(category for _, category, _, _ in self.rows)
            destinations = {category.id: target.get_text()
                            for _, category, include, target in self.rows if include.get_active()}
            rules = template_rules(categories, destinations)
        except (OSError, ValueError) as exc:
            self.error.set_text(str(exc))
            return
        if self.editor.change_profile("create", self.name.get_text(), rules=rules, error=self.error):
            self.close()
