"""Independent Anki add-on entry point."""
from aqt import mw, gui_hooks
from aqt.qt import QAction, QTimer


def open_sync():
    from .ui import show_dialog
    show_dialog()


action = QAction('Markdown ↔ Anki 同步', mw)
action.triggered.connect(open_sync)
mw.form.menuTools.addAction(action)


def check_browser_request():
    from .navigation import poll_browser_request
    poll_browser_request()


browser_timer = QTimer(mw)
browser_timer.setInterval(1500)
browser_timer.timeout.connect(check_browser_request)
if hasattr(gui_hooks, 'profile_did_open'):
    gui_hooks.profile_did_open.append(lambda *args: browser_timer.start())


def on_profile_close(*args):
    browser_timer.stop()
    from .ui import close_dialog
    close_dialog()


gui_hooks.profile_will_close.append(on_profile_close)


def setup_browser(browser):
    from .source_view import add_browser_menu
    add_browser_menu(browser)


if hasattr(gui_hooks, 'browser_menus_did_init'):
    gui_hooks.browser_menus_did_init.append(setup_browser)


if hasattr(gui_hooks, 'reviewer_will_show_context_menu'):
    from .source_view import review_menu
    gui_hooks.reviewer_will_show_context_menu.append(review_menu)


def collection_sync(running):
    from .ui import _dialog
    if _dialog is not None:
        _dialog.cloud_state(running)


if hasattr(gui_hooks, 'sync_will_start') and hasattr(gui_hooks, 'sync_did_finish'):
    gui_hooks.sync_will_start.append(lambda: collection_sync(True))
    gui_hooks.sync_did_finish.append(lambda: collection_sync(False))
