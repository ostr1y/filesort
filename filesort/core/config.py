"""Linux configuration I/O scoped to an opened parent directory."""

import fcntl
import json
import os
import stat
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
from pathlib import Path
from secrets import token_hex


@contextmanager
def directory(path):
    if ".." in path.parts or not path.is_absolute():
        raise ValueError("Нужен абсолютный путь без ..")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read_at(fd, name):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Конфигурация должна быть обычным файлом без ссылок.")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as source:
        if not os.path.samestat(info, os.fstat(source.fileno())):
            raise ValueError("Файл конфигурации изменился.")
        return source.read()


def read_config(path):
    path = Path(path).expanduser().absolute()
    with directory(path.parent) as fd:
        return read_at(fd, path.name)


def check_destination(value):
    path = Path(value).expanduser()
    if path == Path(path.anchor):
        raise ValueError("Укажите каталог назначения, отличный от корня.")
    with directory(path):
        pass


def save_rules(path, rules, original):
    """Update an existing document only. Serialize cooperating writers."""

    from .rules import validate_rules

    records = [asdict(rule) for rule in validate_rules(rules)]
    data = (json.dumps({"version": 1, "rules": records}, ensure_ascii=False,
                       default=date.isoformat, indent=2) + "\n").encode()
    path = Path(path).expanduser().absolute()
    with directory(path.parent) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        name = ".filesort-" + token_hex(16)
        tmp = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        try:
            with os.fdopen(tmp, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if read_at(fd, path.name) != original:
                raise ValueError("Конфигурация изменена извне. Откройте её заново.")
            os.replace(name, path.name, src_dir_fd=fd, dst_dir_fd=fd)
        except BaseException:
            os.unlink(name, dir_fd=fd)
            raise
    return data
