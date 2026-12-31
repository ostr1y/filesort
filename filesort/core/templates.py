"""Built-in extension groups for creating a new rules profile."""

from dataclasses import dataclass
from pathlib import Path

from .config import check_destination
from .rules import Rule


@dataclass(frozen=True)
class Category:
    id: str
    title: str
    extensions: tuple[str, ...]
    destination: str


PHOTOS = Category("images", "Изображения", ("jpg", "jpeg", "png", "webp", "heic", "gif"), "pictures")
AUDIO = Category("audio", "Аудио", ("mp3", "flac", "ogg", "wav", "m4a"), "music")
VIDEO = Category("video", "Видео", ("mp4", "mkv", "webm", "mov", "avi"), "videos")
PDF = Category("pdf", "PDF", ("pdf",), "documents")
TEXT = Category("text", "Текстовые документы", ("txt", "md", "doc", "docx", "odt", "rtf"), "documents")
TABLES = Category("tables", "Таблицы", ("csv", "xls", "xlsx", "ods"), "documents")
SLIDES = Category("slides", "Презентации", ("ppt", "pptx", "odp"), "documents")

TEMPLATES = {
    "Разбор загрузок": (
        Category("documents", "Документы", PDF.extensions + TEXT.extensions + TABLES.extensions
                 + SLIDES.extensions, "documents"),
        PHOTOS, AUDIO, VIDEO,
    ),
    "Документы": (PDF, TEXT, TABLES, SLIDES),
    "Медиа": (PHOTOS, AUDIO, VIDEO),
}


def suggested_destination(value, home):
    """An absent, unsafe or home-directory XDG value leaves the field blank."""
    if not value or Path(value) == home:
        return ""
    try:
        check_destination(value)
    except (OSError, ValueError):
        return ""
    return value


def template_rules(categories, destinations):
    """A missing key means excluded. An empty value still requires a folder."""
    rules = []
    for category in categories:
        if category.id not in destinations:
            continue
        target = destinations[category.id]
        if not target:
            raise ValueError(f"Выберите папку для категории «{category.title}» или исключите её.")
        try:
            check_destination(target)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Категория «{category.title}» требует существующую локальную папку.") from exc
        rules.append(Rule(category.id, category.title, target, extensions=category.extensions))
    if not rules:
        raise ValueError("Оставьте хотя бы одну категорию.")
    return tuple(rules)
