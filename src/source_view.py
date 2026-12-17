"""Internal UUID-based source viewer, shared by sync and browser menus."""
from .ui_style import polish, heading, panel
from pathlib import Path
from aqt import mw
from aqt.qt import (Qt, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QPlainTextEdit,
                    QTextCursor, QDesktopServices, QUrl, QMessageBox, QListWidget, QDialogButtonBox, QAction)
from .navigation import open_target
from .locations import locate, Location
from .storage import Store
from .anki_adapter import TAG_PREFIX

_windows = []


class SourceViewer(QDialog):
    def __init__(self, parent, location, root, syntax=None):
        super().__init__(parent)
        self.setWindowTitle('MD 来源')
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(950, 700)
        self.location = location
        self.root, self.syntax = root, syntax
        layout = QVBoxLayout(self)
        polish(self)
        heading(layout, self.windowTitle())
        self.context = QLabel()
        self.context.setWordWrap(True)
        self.context.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(panel(self.context, '当前定位'))
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setAccessibleName('Markdown 原文')
        layout.addWidget(panel(self.text, 'Markdown 原文'), 1)
        controls = QHBoxLayout()
        self.original = QPushButton('定位原始材料')
        self.original.clicked.connect(self.open_material)
        controls.addWidget(self.original)
        jump = QPushButton('打开对应位置')
        jump.setObjectName('primary')
        jump.clicked.connect(self.jump)
        external = QPushButton('用系统编辑器打开')
        external.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.location.path))))
        controls.addWidget(external)
        close = QPushButton('关闭')
        close.clicked.connect(self.close)
        controls.addStretch()
        controls.addWidget(close)
        controls.addWidget(jump)
        layout.addLayout(controls)
        self.display(location)

    def display(self, location):
        self.location = location
        self.original.setEnabled(bool(location.source_uuid))
        line = location.text.count('\n', 0, location.start) + 1
        label = location.path.relative_to(Path(self.root).resolve()) if location.path.is_relative_to(Path(self.root).resolve()) else location.path.name
        self.context.setText(str(label) + f' · 第 {line} 行\n' + location.heading)
        self.text.setPlainText(location.text)
        cursor = self.text.textCursor()
        start = len(location.text[:location.start].encode('utf-16-le')) // 2
        end = len(location.text[:location.end].encode('utf-16-le')) // 2
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        self.text.setTextCursor(cursor)
        self.text.centerCursor()

    def jump(self):
        loc = self.location
        line = loc.text.count('\n', 0, loc.start)
        needle = loc.text[loc.start:].split('\n', 1)[0]
        if not open_target(loc.path, line=line, needle=needle, uid=loc.uid, field=loc.field):
            QMessageBox.warning(self, '来源定位', '系统无法打开此文件。')

    def open_material(self):
        try:
            location = choose_location(self, locate(self.root, self.location.source_uuid, self.syntax, source=True))
            if location:
                self.display(location)
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, '来源定位', str(error))


def choose_location(parent, matches):
    if not matches:
        QMessageBox.information(parent, '来源定位', '在所选文件夹内未找到对应 UUID，请核对文件位置或标识。')
        return None
    if len(matches) == 1:
        return matches[0]
    dialog = QDialog(parent)
    dialog.setWindowTitle('发现多个来源，请选择')
    dialog.resize(680, 360)
    layout = QVBoxLayout(dialog)
    heading(layout, '选择 Markdown 来源')
    polish(dialog)
    listing = QListWidget()
    for location in matches:
        line = location.text.count('\n', 0, location.start) + 1
        listing.addItem(str(location.path) + f' · {line} · ' + location.heading)
    listing.setCurrentRow(0)
    layout.addWidget(listing)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return matches[listing.currentRow()]
    return None


def show_source(parent, root, uid, syntax=None, fallback=None):
    try:
        matches = locate(root, uid, syntax)
        if not matches and fallback:
            matches = [fallback]
        location = choose_location(parent, matches)
        if not location:
            return None
        dialog = SourceViewer(parent, location, root, syntax)
        _windows.append(dialog)
        def discard(*args):
            if dialog in _windows:
                _windows.remove(dialog)
        dialog.finished.connect(discard)
        dialog.destroyed.connect(discard)
        dialog.show()
        return dialog
    except (ValueError, OSError) as error:
        QMessageBox.warning(parent, '来源定位', str(error))
        return None


def from_browser(browser):
    selected = browser.selectedNotes()
    if len(selected) != 1:
        QMessageBox.information(browser, '来源定位', '请选择一篇笔记。')
        return
    locate_note(browser, mw.col.get_note(selected[0]))


def locate_note(parent, note, direct=False):
    store = Store(Path(mw.pm.profileFolder()))
    identifiers = [tag[len(TAG_PREFIX):] for tag in note.tags if tag.startswith(TAG_PREFIX)]
    if not identifiers:
        identifiers = [uid for uid, record in store.data['notes'].items() if record['nid'] == note.id]
    if len(identifiers) != 1:
        QMessageBox.information(parent, '来源定位', '当前笔记没有唯一的 Markdown 关联。')
        return
    root, syntax = store.data['settings'].get('folder', ''), store.data.get('syntax')
    if direct:
        try:
            loc = choose_location(parent, locate(root, identifiers[0], syntax))
            if loc:
                open_target(loc.path, uid=loc.uid, field=loc.field)
        except (ValueError, OSError) as error:
            QMessageBox.warning(parent, '来源定位', str(error))
    else:
        show_source(parent, root, identifiers[0], syntax)


def review_menu(reviewer, menu):
    note = reviewer.card.note() if reviewer.card else None
    if note and any(tag.startswith(TAG_PREFIX) for tag in note.tags):
        menu.addAction('打开 Markdown 问答', lambda: locate_note(mw, note, direct=True))
        menu.addAction('定位 MD 来源', lambda: locate_note(mw, note))


def add_browser_menu(browser):
    menu = browser.form.menubar.addMenu('Markdown')
    action = QAction('定位 MD 来源', browser)
    action.triggered.connect(lambda: from_browser(browser))
    menu.addAction(action)


def close_all():
    for window in list(_windows):
        window.close()
