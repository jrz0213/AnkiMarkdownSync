"""Independent AI settings and a main-thread-polled background task."""
from .ui_style import polish, heading, panel, section, field
from copy import deepcopy
from pathlib import Path
import json
import queue
import threading
import uuid
from aqt import mw
from aqt.qt import (QObject, QTimer, QDialog, QVBoxLayout, QGridLayout, QLabel, QLineEdit,
                    QComboBox, QPushButton, QPlainTextEdit, QDialogButtonBox, QHBoxLayout, QInputDialog, QCheckBox)
from .credentials import Vault
from .ai_client import (Request, AIError, Cancelled, DEFAULT_PROMPT, fastcard_settings,
                        import_connection, save_connection)


class AIWork(QObject):
    def __init__(self, parent, tasks, done, failed):
        super().__init__(parent)
        self.cancelled = threading.Event()
        self.active = None
        self.queue = queue.Queue()
        self.done, self.failed = done, failed
        self.tasks = tasks
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.poll)
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        self.timer.start()

    def run(self):
        results = []
        try:
            while self.tasks:
                profile, key, material, fields, count, existing = self.tasks.pop(0)
                if self.cancelled.is_set():
                    raise Cancelled('已取消 AI 请求。')
                self.active = Request()
                if self.cancelled.is_set():
                    self.active.cancel()
                results.append(self.active.run(profile, key, material, fields, count, existing))
            self.queue.put(('done', results))
        except AIError as error:
            self.queue.put(('error', str(error)))
        except Exception:
            self.queue.put(('error', 'AI 请求失败，请检查配置后重试。'))
        finally:
            self.active = None
            self.tasks = []
            if self.cancelled.is_set():
                while True:
                    try:
                        self.queue.get_nowait()
                    except queue.Empty:
                        break

    def cancel(self):
        self.cancelled.set()
        self.tasks = []
        active = self.active
        if active is not None:
            active.cancel()
        self.timer.stop()
        self.done = self.failed = None
        self.deleteLater()

    def poll(self):
        try:
            kind, value = self.queue.get_nowait()
        except queue.Empty:
            return
        self.timer.stop()
        if self.cancelled.is_set():
            return
        callback = self.done if kind == 'done' else self.failed
        self.done = self.failed = None
        self.deleteLater()
        if callback:
            callback(value)



class AISettingsDialog(QDialog):
    def __init__(self, parent, store):
        super().__init__(parent)
        self.setWindowTitle('独立 AI 配置')
        self.resize(850, 620)
        self.store = store
        self.vault = Vault(Path(mw.pm.profileFolder()).resolve())
        self.identifier = ''
        layout = QVBoxLayout(self)
        polish(self)
        heading(layout, self.windowTitle())
        self.profiles = QComboBox()
        profiles, profiles_layout = section('配置管理')
        controls = QHBoxLayout()
        profiles_layout.addLayout(controls)
        picker = QVBoxLayout()
        field(picker, '已保存配置', self.profiles)
        controls.addLayout(picker, 1)
        for label, handler in [('新增配置', self.new), ('从 FastCard Maker 读取', self.import_existing)]:
            button = QPushButton(label)
            button.clicked.connect(handler)
            controls.addWidget(button)
        layout.addWidget(profiles)
        connection, connection_layout = section('服务连接')
        form = QGridLayout()
        self.name = QLineEdit()
        self.address = QLineEdit()
        self.model = QLineEdit()
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.endpoint = QCheckBox('地址已包含完整接口路径')
        self.mode = QComboBox()
        for name, value in [('Chat Completions', 'chat'), ('Responses', 'responses'),
                            ('Anthropic Messages', 'messages'), ('Gemini Interactions', 'interactions')]:
            self.mode.addItem(name, value)
        for row, (label, widget) in enumerate([('名称', self.name), ('服务地址', self.address), ('协议', self.mode),
                                              ('模型', self.model), ('密钥', self.key)]):
            caption = QLabel(label)
            caption.setBuddy(widget)
            widget.setAccessibleName(label)
            form.addWidget(caption, row, 0)
            form.addWidget(widget, row, 1)
        connection_layout.addLayout(form)
        connection_layout.addWidget(self.endpoint)
        layout.addWidget(connection)
        editors = QHBoxLayout()
        self.prompt = QPlainTextEdit()
        self.prompt.setAccessibleName('生成提示词')
        self.parameters = QPlainTextEdit()
        self.parameters.setAccessibleName('请求参数（JSON）')
        editors.addWidget(panel(self.prompt, '生成提示词'), 3)
        editors.addWidget(panel(self.parameters, '请求参数（JSON）'), 2)
        layout.addLayout(editors, 1)
        footer = QHBoxLayout()
        self.status = QLabel('密钥保存在系统凭证库。无数据超时为 600 秒。')
        self.status.setObjectName('status')
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        close = QPushButton('关闭')
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        save = QPushButton('保存配置')
        save.setObjectName('primary')
        save.clicked.connect(self.save)
        footer.addWidget(save)
        layout.addLayout(footer)
        self.profiles.currentIndexChanged.connect(self.load)
        self.refresh()

    def refresh(self, selected=''):
        self.profiles.blockSignals(True)
        self.profiles.clear()
        for profile in self.store.data.get('ai_profiles', []):
            self.profiles.addItem(profile['name'], profile['id'])
        self.profiles.blockSignals(False)
        index = self.profiles.findData(selected)
        self.profiles.setCurrentIndex(max(0, index))
        if self.profiles.count():
            self.load()
        else:
            self.new()

    def new(self):
        self.identifier = ''
        self.name.setText('新 AI 配置')
        self.address.setText('https://api.openai.com/v1/responses')
        self.mode.setCurrentIndex(self.mode.findData('responses'))
        self.model.clear()
        self.key.clear()
        self.endpoint.setChecked(False)
        self.prompt.setPlainText(DEFAULT_PROMPT)
        self.parameters.setPlainText('{}')

    def load(self, *args):
        profile = next((item for item in self.store.data.get('ai_profiles', []) if item['id'] == self.profiles.currentData()), None)
        if not profile:
            return
        self.identifier = profile['id']
        self.name.setText(profile['name'])
        self.address.setText(profile['base_url'])
        self.model.setText(profile['model'])
        self.mode.setCurrentIndex(self.mode.findData(profile['mode']))
        self.endpoint.setChecked(profile.get('endpoint_url', False))
        self.prompt.setPlainText(profile.get('prompt', DEFAULT_PROMPT))
        self.parameters.setPlainText(json.dumps(profile.get('parameters', {}), ensure_ascii=False, indent=2))
        try:
            self.key.setText(self.vault.read(profile))
        except OSError:
            self.key.clear()
            self.status.setText('无法读取系统凭证，请检查系统凭证库后重试。')

    def save(self):
        try:
            try:
                parameters = json.loads(self.parameters.toPlainText() or '{}')
            except ValueError:
                raise AIError('请求参数不是有效的 JSON。') from None
            profile = {'id': self.identifier or uuid.uuid4().hex, 'name': self.name.text().strip() or 'AI',
                       'base_url': self.address.text().strip(), 'mode': self.mode.currentData(),
                       'model': self.model.text().strip(), 'prompt': self.prompt.toPlainText(), 'parameters': parameters,
                       'endpoint_url': self.endpoint.isChecked()}
            save_connection(self.store, self.vault, profile, self.key.text())
            self.refresh(profile['id'])
            self.status.setText('已保存 AI 配置。')
        except (AIError, OSError):
            self.status.setText('保存失败，请检查服务地址、模型、JSON 参数和系统凭证库。')

    def import_existing(self):
        try:
            data = fastcard_settings()
            profiles = data.get('profiles', [])
            if not profiles:
                raise AIError('FastCard Maker 中没有可读取的 AI 配置。')
            labels = [item.get('name', '') + ' · ' + item['id'][-8:] for item in profiles]
            label, accepted = QInputDialog.getItem(self, '读取 AI 配置', '选择配置', labels, 0, False)
            if not accepted:
                return
            profile = import_connection(self.store, self.vault, data, profiles[labels.index(label)]['id'])
            self.refresh(profile['id'])
            self.status.setText('已读取并保存为本插件的独立配置。')
        except (AIError, OSError) as error:
            self.status.setText(str(error) if isinstance(error, AIError) else '系统凭证库不可用。')
