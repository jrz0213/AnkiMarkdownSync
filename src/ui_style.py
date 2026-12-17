"""Shared palette-aware presentation for the local sync workspace."""
from aqt.qt import QLabel, QWidget, QVBoxLayout, QPalette, QScrollArea


def heading(layout, title, detail=''):
    label = QLabel(title)
    label.setObjectName('pageTitle')
    layout.addWidget(label)
    if detail:
        caption = QLabel(detail)
        caption.setObjectName('caption')
        caption.setWordWrap(True)
        layout.addWidget(caption)


def section(title):
    frame = QWidget()
    frame.setObjectName('surface')
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 10, 14, 12)
    layout.setSpacing(8)
    if title:
        label = QLabel(title)
        label.setObjectName('sectionTitle')
        layout.addWidget(label)
    return frame, layout


def panel(widget, title):
    frame, layout = section(title)
    layout.addWidget(widget, 1)
    return frame


def field(layout, label, widget):
    caption = QLabel(label)
    caption.setBuddy(widget)
    widget.setAccessibleName(label)
    layout.addWidget(caption)
    layout.addWidget(widget)


def scroll_page(widget):
    scroll = QScrollArea()
    scroll.setObjectName('pageScroll')
    scroll.setWidgetResizable(True)
    scroll.setWidget(widget)
    return scroll


def polish(dialog):
    dark = dialog.palette().color(QPalette.ColorRole.Window).lightness() < 128
    background, surface, border, muted, accent, selected = (
        ('#181c22', '#242a33', '#414b59', '#b7c2d0', '#9bc5ff', '#304962') if dark else
        ('#f1f4f8', '#ffffff', '#c7d1de', '#526176', '#1e56a3', '#deeaff'))
    foreground = '#e3eaf4' if dark else '#192c49'
    dialog.setStyleSheet(f"""
        QDialog, QWidget#settingsPage {{ background: {background}; }}
        QLabel#pageTitle {{ font-size: 24px; font-weight: 600; padding: 2px 0; }}
        QLabel#caption {{ color: {muted}; padding-bottom: 6px; }}
        QLabel#sectionTitle {{ font-weight: 700; padding: 2px 0 4px; }}
        QWidget#surface {{ background: {surface}; border: 1px solid {border}; border-radius: 10px; }}
        QPushButton {{ padding: 7px 14px; border: 1px solid {border}; border-radius: 6px; }}
        QPushButton:hover {{ border-color: {accent}; background: {selected}; }}
        QPushButton:focus, QLineEdit:focus, QPlainTextEdit:focus,
        QTreeWidget:focus, QTableWidget:focus, QListWidget:focus {{ border: 1px solid {accent}; }}
        QPushButton#primary:focus {{ border: 2px solid {foreground}; }}
        QPushButton#primary {{ background: {accent}; color: {'#17202d' if dark else '#ffffff'}; border: none; font-weight: 600; }}
        QPushButton:disabled {{ color: {muted}; background: {background}; border: 1px solid {border}; }}
        QPushButton#primary:disabled {{ color: {muted}; background: {background}; border: 1px solid {border}; }}
        QLabel#status {{ color: {muted}; padding: 4px 0; }}
        QScrollArea#pageScroll {{ border: none; background: transparent; }}
        QTabWidget::pane {{ border: none; border-top: 1px solid {border}; }}
        QTabBar::tab {{ padding: 9px 18px; border: 1px solid transparent; }}
        QTabBar::tab:selected {{ color: {accent}; font-weight: 700; border-bottom: 2px solid {accent}; }}
        QTabBar::tab:focus {{ border: 1px solid {accent}; }}
        QLineEdit {{ min-height: 28px; padding: 2px 8px; border: 1px solid {border}; border-radius: 5px; }}
        QComboBox {{ min-height: 30px; }}
        QPlainTextEdit, QListWidget, QTableWidget, QTreeWidget {{ border: 1px solid {border}; border-radius: 6px; selection-background-color: {selected}; selection-color: {foreground}; }}
        QHeaderView::section {{ padding: 8px; border: none; border-bottom: 1px solid {border}; background: {surface}; }}
        QTableWidget::item:selected, QListWidget::item:selected {{ background: {selected}; color: {foreground}; }}
        QListWidget::item {{ padding: 7px; }}
        QTreeWidget::item {{ min-height: 40px; }}
        QTableWidget {{ gridline-color: {border}; }}
        QSplitter::handle {{ background: {background}; width: 8px; height: 8px; }}
        QCheckBox {{ spacing: 7px; padding: 3px; }}
    """)
    layout = dialog.layout()
    if layout:
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
