# Проверка окружения — 2026-12-31

- Ubuntu 26.04.1 LTS, Hyprland, WAYLAND_DISPLAY=wayland-1.
- Python 3.14.4; PyGObject, GTK4 4.22, libadwaita 1.9 и shared library gtk4-layer-shell 1.3.0 присутствуют. GI namespace Gtk4LayerShell отсутствует: в Ubuntu доступен пакет gir1.2-gtk4layershell-1.0. Установка пока не проводилась.
- GTK dev pkg-config файлы отсутствуют (не нужны Python MVP). Rust/cargo присутствуют, но не выбранный стек.
- unittest из стандартной библиотеки доступен; pytest и ruff не найдены. Не требуются для первого этапа.
- Дисплей Gdk не доступен из песочницы; hyprctl не достигает сокета композитора. GUI нужен smoke-test в реальной сессии.
- Git repo создан, пустой, unborn master, без remote и настроенного имени/email. `git symbolic-ref HEAD refs/heads/main` отклонён: read-only filesystem (.git/HEAD.lock). Не обходить ограничение. GitHub CLI отсутствует. GitHub MCP отвечает под аккаунтом ostr1y, lookup ostr1y/filesort вернул 404; в доступных методах MCP нет create_repository.
- Пользователь одобрил публичный репозиторий. До реальной публикации проверить наличие и состояние репозитория, лицензию и список отслеживаемых файлов. Не добавлять секреты и состояние приложения.
- grill-with-docs, ui-ux-pro-max, impeccable, VizDocs не обнаружены в доступном каталоге skills и локальных каталогах. Проведено интервью вручную. Два субагента дали независимые ревью безопасности и Wayland.
- Дополнительная проверка: даже `git add --dry-run` блокируется на .git/index.lock. Открытие GitHub /new в браузере ведёт на страницу входа. Репозиторий не создан, remote не настроен, коммиты и push не выполнены. После получения доступной для записи Git-сессии и авторизации продолжить F-002; если repo создаётся на сайте, оставить его пустым, чтобы не конфликтовать с первым локальным коммитом.
- F-005. Команда git branch -m main снова получила read-only на HEAD.lock. GTK Broadway доступен через gtk4-broadwayd с временным Unix-сокетом вне песочницы. В этой конфигурации прошли 20 тестов, PyGObject выдал DeprecationWarning для asyncio.get_event_loop_policy. Broadway не проверяет интеграцию с Hyprland.
- F-005/F-006. Вне песочницы доступен Wayland. При GDK_BACKEND=wayland и GSETTINGS_BACKEND=memory прошли 24 теста. Внутри песочницы два оконных теста пропускаются. Сохраняются предупреждения PyGObject об asyncio и ограничение записи .git.
- Обновление F-002. Ограничение записи .git снято. Настроены main и HTTPS origin. Для создания репозитория требуется отдельная авторизация GitHub CLI. Прежние блокировки описаны выше для истории.
- F-002 завершена. Авторизация GitHub CLI подтверждена, публичный репозиторий создан, main отслеживает origin/main. CLI запускался из временного каталога без системной установки, для push использован разовый credential helper.
