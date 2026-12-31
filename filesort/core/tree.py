"""Bounded, read-only verification for explicitly selected whole directories."""

import hashlib
import json
import os
import stat
from contextlib import contextmanager
from pathlib import Path


def mount_id(fd):
    for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
        if line.startswith("mnt_id:"):
            return int(line.split()[1])
    raise ValueError("Cannot verify mount identity")


@contextmanager
def pinned(parent, name):
    fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def tree_digest(parent, name, expected):
    """Hash descendants in deterministic order. Root ctime changes on rename."""
    mount = mount_id(parent)
    digest = hashlib.sha256()
    remaining = 10_000
    budget = 256 * 1024 * 1024

    def visit(base, component, relative):
        nonlocal remaining, budget
        if len(relative) > 64 or remaining == 0:
            raise ValueError("Превышен предел глубины или числа объектов в папке.")
        remaining -= 1
        component.encode("utf-8")
        with pinned(base, component) as handle:
            info = os.fstat(handle)
            if info.st_dev != expected.device or mount_id(handle) != mount:
                raise ValueError("Вложенные точки монтирования не поддерживаются.")
            if not relative and (info.st_dev, info.st_ino) != (expected.device, expected.inode):
                raise ValueError("Folder identity changed")
            # Reopen only this pinned inode, never a replaced directory entry.
            path = f"/proc/self/fd/{handle}"
            flags = os.O_RDONLY | os.O_NOATIME | os.O_NONBLOCK
            if stat.S_ISDIR(info.st_mode):
                fd = os.open(path, flags | os.O_DIRECTORY)
                try:
                    with os.scandir(fd) as entries:
                        names = []
                        for item in entries:
                            if len(names) >= remaining:
                                raise ValueError("Слишком много объектов в папке.")
                            names.append(item.name)
                    for child in sorted(names):
                        visit(fd, child, (*relative, child))
                finally:
                    os.close(fd)
                content = None
            elif relative and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                budget -= info.st_size
                if budget < 0:
                    raise ValueError("Содержимое папки превышает 256 МиБ.")
                data = hashlib.sha256()
                with os.fdopen(os.open(path, flags), "rb") as stream:
                    left = info.st_size
                    while left:
                        chunk = stream.read(min(left, 1024 * 1024))
                        if not chunk:
                            raise ValueError("Short read during folder verification")
                        data.update(chunk)
                        left -= len(chunk)
                    if stream.read(1):
                        raise ValueError("File grew during folder verification")
                content = data.hexdigest()
            else:
                raise ValueError("В папке есть ссылка или специальный файл.")
            if signature(os.stat(component, dir_fd=base, follow_symlinks=False)) != signature(info):
                raise ValueError("Folder contents changed during verification")
            if relative:
                digest.update(json.dumps([relative, signature(info), content]).encode() + b"\n")

    visit(parent, name, ())
    return "v1:" + digest.hexdigest()
