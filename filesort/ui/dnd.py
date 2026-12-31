"""Read-only preview drops. Never acknowledge a file move."""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

_URI = "text/uri-list"
_COPY = Gdk.DragAction.COPY


def _accept_files(target, drop):
    # Wayland can initially report MOVE even when COPY was offered too.
    formats = drop.get_formats()
    return formats.contain_mime_type(_URI) or formats.contain_gtype(Gdk.FileList)


def _read_files(target, drop, x, y, submit, show_error):
    def finish(files):
        # Preview only reads metadata. A stale MOVE must never be acknowledged.
        action = Gdk.DragAction(0)
        try:
            if submit(files) and drop.get_actions() & _COPY:
                action = _COPY
        finally:
            drop.finish(action)

    def failed(error):
        drop.finish(Gdk.DragAction(0))
        show_error(f"Не удалось принять файлы: {error}")

    def file_list(source, result):
        try:
            files = source.read_value_finish(result).get_files()
        except (GLib.Error, AttributeError) as exc:
            failed(exc)
            return
        finish(files)

    def uri_stream(source, result):
        try:
            stream, mime = source.read_finish(result)
            if stream is None or mime != _URI:
                raise ValueError("Ожидался список URI")
        except (GLib.Error, ValueError) as exc:
            failed(exc)
            return
        data = bytearray()

        def read_chunk(stream, result):
            try:
                chunk = stream.read_bytes_finish(result).get_data()
                if chunk:
                    data.extend(chunk)
                    if len(data) > 4 * 1024 * 1024:
                        raise ValueError("Слишком большой список URI")
                    stream.read_bytes_async(65536, GLib.PRIORITY_DEFAULT, None, read_chunk)
                    return
                if 0 in data:
                    raise ValueError("Недопустимый список URI")
                uris = GLib.uri_list_extract_uris(data.decode("utf-8"))
                if not uris or any(GLib.filename_from_uri(uri)[1] not in (None, "", "localhost")
                                   for uri in uris):
                    raise ValueError("Выберите только локальные файлы и папки.")
                files = [Gio.File.new_for_uri(uri) for uri in uris]
            except (GLib.Error, ValueError) as exc:
                failed(exc)
                return
            finish(files)

        stream.read_bytes_async(65536, GLib.PRIORITY_DEFAULT, None, read_chunk)

    # Request URI bytes explicitly when Dux Files also offers a portal token.
    if drop.get_formats().contain_mime_type(_URI):
        drop.read_async([_URI], GLib.PRIORITY_DEFAULT, None, uri_stream)
    else:
        drop.read_value_async(Gdk.FileList, GLib.PRIORITY_DEFAULT, None, file_list)
    return True


def file_drop_target(submit, show_error):
    formats = Gdk.ContentFormats.new_for_gtype(Gdk.FileList).union(Gdk.ContentFormats.new([_URI]))
    target = Gtk.DropTargetAsync.new(formats, _COPY)
    target.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    target.connect("accept", _accept_files)
    for signal in ("drag-enter", "drag-motion"):
        target.connect(signal, lambda controller, drop, x, y: _COPY)
    target.connect("drop", _read_files, submit, show_error)
    return target
