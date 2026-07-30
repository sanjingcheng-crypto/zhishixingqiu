from __future__ import annotations

from PySide6.QtCore import QProcess
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from ..zsxq_cli import ZsxqCli
from .theme import APP_STYLESHEET


class SkillAuthDialog(QDialog):
    def __init__(self, cli: ZsxqCli, parent=None) -> None:
        super().__init__(parent)
        self.cli = cli
        self.setWindowTitle("知识星球 Skill 授权")
        self.setMinimumSize(620, 420)
        self.resize(680, 460)
        self.setStyleSheet(APP_STYLESHEET)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        title = QLabel("授权知识星球账号")
        title.setObjectName("pageTitle")
        description = QLabel("点击开始后，按下方官方提示在浏览器或手机完成授权。应用不会读取密码。")
        description.setObjectName("pageSubtitle")
        description.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(description)
        self.output = QTextBrowser()
        self.output.setAccessibleName("授权进度与结果")
        self.output.setPlaceholderText("授权提示将在这里显示…")
        self.output.setOpenExternalLinks(True)
        layout.addWidget(self.output)
        self.start_button = QPushButton("开始授权")
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self.start_auth)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        actions = QVBoxLayout()
        actions.addWidget(self.start_button)
        actions.addWidget(buttons)
        layout.addLayout(actions)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._read_output)
        self.process.finished.connect(self._finished)

    def start_auth(self) -> None:
        self.output.clear()
        self.start_button.setEnabled(False)
        self.start_button.setText("授权进行中…")
        executable = str(self.cli.executable)
        if executable.lower().endswith((".cmd", ".bat")):
            self.process.start("cmd.exe", ["/d", "/c", executable, "auth", "login"])
        else:
            self.process.start(executable, ["auth", "login"])

    def _read_output(self) -> None:
        value = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
        self.output.append(value.replace("\n", "<br>"))

    def _finished(self, exit_code: int) -> None:
        self.start_button.setEnabled(True)
        self.start_button.setText("重新授权")
        if exit_code:
            self.output.append("<b>授权未完成，请检查上方提示。</b>")
            return
        try:
            identity = self.cli.auth_status()
        except Exception as error:
            self.output.append(f"<b>授权状态检查失败：{error}</b>")
            return
        self.output.append(f"<b>授权成功：{identity.name}</b>")
