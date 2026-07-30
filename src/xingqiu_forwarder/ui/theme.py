from __future__ import annotations

from PySide6.QtWidgets import QApplication, QWidget


PRIMARY_COLOR = "#0F766E"


APP_STYLESHEET = """
* {
    font-family: "Segoe UI", "Microsoft YaHei UI";
    font-size: 13px;
    color: #1D2B29;
}
QWidget#appShell {
    background: #F4F7F6;
}
QDialog, QWizard, QMessageBox {
    background: #F8FAF9;
}
QLabel#brandMark {
    min-width: 40px;
    max-width: 40px;
    min-height: 40px;
    max-height: 40px;
    border-radius: 12px;
    background: #0F766E;
    color: white;
    font-size: 19px;
    font-weight: 700;
}
QLabel#appTitle {
    font-size: 24px;
    font-weight: 700;
    color: #102421;
}
QLabel#appSubtitle, QLabel#pageSubtitle, QLabel#hintText {
    color: #62716E;
}
QLabel#pageTitle {
    font-size: 20px;
    font-weight: 700;
    color: #102421;
}
QLabel#sectionTitle {
    font-size: 15px;
    font-weight: 700;
    color: #18332F;
}
QLabel#summaryLabel {
    color: #667572;
    font-size: 12px;
}
QLabel#summaryValue {
    color: #102421;
    font-size: 17px;
    font-weight: 700;
}
QLabel#emptyTitle {
    color: #334541;
    font-size: 15px;
    font-weight: 700;
}
QLabel#emptyDescription {
    color: #5E6C69;
}
QLabel#healthValue {
    color: #263936;
    font-size: 14px;
    font-weight: 600;
}
QLabel#healthValue[statusTone="success"] {
    color: #16633F;
}
QLabel#healthValue[statusTone="error"] {
    color: #9E3030;
}
QFrame#heroCard {
    background: #EAF6F2;
    border: 1px solid #BEDFD6;
    border-radius: 14px;
}
QFrame#sectionCard, QFrame#summaryCard {
    background: white;
    border: 1px solid #DCE5E2;
    border-radius: 12px;
}
QFrame#summaryCard:hover {
    border-color: #B8CEC8;
}
QLabel#statusChip, QLabel#inlineStatus {
    border-radius: 11px;
    padding: 5px 10px;
    font-weight: 600;
}
QLabel#statusChip[statusTone="success"], QLabel#inlineStatus[statusTone="success"] {
    background: #DCF5E9;
    color: #16633F;
}
QLabel#statusChip[statusTone="busy"], QLabel#inlineStatus[statusTone="busy"] {
    background: #DDEFFC;
    color: #175E8B;
}
QLabel#statusChip[statusTone="warning"], QLabel#inlineStatus[statusTone="warning"] {
    background: #FFF1CC;
    color: #78540A;
}
QLabel#statusChip[statusTone="error"], QLabel#inlineStatus[statusTone="error"] {
    background: #FCE4E4;
    color: #9E3030;
}
QLabel#statusChip[statusTone="neutral"], QLabel#inlineStatus[statusTone="neutral"] {
    background: #E9EEEC;
    color: #55635F;
}
QTabWidget::pane {
    border: 0;
    background: transparent;
    top: -1px;
}
QScrollArea#pageScroll, QScrollArea#pageScroll > QWidget > QWidget {
    border: 0;
    background: transparent;
}
QTabBar::tab {
    min-width: 88px;
    min-height: 38px;
    padding: 0 11px;
    margin-right: 4px;
    border: 0;
    border-bottom: 2px solid transparent;
    background: transparent;
    color: #66736F;
    font-weight: 600;
}
QTabBar::tab:hover {
    color: #0F766E;
    background: #EAF2EF;
}
QTabBar::tab:selected {
    color: #0F766E;
    border-bottom-color: #0F766E;
}
QPushButton {
    min-height: 36px;
    padding: 0 14px;
    border: 1px solid #C8D4D0;
    border-radius: 8px;
    background: white;
    color: #263936;
    font-weight: 600;
}
QPushButton:hover {
    border-color: #91AAA4;
    background: #F5F9F7;
}
QPushButton:pressed {
    background: #E8F0ED;
}
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QSpinBox:focus,
QListWidget:focus, QTableWidget:focus, QTextBrowser:focus, QPlainTextEdit:focus {
    border: 2px solid #0F766E;
}
QPushButton:disabled {
    border-color: #DDE4E2;
    background: #EEF2F0;
    color: #9AA5A2;
}
QPushButton#primaryButton {
    border-color: #0F766E;
    background: #0F766E;
    color: white;
}
QPushButton#primaryButton:hover {
    border-color: #0A665F;
    background: #0A665F;
}
QPushButton#primaryButton:pressed {
    background: #084F4A;
}
QPushButton#primaryButton:disabled {
    border-color: #D6DFDC;
    background: #E7ECEA;
    color: #97A29F;
}
QPushButton#dangerButton {
    border-color: #E6C0C0;
    color: #A43939;
}
QPushButton#dangerButton:hover {
    border-color: #D98E8E;
    background: #FFF3F3;
}
QPushButton#dangerButton:disabled {
    border-color: #DDE4E2;
    background: #EEF2F0;
    color: #A6B0AD;
}
QLineEdit, QComboBox, QSpinBox, QTextBrowser, QPlainTextEdit {
    min-height: 36px;
    padding: 0 10px;
    border: 1px solid #C8D4D0;
    border-radius: 8px;
    background: white;
    selection-background-color: #A9DDD1;
}
QTextBrowser, QPlainTextEdit {
    padding: 10px;
}
QComboBox::drop-down {
    width: 28px;
    border: 0;
}
QListWidget, QTableWidget {
    border: 1px solid #D7E1DE;
    border-radius: 10px;
    background: white;
    alternate-background-color: #F7FAF9;
    gridline-color: #E8EEEC;
    outline: 0;
}
QListWidget::item {
    min-height: 38px;
    padding: 0 10px;
    border-bottom: 1px solid #EEF2F0;
}
QListWidget::item:selected, QTableWidget::item:selected {
    background: #DDF1EB;
    color: #153D36;
}
QHeaderView::section {
    min-height: 36px;
    padding: 0 10px;
    border: 0;
    border-bottom: 1px solid #D7E1DE;
    background: #F1F5F3;
    color: #53625F;
    font-weight: 700;
}
QGroupBox {
    margin-top: 12px;
    padding-top: 14px;
    border: 1px solid #DCE5E2;
    border-radius: 10px;
    background: white;
    font-weight: 700;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 5px;
}
QCheckBox {
    spacing: 9px;
}
QCheckBox::indicator {
    width: 18px;
    height: 18px;
}
QToolTip {
    padding: 6px 8px;
    border: 1px solid #394A46;
    background: #263633;
    color: white;
}
"""


def apply_app_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setStyleSheet(APP_STYLESHEET)


def status_tone(text: str) -> str:
    if any(word in text for word in ("失败", "错误", "不一致", "无法")):
        return "error"
    if any(word in text for word in ("正在", "准备", "等待", "即将")):
        return "busy"
    if any(word in text for word in ("运行中", "完成", "成功", "已登录", "已授权", "有效")):
        return "success"
    if any(word in text for word in ("暂停", "取消", "推迟", "未", "尚未", "待确认")):
        return "warning"
    return "neutral"


def set_status_tone(widget: QWidget, tone: str) -> None:
    widget.setProperty("statusTone", tone)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
