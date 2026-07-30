from __future__ import annotations

from PySide6.QtWidgets import QCheckBox, QLabel, QVBoxLayout, QWizard, QWizardPage

from ..version import APP_NAME, BUILD_EXPIRES_ON, VERSION
from .theme import APP_STYLESHEET


class SetupWizard(QWizard):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} · 使用前确认")
        self.setWizardStyle(QWizard.ModernStyle)
        self.setStyleSheet(APP_STYLESHEET)
        self.setMinimumSize(680, 480)
        self.resize(700, 500)
        self.setButtonText(QWizard.NextButton, "下一步")
        self.setButtonText(QWizard.BackButton, "上一步")
        self.setButtonText(QWizard.FinishButton, "进入首次配置")
        self.setButtonText(QWizard.CancelButton, "取消")
        self.addPage(self._risk_page())

    def _risk_page(self) -> QWizardPage:
        page = QWizardPage()
        page.setTitle("第三方工具与测试风险")
        page.setSubTitle(f"封闭测试版 {VERSION}，有效期至 {BUILD_EXPIRES_ON}")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 16, 8, 8)
        layout.setSpacing(16)
        statement = QLabel(
            "星球转发助手是第三方自动化工具，与知识星球、微信及其运营主体无隶属或官方合作关系。\n\n"
            "工具通过网页和桌面界面自动化运行，平台界面变化可能导致功能失效。"
        )
        statement.setWordWrap(True)
        statement.setObjectName("pageSubtitle")
        acceptance = QCheckBox("我确认有权读取和转发相关内容，并对群内传播承担责任")
        acceptance.setObjectName("riskAccepted")
        acceptance.setAccessibleName("接受第三方工具风险与内容转发责任")
        page.registerField("riskAccepted*", acceptance)
        layout.addWidget(statement)
        layout.addSpacing(20)
        layout.addWidget(acceptance)
        layout.addStretch()
        return page
