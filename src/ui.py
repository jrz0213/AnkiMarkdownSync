"""One review window for configuration, differences and sync decisions."""
from __future__ import annotations

from pathlib import Path
import traceback

from aqt import mw
from aqt.qt import (
    Qt, QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QLineEdit,
    QPushButton, QComboBox, QCheckBox, QFileDialog, QMessageBox, QTableWidget,
    QTableWidgetItem, QHeaderView, QSplitter, QPlainTextEdit, QTimer,
    QDialogButtonBox, QDesktopServices, QUrl, QAbstractItemView, QWidget, QApplication, QTabWidget,
)
from .callout import mapped_fields
from .parser import Entry, render_entry
from .anki_adapter import AnkiAdapter
from .engine import Engine, SchemaChanged
from .storage import Store, atomic_write
from .profiles import save_profile, syntax_settings
import json
from .ui_style import heading, panel, polish, scroll_page, section


class NoWheelCombo(QComboBox):
    def wheelEvent(self, event):
        event.ignore()


def sample(model, deck, tags, profile_name='', syntax=None, values=None):
    syntax = syntax_settings(syntax)
    config = ('class=' + json.dumps(profile_name, ensure_ascii=False)) if profile_name else (
        'deck=' + json.dumps(deck, ensure_ascii=False) + ' note_type=' + json.dumps(model['name'], ensure_ascii=False)
        + ' tags=' + json.dumps(tags, ensure_ascii=False))
    values = values or {}
    if values.get('qa_format') == 'callout':
        names = [field['name'] for field in model['flds']]
        title, body = mapped_fields(names, values)
        fields = dict.fromkeys(names, '')
        fields.update({title: '在这里填写问题。', body: '在这里填写答案。'})
        settings = dict(values, callout_title=title, callout_body=body)
        if profile_name:
            settings['class'] = profile_name
        entry = Entry(0, 0, fields, settings, '', format='callout')
        local = ''
        if not profile_name:
            local_values = dict(deck=deck, note_type=model['name'], tags=tags, callout_title=title, callout_body=body)
            local = '```fastcm\n' + '\n'.join(k + '=' + v for k, v in local_values.items()) + '\n```\n\n'
        return '#### 材料标题\n\n在这里填写材料。\n\n' + local + render_entry(entry, fields, {}, syntax)
    fields = '\n\n'.join(field['name'] + '：' for field in model['flds'])
    return ('#### 材料标题\n\n在这里填写材料。\n\n``' + syntax['start'] + ' ' + config + '``\n\n'
            '##### 问答\n\n' + fields + '\n\n``' + syntax['end'] + '``\n')


class ConfigurationDialog(QDialog):
    def __init__(self, parent, values, profile=None):
        super().__init__(parent)
        self.setWindowTitle('命名配置' if profile is not None else '语法与填空设置')
        self.resize(600, 640)
        self.profile = profile
        self.parent_sync = parent
        layout = QVBoxLayout(self)
        heading(layout, self.windowTitle())
        form = QGridLayout()
        row = 0
        self.name = QLineEdit(profile.get('name', '') if profile is not None else '')
        if profile is not None:
            form.addWidget(QLabel('配置名称'), row, 0)
            form.addWidget(self.name, row, 1)
            row += 1
        self.model = NoWheelCombo()
        for model in parent.adapter.models():
            self.model.addItem(model['name'], model['id'])
        index = self.model.findData(values.get('mid', parent.model.currentData()))
        self.model.setCurrentIndex(max(index, 0))
        self.deck = NoWheelCombo()
        self.deck.setEditable(True)
        self.deck.addItems(sorted(item.name for item in mw.col.decks.all_names_and_ids()))
        self.deck.setCurrentText(values.get('deck', parent.deck.currentText()))
        self.tags = QLineEdit(values.get('tags', parent.tags.text()))
        if profile is not None:
            for label, widget in [('笔记类型', self.model), ('目标牌组', self.deck), ('标签', self.tags)]:
                form.addWidget(QLabel(label), row, 0)
                form.addWidget(widget, row, 1)
                row += 1
        from .cloze import enabled
        self.highlight = QCheckBox('将高亮转换为填空')
        self.highlight.setChecked(enabled(values))
        form.addWidget(self.highlight, row, 0, 1, 2)
        row += 1
        self.field = NoWheelCombo()
        self.qa_format = NoWheelCombo()
        self.qa_format.addItem('字段列表', 'fields')
        self.qa_format.addItem('Obsidian 问答 Callout', 'callout')
        self.qa_format.setCurrentIndex(max(0, self.qa_format.findData(values.get('qa_format', 'fields'))))
        self.callout_title = NoWheelCombo()
        self.callout_body = NoWheelCombo()
        for label, widget in [('新建问答格式', self.qa_format), ('Callout 标题字段', self.callout_title),
                              ('Callout 正文字段', self.callout_body)]:
            form.addWidget(QLabel(label), row, 0)
            form.addWidget(widget, row, 1)
            row += 1
        def refresh_fields(*args):
            selected = self.field.currentText() or values.get('cloze_field', '')
            self.field.clear()
            model = parent.adapter.model(model_id=self.model.currentData())
            names = [item['name'] for item in model['flds']]
            self.field.addItems(names)
            for combo, key, default in [(self.callout_title, 'callout_title', 0), (self.callout_body, 'callout_body', 1)]:
                choice = combo.currentText() or values.get(key, '')
                combo.clear()
                combo.addItems(names)
                combo.setCurrentIndex(names.index(choice) if choice in names else default)
            if selected:
                self.field.setCurrentText(selected)
        self.model.currentIndexChanged.connect(refresh_fields)
        refresh_fields()
        self.mode = NoWheelCombo()
        self.mode.addItem('分别挖空（每处一张卡）', 'separate')
        self.mode.addItem('同时挖空（一张卡隐藏多处）', 'same')
        self.mode.setCurrentIndex(max(0, self.mode.findData(values.get('cloze_mode', 'separate'))))
        self.highlight_marker = QLineEdit(values.get('highlight_marker', '=='))
        for label, widget in [('填空字段', self.field), ('挖空方式', self.mode), ('高亮标记', self.highlight_marker)]:
            form.addWidget(QLabel(label), row, 0)
            form.addWidget(widget, row, 1)
            row += 1
        self.markers = {}
        if profile is None:
            syntax = syntax_settings(parent.store.data.get('syntax'))
            for key, label in [('start', '开始标记'), ('end', '结束标记'), ('read', '阅读进度标记')]:
                control = QLineEdit(syntax[key])
                form.addWidget(QLabel(label), row, 0)
                form.addWidget(control, row, 1)
                self.markers[key] = control
                row += 1
            self.cloze_paragraph = QLineEdit((parent.store.data.get('syntax') or {}).get('cloze_paragraph', '#anki-cloze'))
            form.addWidget(QLabel('填空段落末尾标记'), row, 0)
            form.addWidget(self.cloze_paragraph, row, 1)
        form_page = QWidget()
        form_page.setLayout(form)
        layout.addWidget(scroll_page(form_page), 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        polish(self)

    def validate(self):
        try:
            if self.profile is not None and not self.name.text().strip():
                raise ValueError('请填写配置名称。')
            model = self.parent_sync.adapter.model(model_id=self.model.currentData())
            if self.qa_format.currentData() == 'callout' and (
                    not self.callout_body.currentText() or self.callout_title.currentText() == self.callout_body.currentText()):
                raise ValueError('请选择两个不同的字段，分别作为标题和正文。')
            if self.highlight.isChecked() and model.get('type') != 1:
                raise ValueError('请先选择 Anki 填空笔记类型。')
            if not self.highlight_marker.text() or any(char.isspace() or char in '`<>{}' for char in self.highlight_marker.text()):
                raise ValueError('请填写有效的高亮标记。')
            if self.markers:
                old = syntax_settings(self.parent_sync.store.data.get('syntax'))
                new = {key: widget.text().strip() for key, widget in self.markers.items()}
                new['aliases'] = {key: sorted(set(old['aliases'][key]) | {old[key]}) for key in self.markers}
                syntax_settings(dict(new, cloze_paragraph=self.cloze_paragraph.text().strip()))
        except ValueError as error:
            QMessageBox.warning(self, '配置', str(error))
            return
        self.accept()

    def values(self):
        return {'mid': self.model.currentData(), 'note_type': self.model.currentText(),
                'qa_format': self.qa_format.currentData(), 'callout_title': self.callout_title.currentText(),
                'callout_body': self.callout_body.currentText(), 'deck': self.deck.currentText(), 'tags': self.tags.text(),
                'highlight_to_cloze': self.highlight.isChecked(), 'cloze_field': self.field.currentText(),
                'cloze_mode': self.mode.currentData(), 'highlight_marker': self.highlight_marker.text()}


class SyncDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent or mw)
        self.setWindowTitle('Markdown ↔ Anki 同步 · 测试版')
        self.resize(1100, 780)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.store = Store(Path(mw.pm.profileFolder()))
        self.adapter = AnkiAdapter(mw.col)
        self.engine = Engine(self.adapter, self.store)
        self.busy = False
        self.rows = []
        self.cloud_syncing = False
        self.review_ready = False
        self.updating_checks = False
        self.decisions = {}
        self.field_controls = {}
        self.missing_files = {}
        settings = self.store.data['settings']
        outer = QVBoxLayout(self)
        outer.setSpacing(10)
        heading(outer, 'Markdown / Anki')
        workspace, folder_line = section('')
        folder_row = QHBoxLayout()
        folder_line.addLayout(folder_row)
        self.folder = QLineEdit(settings.get('folder', ''))
        folder_label = QLabel('Markdown 文件夹')
        folder_label.setBuddy(self.folder)
        self.folder.setAccessibleName(folder_label.text())
        folder_row.addWidget(folder_label)
        folder_row.addWidget(self.folder, 1)
        browse = QPushButton('选择文件夹')
        browse.clicked.connect(self.choose_folder)
        folder_row.addWidget(browse)
        outer.addWidget(workspace)

        self.pages = QTabWidget()
        outer.addWidget(self.pages, 1)
        sync_page, create_page, settings_page = QWidget(), QWidget(), QWidget()
        sync_layout = QVBoxLayout(sync_page)
        create_layout = QVBoxLayout(create_page)
        settings_page.setObjectName('settingsPage')
        settings_layout = QVBoxLayout(settings_page)
        self.pages.addTab(sync_page, '同步核对')
        self.pages.addTab(create_page, '制卡')
        self.pages.addTab(scroll_page(settings_page), '设置')
        setup, setup_layout = section('默认去向')
        settings_layout.addWidget(setup)
        config = QGridLayout()
        self.model = NoWheelCombo()
        for model in sorted(self.adapter.models(), key=lambda model: model['name']):
            self.model.addItem(model['name'], model['id'])
        selected = self.model.findData(settings.get('mid'))
        if selected >= 0:
            self.model.setCurrentIndex(selected)
        self.deck = NoWheelCombo()
        self.deck.setEditable(True)
        self.deck.addItems(sorted(item.name for item in mw.col.decks.all_names_and_ids()))
        self.deck.setCurrentText(settings.get('deck', 'Default'))
        self.tags = QLineEdit(settings.get('tags', ''))
        for index, (label, control) in enumerate([('默认笔记类型', self.model), ('默认牌组', self.deck), ('默认标签', self.tags)]):
            config.addWidget(QLabel(label), 0, index * 2)
            config.addWidget(control, 0, index * 2 + 1)
            config.setColumnStretch(index * 2 + 1, 1)
        setup_layout.addLayout(config)
        profiles_line = QHBoxLayout()
        profiles_line.addWidget(QLabel('命名配置 / 模板引用'))
        self.profile = NoWheelCombo()
        self.refresh_profiles(settings.get('profile', ''))
        profiles_line.addWidget(self.profile, 1)
        for label, handler in [('新增配置', lambda: self.edit_profile(True)),
                               ('编辑 / 重命名', lambda: self.edit_profile(False)),
                               ('语法与填空设置', self.edit_behavior)]:
            button = QPushButton(label)
            button.clicked.connect(handler)
            profiles_line.addWidget(button)
        profiles_section, profiles_layout = section('命名配置与语法')
        profiles_layout.addLayout(profiles_line)
        settings_layout.addWidget(profiles_section)
        filters = QGridLayout()
        self.include_regex = QLineEdit(settings.get('include_regex', ''))
        self.exclude_regex = QLineEdit(settings.get('exclude_regex', ''))
        for row, (label, widget) in enumerate([('仅包含（正则）', self.include_regex), ('排除（正则）', self.exclude_regex)]):
            widget.setPlaceholderText('匹配相对路径，留空不过滤，例如 ^物理/ 或 (^|/)草稿/')
            widget.textEdited.connect(self.invalidate)
            filters.addWidget(QLabel(label), row, 0)
            filters.addWidget(widget, row, 1)
        self.path_rules = settings.get('path_rules', '')
        routing = QPushButton('文件路径规则')
        routing.clicked.connect(self.edit_path_rules)
        filters.addWidget(routing, 2, 1)
        filter_section, filter_layout = section('扫描范围与路径规则')
        filter_layout.addLayout(filters)
        settings_layout.addWidget(filter_section)
        self.behavior = settings.get('behavior', {})
        controls = QHBoxLayout()
        self.scan_button = QPushButton('扫描变更')
        self.scan_button.clicked.connect(lambda: self.scan(False))
        controls.addWidget(self.scan_button)
        self.auto = QCheckBox('自动扫描')
        self.auto.setToolTip('自动刷新变更列表，写入仍需确认。')
        controls.addWidget(self.auto)
        self.changes_only = QCheckBox('只显示变化的 QA')
        self.changes_only.setChecked(settings.get('changes_only', True))
        controls.addWidget(self.changes_only)
        controls.addStretch()
        for label, handler in [('定位 MD 来源', self.locate_current), ('AI 补齐当前 QA', self.fill_current)]:
            button = QPushButton(label)
            button.clicked.connect(handler)
            controls.addWidget(button)
        sync_layout.addLayout(controls)
        bar = QHBoxLayout()
        self.queue = NoWheelCombo()
        self.queue.addItems(['全部任务', '待导入', '更新与其他处理', '仅看冲突'])
        self.queue.currentIndexChanged.connect(self.apply_filter)
        bar.addWidget(self.queue)
        for title, checked in [('全选可执行项', True), ('取消全选', False)]:
            action = QPushButton(title)
            action.clicked.connect(lambda _, value=checked: self.check_visible(value))
            bar.addWidget(action)
        self.overview = QLabel()
        bar.addWidget(self.overview, 1)
        sync_layout.addLayout(bar)

        for title, detail, action, handler in [
                ('待制作 · 章节检查', '先核对正文、已有 QA 和目标牌组，再勾选章节生成草稿。', '检查章节', self.open_chapters),
                ('待导入 · Markdown → Anki', '扫描已有 QA，核对内容与去向，仅导入勾选的新增笔记。', '查看待导入', self.open_imports),
                ('标记材料制卡', '处理以 #anki 标记的段落，直接建草稿或交给 AI。', '扫描材料', self.open_materials),
                ('新建 Markdown 模板', '按命名配置或文件路径规则生成可填写的模板。', '创建模板', self.create_template)]:
            card, body = section(title)
            line = QHBoxLayout()
            caption = QLabel(detail)
            caption.setWordWrap(True)
            line.addWidget(caption, 1)
            launch = QPushButton(action)
            launch.setMinimumWidth(104)
            launch.clicked.connect(handler)
            line.addWidget(launch)
            body.addLayout(line)
            create_layout.addWidget(card)
        create_layout.addStretch()

        tools, tool_layout = section('AI 与本地记录')
        tool_bar = QHBoxLayout()
        for label, handler in [('AI 设置', self.open_ai_settings), ('打开同步记录与备份', self.open_backups)]:
            button = QPushButton(label)
            button.clicked.connect(handler)
            tool_bar.addWidget(button)
        tool_bar.addStretch()
        tool_layout.addLayout(tool_bar)
        settings_layout.addWidget(tools)
        settings_layout.addStretch()
        save_bar = QHBoxLayout()
        self.settings_status = QLabel()
        self.settings_status.setObjectName('status')
        self.settings_status.setWordWrap(True)
        save_bar.addWidget(self.settings_status, 1)
        save_settings = QPushButton('保存同步设置')
        save_settings.setObjectName('primary')
        save_settings.clicked.connect(self.save_from_settings)
        save_bar.addWidget(save_settings)
        settings_layout.addLayout(save_bar)
        splitter = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['勾选 · 文件 / 笔记', '状态', '冲突字段', '处理方式'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self.show_difference)
        self.table.itemChanged.connect(self.check_changed)
        self.table.cellDoubleClicked.connect(self.open_source)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(44)
        splitter.addWidget(panel(self.table, '变更记录'))
        comparison = QSplitter(Qt.Orientation.Horizontal)
        self.md_text = QPlainTextEdit()
        self.anki_text = QPlainTextEdit()
        self.md_text.setReadOnly(True)
        self.anki_text.setReadOnly(True)
        self.md_text.setPlaceholderText('选择笔记查看 Markdown 内容')
        self.anki_text.setPlaceholderText('Anki 对应内容')
        comparison.addWidget(panel(self.md_text, 'Markdown · 本地文件'))
        self.base_text = QPlainTextEdit()
        self.base_text.setReadOnly(True)
        self.baseline = panel(self.base_text, '上次同步 · 共同版本')
        comparison.addWidget(self.baseline)
        self.baseline.hide()
        comparison.addWidget(panel(self.anki_text, 'Anki · 当前笔记'))
        splitter.addWidget(comparison)
        splitter.setSizes([300, 340])
        sync_layout.addWidget(splitter, 1)
        self.status = QLabel('选择文件夹后扫描。文件内的 fastcm 配置可以覆盖默认设置。')
        self.status.setWordWrap(True)
        self.status.setObjectName('status')
        bottom = QHBoxLayout()
        self.apply_button = QPushButton('执行本次同步')
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.apply)
        self.apply_button.setObjectName('primary')
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.apply_button)
        sync_layout.addLayout(bottom)
        polish(self)
        self.timer = QTimer(self)
        self.timer.setInterval(4000)
        self.timer.timeout.connect(self.tick)
        self.auto.toggled.connect(self.toggle_auto)
        self.folder.textEdited.connect(self.invalidate)
        self.model.currentIndexChanged.connect(self.invalidate)
        self.deck.currentTextChanged.connect(self.invalidate)
        self.tags.textEdited.connect(self.invalidate)
        self.profile.currentIndexChanged.connect(self.invalidate)
        self.changes_only.toggled.connect(self.apply_filter)

    def open_imports(self):
        self.pages.setCurrentIndex(0)
        self.queue.setCurrentIndex(1)
        self.scan(False)

    @staticmethod
    def pending_import(job):
        return job.in_scope and job.status == '新增到 Anki'

    def apply_filter(self, *args):
        for row, job in enumerate(self.rows):
            hidden = self.changes_only.isChecked() and (not job.in_scope or job.status == '已同步')
            if self.queue.currentIndex() == 1:
                hidden = not self.pending_import(job)
            elif self.queue.currentIndex() == 2:
                hidden = hidden or self.pending_import(job)
            elif self.queue.currentIndex() == 3:
                hidden = hidden or not job.conflicts
            if job.missing_file and self.missing_files[job.path][0].uid != job.uid:
                hidden = True
            self.table.setRowHidden(row, hidden)
        self.store.data['settings']['changes_only'] = self.changes_only.isChecked()
        if self.table.currentRow() >= 0 and self.table.isRowHidden(self.table.currentRow()):
            self.table.setCurrentCell(-1, -1)
            self.baseline.hide()
            self.md_text.clear()
            self.anki_text.clear()
        self.update_overview()

    def check_changed(self, item):
        if self.busy or self.updating_checks or item.column() != 0:
            return
        row = item.row()
        combo = self.decisions[self.rows[row].uid]
        if item.checkState() == Qt.CheckState.Checked and combo.currentData() == 'skip':
            if combo.findData('auto') >= 0:
                combo.setCurrentIndex(combo.findData('auto'))
            elif combo.findData('fields') >= 0:
                combo.setCurrentIndex(combo.findData('fields'))
        if not self.actionable(self.review_choices()[self.rows[row].uid]):
            if item.checkState() == Qt.CheckState.Checked:
                item.setCheckState(Qt.CheckState.Unchecked)
                self.status.setText('请先在右侧选择处理方式或指定冲突字段的内容来源。')
        self.update_overview()

    def decision_changed(self, row):
        if self.busy:
            return
        uid = self.rows[row].uid
        choice = self.decisions[uid].currentData()
        ready = choice != 'skip' and (choice != 'fields' or any(
            picker.currentData() != 'skip' for picker in self.field_controls[uid].values()))
        self.table.item(row, 0).setCheckState(Qt.CheckState.Checked if ready else Qt.CheckState.Unchecked)
        self.update_overview()

    def check_visible(self, checked):
        choices = self.review_choices()
        self.updating_checks = True
        try:
            for row, job in enumerate(self.rows):
                if self.table.isRowHidden(row):
                    continue
                item = self.table.item(row, 0)
                if not item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                    continue
                if checked and not self.actionable(choices[job.uid]):
                    continue
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        finally:
            self.updating_checks = False
        self.update_overview()

    @staticmethod
    def actionable(choice):
        return any(v != 'skip' for v in choice.values()) if isinstance(choice, dict) else choice != 'skip'

    def selected_choices(self):
        choices = self.review_choices()
        for row, job in enumerate(self.rows):
            if (self.table.isRowHidden(row) or self.table.item(row, 0).checkState() != Qt.CheckState.Checked
                    or not self.actionable(choices[job.uid])):
                choices[job.uid] = 'skip'
        return choices

    def update_overview(self):
        choices = self.selected_choices()
        pending = sum(self.pending_import(job) for job in self.rows)
        selected = [job for job in self.rows if choices[job.uid] != 'skip']
        added = sum(self.pending_import(job) for job in selected)
        if self.queue.currentIndex() in (2, 3):
            total = sum(not self.table.isRowHidden(i) and job.in_scope and not job.missing_file
                        and job.status != '已同步' for i, job in enumerate(self.rows))
            self.overview.setText(f'待处理 {total} 项  ·  本次处理 {len(selected)} 项  ·  暂缓 {total-len(selected)} 项')
        else:
            self.overview.setText(f'待导入 {pending} 篇  ·  本次导入 {added} 篇  ·  暂不导入 {pending-added} 篇  ·  其他处理 {len(selected)-added} 项')
        verb = '导入' if self.queue.currentIndex() == 1 else '同步'
        self.apply_button.setText(f'确认{verb}所选（{len(selected)}）')
        self.apply_button.setEnabled(self.review_ready and bool(selected))

    def locate_current(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.rows):
            self.open_source(row, 0)

    def open_chapters(self):
        from .chapters_ui import ChaptersDialog
        dialog = ChaptersDialog(self)
        self.material_dialog = dialog
        try:
            dialog.exec()
        finally:
            self.material_dialog = None
            dialog.deleteLater()
        if dialog.wrote_drafts:
            self.pages.setCurrentIndex(0)
            self.queue.setCurrentIndex(1)
        if mw.col and Path(mw.pm.profileFolder()).resolve() == self.store.root.parent.resolve():
            self.scan(False)

    def open_materials(self):
        from .drafting_ui import MaterialsDialog
        dialog = MaterialsDialog(self)
        self.material_dialog = dialog
        dialog.exec()
        self.material_dialog = None
        dialog.deleteLater()
        if dialog.wrote_drafts:
            self.pages.setCurrentIndex(0)
            self.queue.setCurrentIndex(1)
        if mw.col and Path(mw.pm.profileFolder()).resolve() == self.store.root.parent.resolve():
            self.scan(False)

    def fill_current(self):
        row = self.table.currentRow()
        if not (0 <= row < len(self.rows)) or not self.rows[row].entry or not self.rows[row].in_scope:
            QMessageBox.information(self, '补齐 QA', '请选择阅读范围内的一篇 QA。')
            return
        from .drafting_ui import MaterialsDialog
        dialog = MaterialsDialog(self, self.rows[row])
        self.material_dialog = dialog
        dialog.exec()
        self.material_dialog = None
        dialog.deleteLater()
        if mw.col and Path(mw.pm.profileFolder()).resolve() == self.store.root.parent.resolve():
            self.scan(False)

    def open_ai_settings(self):
        from .ai_ui import AISettingsDialog
        dialog = AISettingsDialog(self, self.store)
        dialog.exec()
        dialog.deleteLater()

    def refresh_profiles(self, selected=''):
        self.profile.clear()
        self.profile.addItem('使用当前默认设置', '')
        for uid, item in self.store.data.get('profiles', {}).items():
            self.profile.addItem(item['name'], uid)
        self.profile.setCurrentIndex(max(0, self.profile.findData(selected)))

    def edit_profile(self, create):
        profiles = self.store.data.setdefault('profiles', {})
        uid = '' if create else self.profile.currentData()
        if not create and not uid:
            QMessageBox.information(self, '配置', '请先选择命名配置。')
            return
        original = profiles.get(uid, {})
        dialog = ConfigurationDialog(self, original.get('values', {**self.defaults(), 'mid': self.model.currentData()}), original)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                uid = save_profile(profiles, dialog.name.text(), dialog.values(), uid or None)
                self.store.save()
                self.refresh_profiles(uid)
                self.invalidate()
            except ValueError as error:
                QMessageBox.warning(self, '配置', str(error))

        dialog.deleteLater()

    def edit_behavior(self):
        dialog = ConfigurationDialog(self, {**self.defaults(), 'mid': self.model.currentData()})
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.behavior = {key: value for key, value in dialog.values().items()
                             if key in {'highlight_to_cloze', 'cloze_field', 'cloze_mode', 'highlight_marker', 'qa_format', 'callout_title', 'callout_body'}}
            old = syntax_settings(self.store.data.get('syntax'))
            new = {key: control.text().strip() for key, control in dialog.markers.items()}
            new['aliases'] = {key: sorted(set(old['aliases'][key]) | {old[key]}) for key in dialog.markers}
            self.store.data['syntax'] = dict(syntax_settings(new), cloze_paragraph=dialog.cloze_paragraph.text().strip())
            self.invalidate()
            self.save_settings()

        dialog.deleteLater()

    def invalidate(self, *args):
        self.review_ready = False
        self.apply_button.setEnabled(False)
        self.auto.setChecked(False)

    def toggle_auto(self, checked):
        if checked:
            self.timer.start()
            self.tick()
        else:
            self.timer.stop()

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, '选择 Markdown 文件夹', self.folder.text())
        if path:
            self.folder.setText(path)
            self.invalidate()
            self.scan(False)

    def defaults(self):
        values = {'note_type': self.model.currentText(), 'deck': self.deck.currentText().strip(),
                  'tags': self.tags.text().strip(), **self.behavior}
        return values

    def edit_path_rules(self):
        from .scanning import PathRules
        dialog = QDialog(self)
        dialog.setWindowTitle('文件路径规则')
        dialog.resize(590, 360)
        layout = QVBoxLayout(dialog)
        heading(layout, dialog.windowTitle())
        hint = QLabel('每行一条规则。路径相对于当前文件夹。忽略优先，配置规则按顺序采用第一条。')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        editor = QPlainTextEdit(self.path_rules)
        editor.setPlaceholderText('/课程/物理/ => 物理\n草稿*/ => 忽略\n**/*单词.md => 英语')
        layout.addWidget(editor, 1)
        editor.setAccessibleName('文件路径规则')
        error_label = QLabel()
        error_label.setWordWrap(True)
        layout.addWidget(error_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)

        def save():
            previous = self.path_rules
            self.path_rules = editor.toPlainText().strip()
            try:
                PathRules({'path_rules': self.path_rules}, self.store.data.get('profiles', {}))
                self.save_settings()
            except (ValueError, OSError) as error:
                self.path_rules = previous
                error_label.setText(str(error))
                return
            self.invalidate()
            dialog.accept()

        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        polish(dialog)
        dialog.exec()
        dialog.deleteLater()

    def path_configuration(self, path, fallback):
        from .scanning import PathRules
        from .profiles import resolve
        profiles = self.store.data.get('profiles', {})
        rules = PathRules({'path_rules': self.path_rules}, profiles)
        root = Path(self.folder.text()).expanduser().resolve()
        path = Path(path).resolve()
        relative = path.relative_to(root).as_posix()
        if rules.ignored(relative):
            raise ValueError('文件已被路径规则忽略：' + relative)
        target = rules.profile(relative) or fallback
        config = resolve(self.defaults(), {'class': target} if target else {}, profiles)
        if config.get('profile_uuid'):
            config['class'] = profiles[config['profile_uuid']]['name']
        return config, self.engine.resolve_model(config, {})

    def save_from_settings(self):
        try:
            self.save_settings()
        except (ValueError, OSError) as error:
            self.settings_status.setText(str(error))
        else:
            self.settings_status.setText('设置已保存。')

    def save_settings(self):
        from .scanning import compile_filters
        rules = {'include_regex': self.include_regex.text(), 'exclude_regex': self.exclude_regex.text(),
                 'path_rules': self.path_rules}
        compile_filters(rules)
        self.store.data['settings'] = {'folder': self.folder.text(), 'mid': self.model.currentData(),
                                       'deck': self.deck.currentText(), 'tags': self.tags.text()}
        self.store.data['settings'].update(rules)
        self.store.data['settings'].update({'profile': self.profile.currentData(), 'behavior': self.behavior})
        self.store.data['settings']['changes_only'] = self.changes_only.isChecked()
        self.store.save()

    def map_fields(self, error):
        dialog = QDialog(self)
        dialog.setWindowTitle('确认字段对应关系')
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel('请将旧字段对应到当前字段。选择会应用于该笔记类型。'))
        form = QGridLayout()
        controls = {}
        row = 0
        for change in error.changes:
            model = self.adapter.model(model_id=change.mid)
            form.addWidget(QLabel(model['name']), row, 0, 1, 2)
            row += 1
            for name in change.old_fields:
                if name in change.new_fields:
                    continue
                form.addWidget(QLabel(name), row, 0)
                combo = NoWheelCombo()
                combo.addItems(change.new_fields)
                renamed = [name for name in change.new_fields if name not in change.old_fields]
                if len(renamed) == 1:
                    combo.setCurrentText(renamed[0])
                form.addWidget(combo, row, 1)
                controls[(change.mid, name)] = combo
                row += 1
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        result = dialog.exec()
        dialog.deleteLater()
        if result != QDialog.DialogCode.Accepted:
            return False
        for change in error.changes:
            values = {name: combo.currentText() for (mid, name), combo in controls.items() if mid == change.mid}
            retained = set(change.old_fields) & set(change.new_fields)
            if len(set(values.values())) != len(values) or retained.intersection(values.values()):
                raise ValueError('字段映射存在覆盖，请先为要保留的内容添加独立字段，再重新扫描。')
            self.store.data['mappings'].setdefault(str(change.mid), {}).update(values)
        self.store.save()
        return True

    def cloud_state(self, running):
        self.cloud_syncing = running
        self.review_ready = False
        self.apply_button.setEnabled(False)
        self.scan_button.setEnabled(not running)
        self.pages.setEnabled(not running)
        if running:
            self.status.setText('Anki 正在同步，已暂停同步核对页写入。')
            return
        if mw.col is not self.adapter.col:
            self.auto.setChecked(False)
            self.status.setText('集合已更换，请关闭并重新打开同步窗口。')
            self.cloud_syncing = True
            return
        if self.folder.text().strip() and self.scan(True):
            self.status.setText('Anki 同步后已重新核对。' + self.status.text())
        elif not self.folder.text().strip():
            self.status.setText('请选择 Markdown 文件夹。')

    def scan(self, automatic=False):
        if self.cloud_syncing or self.busy or not mw.col:
            return False
        self.busy = True
        self.review_ready = False
        self.apply_button.setEnabled(False)
        try:
            self.save_settings()
            try:
                jobs = self.engine.scan(self.folder.text(), self.defaults())
            except SchemaChanged as error:
                if automatic:
                    raise ValueError('字段结构有变化，请关闭自动同步，点击扫描并核对。')
                if not self.map_fields(error):
                    return False
                jobs = self.engine.scan(self.folder.text(), self.defaults())
            saved_choices = self.review_choices()
            checked = {job.uid: self.table.item(row, 0).checkState() for row, job in enumerate(self.rows)}
            old_reviews = self.engine.review_items(self.rows)
            new_reviews = self.engine.review_items(jobs)
            prior = {job.uid: (job.path, job.status, value) for job, value in old_reviews.values()}
            stable = {job.uid for job, value in new_reviews.values()
                      if prior.get(job.uid) == (job.path, job.status, value)}
            selected = self.table.currentRow()
            selected_uid = self.rows[selected].uid if 0 <= selected < len(self.rows) else None
            if automatic and len(jobs) == len(self.rows) and len(stable) == len(jobs) and all(
                    (left.uid, left.status) == (right.uid, right.status) for left, right in zip(self.rows, jobs)):
                self.rows = jobs
                self.review_ready = True
                self.update_overview()
                return True
            self.rows = jobs
            self.populate()
            for row, job in enumerate(jobs):
                combo = self.decisions[job.uid]
                choice = saved_choices.get(job.uid) if job.uid in stable else None
                if isinstance(choice, dict):
                    for name, control in self.field_controls.get(job.uid, {}).items():
                        side = choice.get(name, 'skip')
                        control.setCurrentIndex(max(0, control.findData(side)))
                    choice = 'fields'
                index = combo.findData(choice)
                if index >= 0:
                    combo.setCurrentIndex(index)
                if job.uid in stable and job.uid in checked and job.status != '已同步':
                    self.table.item(row, 0).setCheckState(checked[job.uid])
                if job.uid == selected_uid and not self.table.isRowHidden(row):
                    self.table.selectRow(row)
            changes = sum(job.in_scope and job.status != '已同步' for job in jobs)
            conflicts = sum(bool(job.conflicts) for job in jobs)
            unread = sum(not job.in_scope for job in jobs)
            self.status.setText(f'共 {len(jobs)} 篇笔记，{changes} 项变化，{conflicts} 项需要处理，{unread} 篇在阅读或过滤范围外。')
            self.review_ready = True
            self.update_overview()
            return True
        except Exception as error:
            self.report(error, automatic)
            self.apply_button.setEnabled(False)
            return False
        finally:
            self.busy = False

    def review_choices(self):
        choices = {}
        for uid, combo in self.decisions.items():
            choices[uid] = ({name: control.currentData() for name, control in self.field_controls[uid].items()}
                            if combo.currentData() == 'fields' else combo.currentData())
        return choices

    def populate(self):
        self.baseline.hide()
        self.md_text.clear()
        self.anki_text.clear()
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.rows))
        self.field_controls = {}
        self.missing_files = {}
        for job in self.rows:
            if job.missing_file:
                self.missing_files.setdefault(job.path, []).append(job)
        self.decisions = {}
        for row, job in enumerate(self.rows):
            title = next(iter(job.entry.fields.values()), '')[:65].replace('\n', ' ') if job.entry else job.uid[:8]
            relative = str(job.path.relative_to(self.engine.root))
            if job.missing_file:
                cells = [relative, job.status, f'{len(self.missing_files[job.path])} 篇关联笔记']
            else:
                cells = [relative + ' · ' + title, job.status, '、'.join(job.conflicts)]
            for column, value in enumerate(cells):
                self.table.setItem(row, column, QTableWidgetItem(value))
            item = self.table.item(row, 0)
            if job.in_scope and not job.missing_file and job.status != '已同步':
                if job.entry:
                    item.setText(cells[0] + f"    →    {job.deck} · {job.model['name']}")
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Unchecked)
            else:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            combo = NoWheelCombo()
            if job.status == '已同步':
                choices = [('无变化', 'skip')]
            elif not job.in_scope:
                choices = [('阅读范围外，保留', 'skip')]
            elif job.missing_file:
                choices = [('等待找回文件', 'skip')]
            elif not job.entry:
                choices = [('暂不处理', 'skip'), ('删除对应 Anki 笔记', 'delete_anki'), ('解除关联，保留 Anki', 'unlink')]
            elif job.record and not job.current:
                choices = [('暂不处理', 'skip'), ('重新创建 Anki 笔记', 'md'), ('从 MD 删除对应问答', 'remove_md')]
            elif job.conflicts:
                choices = [('逐字段处理', 'fields'), ('暂不处理', 'skip')]
                section = QWidget()
                grid = QGridLayout(section)
                grid.setContentsMargins(4, 3, 4, 3)
                self.field_controls[job.uid] = {}
                for index, name in enumerate(job.conflicts):
                    grid.addWidget(QLabel(name), index, 0)
                    picker = NoWheelCombo()
                    for label, side in [('暂缓', 'skip'), ('采用 MD', 'md'), ('采用 Anki', 'anki')]:
                        picker.addItem(label, side)
                    grid.addWidget(picker, index, 1)
                    self.field_controls[job.uid][name] = picker
                self.table.setCellWidget(row, 2, section)
                combo.currentIndexChanged.connect(lambda _, c=combo, w=section: w.setEnabled(c.currentData() == 'fields'))
            else:
                label = '导入到 Anki' if self.pending_import(job) else '自动合并同步'
                choices = [(label, 'auto'), ('暂不处理', 'skip')]
            for label, value in choices:
                combo.addItem(label, value)
            self.table.setCellWidget(row, 3, combo)
            self.decisions[job.uid] = combo
            if combo.currentData() == 'auto':
                item.setCheckState(Qt.CheckState.Checked)
            combo.currentIndexChanged.connect(lambda _, r=row: self.decision_changed(r))
            for picker in self.field_controls.get(job.uid, {}).values():
                picker.currentIndexChanged.connect(lambda _, r=row: self.decision_changed(r))
        self.table.resizeRowsToContents()
        self.apply_filter()

    def show_difference(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.rows):
            return
        job = self.rows[row]
        def ordered(values):
            return sorted(values.items(), key=lambda kv: kv[0] not in job.conflicts)
        self.baseline.setVisible(bool(job.conflicts))
        if job.conflicts:
            base = job.record.get('md', {})
            values = [f'{k}：\n{v}' for k, v in ordered(base)]
            if job.record:
                values.insert(0, f"牌组 {job.record.get('deck', '')} · 标签 {' '.join(job.record.get('tags', []))}")
            self.base_text.setPlainText('\n\n'.join(values) or '没有本机同步基线，请核对两端内容。')
        if job.missing_file:
            group = self.missing_files[job.path]
            names = [next(iter(item.record.get('md', {}).values()), item.uid).split('\n', 1)[0] for item in group]
            self.md_text.setPlainText(str(job.path.relative_to(self.engine.root)) + '\n\n' + '\n'.join(names))
            self.anki_text.setPlainText(f'保留 {len(group)} 篇笔记的同步关联。找回文件后，重新扫描即可按 UUID 定位。')
            return
        fields = job.entry.fields if job.entry else {}
        heading = 'Markdown' if job.entry else 'Markdown 中的 QA 已移除，默认保留 Anki 笔记。'
        if job.entry and job.model:
            category = job.entry.config.get('class') or '默认配置'
            heading += f" · {category} → {job.deck}（{job.model['name']}） · 标签 {' '.join(job.tags)}"
        self.md_text.setPlainText(heading + '\n\n' + '\n\n'.join(name + '：\n' + value for name, value in ordered(fields)))
        if not job.in_scope:
            self.anki_text.setPlainText('阅读范围外，保留已有笔记。上方显示上次同步时保存的 Markdown 内容。')
        elif job.current:
            from .formatting import to_markdown
            self.anki_text.setPlainText(f"Anki · {job.current['deck']} · 标签 {' '.join(job.current['tags'])}\n\n" + '\n\n'.join(name + '：\n' + to_markdown(value)
                                                                    for name, value in ordered(job.current['html'])))
        else:
            self.anki_text.setPlainText('Anki 中没有对应笔记。')

    def open_source(self, row, column):
        if 0 <= row < len(self.rows):
            from .source_view import show_source
            from .locations import Location
            job = self.rows[row]
            fallback = None
            if job.entry and job.path in self.engine.documents:
                text = self.engine.documents[job.path][1]
                from .materials import heading_at
                fallback = Location(job.path, text, job.entry.start, job.entry.end,
                                    heading_at(text, job.entry.start, self.store.data.get('syntax')))
            show_source(self, self.folder.text(), job.uid, self.store.data.get('syntax'), fallback)

    def apply(self, automatic=False):
        if self.cloud_syncing or self.busy or not mw.col:
            return
        self.busy = True
        try:
            decisions = self.selected_choices()
            if not self.review_ready or all(choice == 'skip' for choice in decisions.values()):
                return
            undo = mw.col.add_custom_undo_entry('Markdown 双向同步')
            try:
                count = self.engine.apply(decisions)
            finally:
                mw.col.merge_undo_entries(undo)
                mw.reset()
            self.status.setText(f'已同步 {count} 篇笔记。')
            self.apply_button.setEnabled(False)
        except Exception as error:
            self.report(error, automatic)
        finally:
            self.busy = False
        if not automatic:
            self.scan(False)

    def tick(self):
        if not self.isVisible() or self.busy or not mw.col or QApplication.activeModalWidget() is not None:
            return
        self.scan(True)

    def create_template(self):
        destination, _ = QFileDialog.getSaveFileName(self, '新建 Markdown 问答模板', self.folder.text() + '/问答.md', 'Markdown (*.md)')
        if destination:
            try:
                config, model = self.path_configuration(destination, self.profile.currentData())
                atomic_write(Path(destination), sample(model, config.get('deck', ''), config.get('tags', ''),
                                                      config.get('class', ''), self.store.data.get('syntax'),
                                                      config).encode('utf-8'))
                QDesktopServices.openUrl(QUrl.fromLocalFile(destination))
            except Exception as error:
                self.report(error, False)

    def open_backups(self):
        self.store.root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store.root)))

    def report(self, error, automatic):
        self.store.root.mkdir(parents=True, exist_ok=True)
        with (self.store.root / 'errors.log').open('a', encoding='utf-8') as stream:
            stream.write(traceback.format_exc() + '\n')
        self.status.setText(str(error))
        if not automatic:
            QMessageBox.warning(self, 'Markdown 同步', str(error))


_dialog = None


def show_dialog():
    global _dialog
    if not mw.col:
        return
    if _dialog is None:
        _dialog = SyncDialog(mw)
        _dialog.destroyed.connect(clear_dialog)
    _dialog.show()
    _dialog.raise_()
    _dialog.activateWindow()


def clear_dialog(*args):
    global _dialog
    _dialog = None


def close_dialog(*args):
    from .source_view import close_all
    close_all()
    if _dialog is not None:
        materials = getattr(_dialog, 'material_dialog', None)
        if materials is not None:
            materials.reject()
        _dialog.close()
