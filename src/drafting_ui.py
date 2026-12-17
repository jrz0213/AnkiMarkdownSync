"""Marked-material selection, background generation and one editable draft review."""
from .ui_style import field, heading, panel, polish, section
from copy import deepcopy
from pathlib import Path
import uuid
from aqt import mw
from aqt.qt import (Qt, QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
                    QComboBox, QLineEdit, QTableWidget, QTableWidgetItem, QHeaderView,
                    QPlainTextEdit, QListWidget, QListWidgetItem, QSplitter, QMessageBox)
from .materials import Material, Draft, scan_folder, direct_drafts, commit_drafts, commit_fills
from .profiles import resolve
from . import cloze
from .credentials import Vault
from .ai_ui import AIWork
from .ai_client import connection_choices, resolve_connection
import json


class DraftReview(QDialog):
    def __init__(self, parent, drafts, submit, configurations=None):
        super().__init__(parent)
        self.setWindowTitle('草稿预览与确认')
        self.resize(1000, 740)
        self.drafts, self.submit = drafts, submit
        self.configurations = configurations or {}
        self.current = -1
        self.values = {draft.uid: dict(draft.fields) for draft in drafts}
        self.use = {draft.uid: {name: not bool(draft.original_fields.get(name, '').strip()) for name in draft.fields}
                    for draft in drafts}
        layout = QVBoxLayout(self)
        polish(self)
        heading(layout, self.windowTitle())
        bar = QHBoxLayout()
        self.overview = QLabel()
        bar.addWidget(self.overview, 1)
        for title, enabled in [('全选草稿', True), ('取消全选', False)]:
            button = QPushButton(title)
            button.clicked.connect(lambda _, value=enabled: self.select_all(value))
            bar.addWidget(button)
        layout.addLayout(bar)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.listing = QListWidget()
        self.listing.setWordWrap(True)
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root = Path(parent.sync.folder.text()).expanduser().resolve()
        for index, draft in enumerate(drafts):
            content = ' / '.join(f'{name} {value}' for name, value in draft.fields.items() if value)
            summary = ' '.join(content.split())[:110] or '空白草稿'
            config, model = self.configurations.get(draft.source.path, ({}, {}))
            destination = config.get('deck', '')
            note_type = model.get('name', '')
            path = draft.source.path.resolve()
            filename = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
            text = f'{index + 1} · {filename}\n{summary}'
            if destination and note_type:
                text += f'\n牌组  {destination}   ·   笔记类型  {note_type}'
            item = QListWidgetItem(text)
            item.setToolTip(content)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.listing.addItem(item)
        self.listing.setAccessibleName('本次新增草稿')
        splitter.addWidget(panel(self.listing, '本次草稿'))
        self.fields = QTableWidget(0, 4)
        self.fields.setHorizontalHeaderLabels(['采用', '字段', '原有内容', '草稿内容（可编辑）'])
        self.fields.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.fields.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.fields.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.fields.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        inspector, inspector_layout = section('内容与去向')
        self.destination = QLabel()
        self.destination.setWordWrap(True)
        self.destination.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        inspector_layout.addWidget(self.destination)
        self.fields.verticalHeader().hide()
        self.fields.setShowGrid(False)
        self.fields.setColumnHidden(2, not any(draft.original_fields for draft in drafts))
        self.fields.setAccessibleName('草稿字段')
        inspector_layout.addWidget(self.fields, 1)
        splitter.addWidget(inspector)
        splitter.setSizes([365, 635])
        layout.addWidget(splitter, 1)
        self.source = QPlainTextEdit()
        self.source.setReadOnly(True)
        self.source.setMaximumHeight(110)
        self.source.setAccessibleName('原始材料')
        layout.addWidget(panel(self.source, '原始材料'))
        self.status = QLabel('字段可以留空，提交时会检查当前笔记类型所需的有效内容。')
        self.status.setWordWrap(True)
        self.status.setObjectName('status')
        controls = QHBoxLayout()
        controls.addWidget(self.status, 1)
        save = QPushButton('确认写入所选草稿到 MD')
        save.setObjectName('primary')
        save.clicked.connect(self.confirm)
        cancel = QPushButton('取消')
        cancel.clicked.connect(self.reject)
        controls.addWidget(cancel)
        controls.addWidget(save)
        layout.addLayout(controls)
        self.listing.currentRowChanged.connect(self.select)
        self.save_button = save
        self.listing.itemChanged.connect(self.update_summary)
        self.listing.setCurrentRow(0)
        self.update_summary()

    def select_all(self, enabled):
        self.listing.blockSignals(True)
        try:
            for i in range(self.listing.count()):
                self.listing.item(i).setCheckState(Qt.CheckState.Checked if enabled else Qt.CheckState.Unchecked)
        finally:
            self.listing.blockSignals(False)
        self.update_summary()

    def update_summary(self):
        count = sum(self.listing.item(i).checkState() == Qt.CheckState.Checked for i in range(self.listing.count()))
        self.overview.setText(f'写入 Markdown {count} 篇  ·  跳过 {len(self.drafts)-count} 篇  ·  稍后在同步页核对导入')
        self.save_button.setEnabled(count > 0)

    def save_current(self):
        if self.current < 0:
            return
        draft = self.drafts[self.current]
        for row in range(self.fields.rowCount()):
            name = self.fields.item(row, 1).text()
            self.values[draft.uid][name] = self.fields.cellWidget(row, 3).toPlainText()
            self.use[draft.uid][name] = self.fields.item(row, 0).checkState() == Qt.CheckState.Checked

    def select(self, index):
        self.save_current()
        self.current = index
        if index < 0:
            return
        draft = self.drafts[index]
        self.fields.setRowCount(len(draft.fields))
        for row, name in enumerate(draft.fields):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Checked if self.use[draft.uid][name] else Qt.CheckState.Unchecked)
            self.fields.setItem(row, 0, check)
            label = QTableWidgetItem(name)
            label.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.fields.setItem(row, 1, label)
            old = QPlainTextEdit(draft.original_fields.get(name, ''))
            old.setReadOnly(True)
            self.fields.setCellWidget(row, 2, old)
            editor = QPlainTextEdit(self.values[draft.uid][name])
            self.fields.setCellWidget(row, 3, editor)
            self.fields.setRowHeight(row, 95)
        root = Path(self.parent().sync.folder.text()).expanduser().resolve()
        path = draft.source.path.resolve()
        label = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        config, model = self.configurations.get(draft.source.path, ({}, {}))
        if config.get('deck') and model.get('name'):
            self.destination.setText(f"目标牌组  {config['deck']}   ·   笔记类型  {model['name']}\n{label}")
        else:
            self.destination.setText(label)
        self.source.setPlainText(draft.source.heading + '\n\n' + draft.source.text)

    def selected_drafts(self):
        self.save_current()
        selected = []
        for index, draft in enumerate(self.drafts):
            if self.listing.item(index).checkState() != Qt.CheckState.Checked:
                continue
            draft.fields = {name: value if self.use[draft.uid][name] else draft.original_fields.get(name, '')
                            for name, value in self.values[draft.uid].items()}
            selected.append(draft)
        return selected

    def confirm(self):
        try:
            selected = self.selected_drafts()
            if not selected:
                raise ValueError('请勾选要提交的草稿。')
            self.submit(selected)
        except (ValueError, OSError) as error:
            self.status.setText(str(error))
            return
        self.accept()


class MaterialsDialog(QDialog):
    def __init__(self, parent, fill_job=None):
        super().__init__(parent)
        self.setWindowTitle('标记材料制卡' if fill_job is None else 'AI 补齐已有 QA')
        self.resize(1050, 700)
        self.sync = parent
        self.store, self.adapter = parent.store, parent.adapter
        self.fill_job = fill_job
        self.work = None
        self.wrote_drafts = False
        self.materials = []
        layout = QVBoxLayout(self)
        polish(self)
        heading(layout, self.windowTitle())
        options_panel, options_layout = section('生成配置')
        options = QGridLayout()
        options_layout.addLayout(options)
        self.profile = QComboBox()
        for uid, item in self.store.data.get('profiles', {}).items():
            self.profile.addItem(item['name'], uid)
        selected = self.profile.findData(parent.profile.currentData())
        self.profile.setCurrentIndex(max(selected, 0))
        self.mode = QComboBox()
        self.mode.addItem('直接创建草稿', 'direct')
        self.mode.addItem('AI 生成问答', 'ai')
        self.field = QComboBox()
        self.count = QLineEdit('1')
        self.ai = QComboBox()
        for identifier, name in connection_choices(self.store):
            self.ai.addItem(name, identifier)
        for index, (label, control) in enumerate([
                ('备用命名配置', self.profile), ('处理方式', self.mode), ('材料存入字段', self.field),
                ('AI 配置', self.ai), ('每段笔记数', self.count)]):
            column = QVBoxLayout()
            field(column, label, control)
            options.addLayout(column, index // 3, index % 3)
        for column in range(3):
            options.setColumnStretch(column, 1)
        layout.addWidget(options_panel)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['选择', '文件 / 章节', '标记材料', '状态'])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        if fill_job is None:
            layout.addWidget(panel(self.table, '待制卡材料'), 1)
        else:
            original = QPlainTextEdit('\n\n'.join(f'{name}\n{value}' for name, value in fill_job.entry.fields.items()))
            original.setReadOnly(True)
            layout.addWidget(panel(original, '当前 QA'), 1)
        self.status = QLabel('在原文自然段末尾写 #anki，再扫描。已生成的材料可从同步列表中选择 QA 补齐。')
        self.status.setWordWrap(True)
        self.status.setObjectName('status')
        controls = QHBoxLayout()
        controls.addWidget(self.status, 1)
        self.scan_button = QPushButton('扫描标记材料')
        self.scan_button.clicked.connect(self.scan)
        utilities = QHBoxLayout()
        utilities.addWidget(self.scan_button)
        self.generate_button = QPushButton('生成并预览草稿')
        self.generate_button.setObjectName('primary')
        self.generate_button.clicked.connect(self.generate)

        self.cancel_button = QPushButton('取消 AI 请求')
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_work)
        controls.addWidget(self.cancel_button)
        self.settings_button = QPushButton('AI 设置')
        self.settings_button.clicked.connect(self.open_settings)
        utilities.addWidget(self.settings_button)
        utilities.addStretch()
        options_layout.addLayout(utilities)
        close = QPushButton('关闭')
        close.clicked.connect(self.reject)
        controls.addWidget(close)
        controls.addWidget(self.generate_button)
        layout.addLayout(controls)
        self.profile.currentIndexChanged.connect(self.refresh_fields)
        self.refresh_fields()
        if fill_job:
            self.mode.setCurrentIndex(1)
            self.mode.setEnabled(False)
            self.profile.setEnabled(False)
            self.field.setEnabled(False)
            self.count.setEnabled(False)
            self.count.setText('1')
            self.scan_button.setEnabled(False)
            self.status.setText('AI 会建议补齐各字段。预览默认只采用空字段，可主动勾选替换已有内容。')
        else:
            self.scan()

    def ensure_profile(self):
        if not mw.col or Path(mw.pm.profileFolder()).resolve() != self.store.root.parent.resolve():
            raise ValueError('Anki 用户资料已切换，请重新打开制卡窗口。')

    def configuration(self):
        if self.fill_job:
            return self.fill_job.model, self.fill_job.entry.config
        uid = self.profile.currentData()
        if not uid:
            raise ValueError('请先在同步窗口新增并选择命名配置。')
        profile = self.store.data['profiles'][uid]
        config = resolve(self.sync.defaults(), {'class': profile['name']}, self.store.data['profiles'])
        return self.sync.engine.resolve_model(config, {}), config

    def refresh_fields(self, *args):
        self.field.clear()
        try:
            model, _ = self.configuration()
            self.field.addItems([item['name'] for item in model['flds']])
        except ValueError:
            pass

    def scan(self):
        try:
            self.ensure_profile()
            folder = Path(self.sync.folder.text()).expanduser().resolve()
            if not self.sync.folder.text().strip() or not folder.is_dir():
                raise ValueError('请先选择 Markdown 文件夹。')
            self.materials = scan_folder(folder, self.store.data.get('syntax'), self.store.data.get('settings'))[0]
            self.table.setRowCount(len(self.materials))
            for row, material in enumerate(self.materials):
                check = QTableWidgetItem()
                check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                check.setCheckState(Qt.CheckState.Unchecked if material.generated else Qt.CheckState.Checked)
                self.table.setItem(row, 0, check)
                for column, value in enumerate([material.path.name + ' · ' + material.heading,
                                                 ('填空 · ' if material.kind == 'cloze' else '') + material.text[:180].replace('\n', ' '),
                                                 f'已生成 {len(material.generated)} 篇 QA' if material.generated else '待制卡'], 1):
                    item = QTableWidgetItem(value)
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    self.table.setItem(row, column, item)
            self.status.setText(f'发现 {len(self.materials)} 段标记材料。选择后生成草稿。')
        except (ValueError, OSError) as error:
            self.status.setText(str(error))

    def generate(self):
        if self.work:
            return
        try:
            self.ensure_profile()
            if self.fill_job:
                job = self.fill_job
                text = '\n\n'.join(name + '：' + value for name, value in job.entry.fields.items())
                material = Material(job.path, job.entry.start, job.entry.end, '', text,
                                    job.entry.metadata.get('source_uuid', job.uid), '')
                sources = scan_folder(self.sync.engine.root, self.store.data.get('syntax'))[0]
                material = next((source for source in sources if source.uid == material.uid), material)
                selected = [material]
            else:
                selected = [material for row, material in enumerate(self.materials)
                            if self.table.item(row, 0).checkState() == Qt.CheckState.Checked]
                if not selected:
                    raise ValueError('请勾选待制卡材料。')
                if any(material.generated for material in selected):
                    raise ValueError('所选材料已有 QA，请从同步列表选择对应 QA 使用补齐功能。')
            self.batch_sources = selected
            self.batch_configurations = {}
            for source in selected:
                if self.fill_job:
                    model, config = self.configuration()
                    config = {**config, 'deck': self.fill_job.deck}
                else:
                    config, model = self.sync.path_configuration(source.path, self.profile.currentData())
                    if not config.get('class'):
                        raise ValueError('请为文件指定路径配置或选择命名配置：' + source.path.name)
                self.batch_configurations[source.path] = deepcopy((config, model))
                if source.kind == 'cloze' and not self.fill_job:
                    fields = [item['name'] for item in model['flds']]
                    if (self.mode.currentData() != 'direct' or model.get('type') != 1
                            or not cloze.enabled(config) or config.get('cloze_field') not in fields):
                        raise ValueError('填空材料需直接创建草稿，并指定启用了高亮转填空的配置。')
            if self.mode.currentData() == 'direct':
                drafts = []
                for source in selected:
                    config, model = self.batch_configurations[source.path]
                    fields = [item['name'] for item in model['flds']]
                    route_field = config.get('callout_title') or fields[0]
                    current = self.field.currentText()
                    target = current if current in fields and config.get('profile_uuid') == self.profile.currentData() else route_field
                    if source.kind == 'cloze':
                        target = config['cloze_field']
                    drafts.extend(direct_drafts([source], fields, target))
                self.review(drafts)
                return
            try:
                count = int(self.count.text())
            except ValueError:
                raise ValueError('笔记数需要填写正整数。') from None
            if count < 1:
                raise ValueError('笔记数需要大于 0。')
            profile, key = resolve_connection(self.store, Vault(Path(mw.pm.profileFolder()).resolve()), self.ai.currentData())
            existing = self.fill_job.entry.fields if self.fill_job else None
            tasks = []
            for source in selected:
                config, model = self.batch_configurations[source.path]
                fields = [item['name'] for item in model['flds']]
                request = deepcopy(profile)
                if model.get('type') == 1:
                    if cloze.enabled(config):
                        rule = {'cloze_field': config['cloze_field'], 'highlight_marker': config.get('highlight_marker', '==')}
                        request['prompt'] = request.get('prompt', '') + '\n这是填空笔记，请使用设置的高亮标记：' + json.dumps(rule, ensure_ascii=False)
                    else:
                        request['prompt'] = request.get('prompt', '') + '\n请使用 Anki 原生 {{c1::内容}} 填空语法。'
                tasks.append((request, key, source.text, fields, count, deepcopy(existing)))
            self.work = AIWork(self, tasks, self.generated, self.failed)
            self.generate_button.setEnabled(False)
            self.scan_button.setEnabled(False)
            self.cancel_button.setEnabled(True)
            self.status.setText('AI 正在生成草稿，完成后进入预览。')
            self.toggle_options(False)
            self.work.start()
        except (ValueError, OSError) as error:
            self.status.setText(str(error))

    def finish_work(self):
        self.work = None
        self.toggle_options(True)
        self.generate_button.setEnabled(True)
        self.scan_button.setEnabled(self.fill_job is None)
        self.cancel_button.setEnabled(False)

    def toggle_options(self, enabled):
        for widget in (self.profile, self.mode, self.field, self.count):
            widget.setEnabled(enabled and self.fill_job is None)
        for widget in (self.ai, self.table, self.settings_button):
            widget.setEnabled(enabled)

    def open_settings(self):
        from .ai_ui import AISettingsDialog
        dialog = AISettingsDialog(self, self.store)
        dialog.exec()
        dialog.deleteLater()
        selected = self.ai.currentData()
        self.ai.clear()
        for identifier, name in connection_choices(self.store):
            self.ai.addItem(name, identifier)
        self.ai.setCurrentIndex(max(0, self.ai.findData(selected)))

    def generated(self, results):
        self.finish_work()
        try:
            self.ensure_profile()
            drafts = []
            for material, notes in zip(self.batch_sources, results):
                for fields in notes:
                    drafts.append(Draft(material, fields, note_uid=self.fill_job.uid if self.fill_job else '',
                                        original_fields=dict(self.fill_job.entry.fields) if self.fill_job else {}))
            self.review(drafts)
        except (ValueError, OSError) as error:
            self.status.setText(str(error))

    def failed(self, message):
        self.finish_work()
        self.status.setText(message)

    def cancel_work(self):
        if self.work:
            self.work.cancel()
            self.finish_work()
        self.status.setText('已取消请求，材料保持待处理。')

    def review(self, drafts):
        dialog = DraftReview(self, drafts, self.submit, self.batch_configurations)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.status.setText('草稿已写入 MD，关闭本窗口后可在同步列表核对。')
            if not self.fill_job:
                self.scan()

        dialog.deleteLater()

    def submit(self, drafts):
        self.ensure_profile()
        for path in {draft.source.path for draft in drafts}:
            config, model = self.batch_configurations[path]
            if not self.fill_job and config != self.sync.path_configuration(path, self.profile.currentData())[0]:
                raise ValueError('文件的目标配置已变化，请重新生成：' + path.name)
            current_model = self.adapter.model(model_id=model['id'])
            if not current_model or current_model['flds'] != model['flds']:
                raise ValueError('笔记类型的字段在预览后发生变化，请重新生成草稿。')

        def validate(fields, path):
            config, model = self.batch_configurations[path]
            if set(fields) - {item['name'] for item in model['flds']} or not any(value.strip() for value in fields.values()):
                raise ValueError('请填写至少一个有效字段。')
            encoded, _ = cloze.encode(fields, config, {}, model)
            html = {name: self.adapter.render(value, path) for name, value in encoded.items()}
            self.adapter.validate_fields(model, html, self.fill_job.current['nid'] if self.fill_job and self.fill_job.current else None)
        if self.fill_job:
            commit_fills(drafts, self.sync.engine, validate)
        else:
            commit_drafts(drafts, '', None, self.store, validate, root=self.sync.folder.text(),
                          defaults=self.sync.defaults(), configurations=self.batch_configurations)
        self.wrote_drafts = True

    def reject(self):
        self.cancel_work()
        super().reject()

    def closeEvent(self, event):
        self.cancel_work()
        super().closeEvent(event)
