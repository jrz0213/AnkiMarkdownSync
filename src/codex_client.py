"""Run Codex in an isolated working directory, using only stdin for materials."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from .ai_ui import AIWork


class CodexWork(AIWork):
    def __init__(self, parent, prompt, done, failed):
        super().__init__(parent, [], done, failed)
        self.prompt = prompt

    def run(self):
        try:
            text = self.execute()
            if not self.cancelled.is_set():
                self.queue.put(('done', text))
        except (ValueError, OSError) as error:
            self.queue.put(('error', str(error) if isinstance(error, ValueError)
                            else '无法启动 Codex，请检查 CLI 安装，或使用复制任务。'))
        finally:
            self.prompt = ''

    def execute(self):
        exe = shutil.which('codex')
        if not exe or Path(exe).suffix.lower() in ('.cmd', '.bat'):
            raise ValueError('未找到可执行的 Codex CLI，请使用「复制 Codex 任务」。')
        with tempfile.TemporaryDirectory(prefix='mdqa-') as folder:
            output = Path(folder) / 'response.json'
            args = [exe, 'exec', '--ephemeral', '--skip-git-repo-check', '--ignore-user-config',
                    '--ignore-rules', '--sandbox', 'read-only', '--disable', 'shell_tool',
                    '--disable', 'apps', '--disable', 'plugins', '-c', 'web_search="disabled"',
                    '--output-last-message', str(output), '-']
            with subprocess.Popen(args, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
                payload = self.prompt.encode('utf8')
                deadline = time.monotonic() + 600
                try:
                    while not self.cancelled.is_set():
                        if time.monotonic() >= deadline:
                            raise ValueError('Codex 任务超过 10 分钟，请减少章节后重试。')
                        try:
                            process.communicate(payload, timeout=0.25)
                            break
                        except subprocess.TimeoutExpired:
                            payload = None
                    if self.cancelled.is_set():
                        return ''
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                if process.returncode or not output.is_file():
                    raise ValueError('Codex 未返回结果，请检查 CLI 版本和登录状态，或使用复制任务。')
                return output.read_text(encoding='utf8')
