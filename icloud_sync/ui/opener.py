"""Opening files in other apps: the default one straight away, or one you pick with Open With."""
from gi.repository import Gio, GLib, Gtk


def content_type(path):
    try:
        info = Gio.File.new_for_path(path).query_info("standard::content-type", Gio.FileQueryInfoFlags.NONE, None)
        return info.get_content_type()
    except GLib.Error:
        return Gio.content_type_guess(path, None)[0]


def launch(window, app, path):
    """True if the app started."""
    context = window.get_display().get_app_launch_context() if window else None
    try:
        return app.launch([Gio.File.new_for_path(path)], context)
    except GLib.Error:
        return False


def open_file(window, path, ask, failed):
    """Open in the default app for this kind of file, like Files does. ask(path) when there is none."""
    app = Gio.AppInfo.get_default_for_type(content_type(path), False)
    if app is None:
        ask(path)
    elif not launch(window, app, path):
        failed()


def apps_for(path):
    """(the default app or None, every app that says it opens this kind of file)."""
    kind = content_type(path)
    default = Gio.AppInfo.get_default_for_type(kind, False)
    apps, seen = [], set()
    for app in [*Gio.AppInfo.get_recommended_for_type(kind), *Gio.AppInfo.get_all_for_type(kind)]:
        if app.get_id() not in seen and app.should_show():
            seen.add(app.get_id())
            apps.append(app)
    return default, apps


def describe(path):
    """'PDF document' and the like, for 'Always use this app for …'."""
    return Gio.content_type_get_description(content_type(path))


def remember(app, path):
    """Make app the default for this kind of file, for this app and every other one."""
    try:
        app.set_as_default_for_type(content_type(path))
        return True
    except GLib.Error:
        return False
