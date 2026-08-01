from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class SendOverlay(QWidget):
    countdown_finished = Signal()
    continue_requested = Signal()
    retry_requested = Signal()
    postpone_requested = Signal()
    details_requested = Signal(str)

    COLORS = {
        "preparing": QColor("#C47B14"),
        "automation": QColor("#0F766E"),
        "sending": QColor("#0F766E"),
        "paused": QColor("#C47B14"),
        "success": QColor("#21875B"),
        "error": QColor("#C24141"),
    }

    def __init__(self) -> None:
        super().__init__()
        self._anchor: QWidget | None = None
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(260, 260)
        self._state = "preparing"
        self._countdown = 5
        self._progress = 0.0
        self._full_detail = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(34, 48, 34, 34)
        layout.setSpacing(8)
        self.title = QLabel("即将发送")
        self.title.setAlignment(Qt.AlignCenter)
        self.title.setStyleSheet("color:#17312D;font-size:20px;font-weight:700;")
        self.message = QLabel("请暂时不要操作\n鼠标和键盘")
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        self.message.setStyleSheet("color:#536460;font-size:14px;")
        self.progress_label = QLabel("")
        self.progress_label.setAlignment(Qt.AlignCenter)
        self.progress_label.setStyleSheet("color:#5C6B68;font-size:12px;")
        layout.addWidget(self.title)
        layout.addWidget(self.message)
        layout.addWidget(self.progress_label)
        self.details_button = QPushButton("查看完整详情")
        self.details_button.setAccessibleName("查看完整错误详情")
        self.details_button.clicked.connect(self._request_details)
        layout.addWidget(self.details_button, alignment=Qt.AlignCenter)
        layout.addStretch()

        buttons = QHBoxLayout()
        self.continue_button = QPushButton("继续发送")
        self.continue_button.setAccessibleName("继续发送")
        self.postpone_button = QPushButton("稍后 10 分钟")
        self.postpone_button.setAccessibleName("推迟发送十分钟")
        self.retry_button = QPushButton("确认未发送并重试")
        self.retry_button.setAccessibleName("确认未发送并重试")
        self.continue_button.clicked.connect(self.continue_requested)
        self.retry_button.clicked.connect(self.retry_requested)
        self.postpone_button.clicked.connect(self.postpone_requested)
        button_style = (
            "QPushButton{min-height:30px;border:1px solid #CBD8D4;border-radius:10px;padding:0 8px;"
            "background:white;color:#31443F;font-weight:600;}"
            "QPushButton:hover{border-color:#8EAAA3;background:#F2F8F6;}"
        )
        self.continue_button.setStyleSheet(button_style)
        self.retry_button.setStyleSheet(button_style)
        self.postpone_button.setStyleSheet(button_style)
        buttons.addWidget(self.continue_button)
        buttons.addWidget(self.retry_button)
        buttons.addWidget(self.postpone_button)
        layout.addLayout(buttons)
        self.continue_button.hide()
        self.retry_button.hide()
        self.details_button.hide()

        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)

    def set_anchor(self, anchor: QWidget) -> None:
        self._anchor = anchor

    def show_preparing(self, seconds: int = 5, continuing: bool = False) -> None:
        self._set_actionable(False)
        self._state = "preparing"
        self._countdown = seconds
        self._progress = 0.0
        self._set_copy(
            f"{seconds} 秒后{'继续' if continuing else '开始'}",
            "请停止操作鼠标和键盘",
        )
        self.progress_label.setText("")
        self.continue_button.setText("继续发送")
        self.continue_button.setAccessibleName("继续发送")
        self.postpone_button.setText("稍后 10 分钟")
        self.continue_button.hide()
        self.retry_button.hide()
        self.postpone_button.show()
        self.details_button.hide()
        self._move_to_anchor_center()
        self.show()
        self.raise_()
        self.timer.start()
        self.update()

    def show_sending(
        self,
        group_index: int,
        group_count: int,
        page_index: int,
        page_count: int,
        item_label: str = "图片",
        target_type: str = "",
        target_name: str = "",
    ) -> None:
        self._set_actionable(False)
        self.timer.stop()
        self._state = "sending"
        completed = max(0, (group_index - 1) * page_count + page_index - 1)
        total = max(1, group_count * page_count)
        self._progress = min(1.0, completed / total)
        self._set_copy("发送中", "请勿操作鼠标和键盘")
        if not target_type and not target_name:
            self.progress_label.setText(
                f"群 {group_index}/{group_count}  ·  {item_label} {page_index}/{page_count}"
            )
        else:
            target_label = "个人" if target_type == "person" else "群聊"
            name = f" {target_name}" if target_name else ""
            self.progress_label.setText(
                f"目标 {group_index}/{group_count} · {target_label}{name}\n"
                f"{item_label} {page_index}/{page_count}"
            )
        self.continue_button.hide()
        self.retry_button.hide()
        self.postpone_button.hide()
        self.details_button.hide()
        self._move_to_anchor_center()
        self.show()
        self.raise_()
        self.update()

    def show_automation(self, target_name: str) -> None:
        self._set_actionable(False)
        self.timer.stop()
        self._state = "automation"
        self._progress = 0.0
        self._set_copy("正在验证微信目标", "请暂时不要操作鼠标和键盘")
        self.progress_label.setText(f"{target_name}\n只验证目标，不会发送消息")
        self.continue_button.hide()
        self.retry_button.hide()
        self.postpone_button.hide()
        self.details_button.hide()
        self._move_to_anchor_center()
        self.show()
        self.raise_()
        self.update()

    def show_paused(self, detail: str = "已暂停，避免操作冲突") -> None:
        self._set_actionable(True)
        self.timer.stop()
        self._state = "paused"
        self._set_copy("已暂停", detail)
        self.progress_label.setText("")
        self.continue_button.setText("继续发送")
        self.continue_button.setAccessibleName("继续发送")
        self.postpone_button.setText("稍后 10 分钟")
        self.continue_button.show()
        self.retry_button.hide()
        self.postpone_button.show()
        self.details_button.hide()
        self._move_to_anchor_center()
        self.show()
        self.raise_()
        self.activateWindow()
        self.continue_button.setFocus(Qt.OtherFocusReason)
        self.update()

    def show_success(self) -> None:
        self._set_actionable(False)
        self.timer.stop()
        self._state = "success"
        self._progress = 1.0
        self._set_copy("发送完成", "可以继续操作")
        self.progress_label.setText("")
        self.continue_button.hide()
        self.retry_button.hide()
        self.postpone_button.hide()
        self.details_button.hide()
        self._move_to_anchor_center()
        self.show()
        self.raise_()
        self.update()
        QTimer.singleShot(3000, self.hide)

    def show_error(self, detail: str) -> None:
        self._set_actionable(True)
        self.timer.stop()
        self._state = "error"
        self._set_copy("需要处理", self._compact_detail(detail), detail)
        self.progress_label.setText("请打开主界面查看")
        self.continue_button.hide()
        self.retry_button.hide()
        self.postpone_button.setText("稍后处理")
        self.postpone_button.show()
        self.details_button.show()
        self._move_to_anchor_center()
        self.show()
        self.raise_()
        self.activateWindow()
        self.details_button.setFocus(Qt.OtherFocusReason)
        self.update()

    def show_uncertain(self, detail: str) -> None:
        self._set_actionable(True)
        self.timer.stop()
        self._state = "error"
        self._set_copy("发送待确认", self._compact_detail(detail), detail)
        self.progress_label.setText("不会自动重试")
        self.continue_button.setText("已确认发送成功")
        self.continue_button.setAccessibleName("确认微信已重试成功")
        self.postpone_button.setText("稍后处理")
        self.continue_button.show()
        self.retry_button.show()
        self.postpone_button.show()
        self.details_button.show()
        self._move_to_anchor_center()
        self.show()
        self.raise_()
        self.activateWindow()
        self.continue_button.setFocus(Qt.OtherFocusReason)
        self.update()

    def reset_countdown(self, seconds: int = 5) -> None:
        if self._state != "preparing":
            return
        self._countdown = seconds
        self._set_copy(f"{seconds} 秒后开始", self.message.text())
        self.update()

    def _tick(self) -> None:
        self._countdown -= 1
        if self._countdown <= 0:
            self.timer.stop()
            self.countdown_finished.emit()
            return
        self._set_copy(f"{self._countdown} 秒后开始", self.message.text())
        self._progress = 1 - self._countdown / 5
        self.update()

    def _set_actionable(self, actionable: bool) -> None:
        self.setWindowFlag(Qt.WindowDoesNotAcceptFocus, not actionable)
        self.setFocusPolicy(Qt.StrongFocus if actionable else Qt.NoFocus)

    def _set_copy(self, title: str, message: str, full_detail: str = "") -> None:
        self.title.setText(title)
        self.message.setText(message)
        self._full_detail = full_detail
        accessible = f"{title}。{full_detail or message}"
        self.setAccessibleName(title)
        self.setAccessibleDescription(accessible)
        self.title.setAccessibleName(title)
        self.message.setAccessibleName(full_detail or message)
        self.message.setToolTip(full_detail if full_detail and full_detail != message else "")

    @staticmethod
    def _compact_detail(detail: str) -> str:
        normalized = " ".join(detail.split())
        return normalized if len(normalized) <= 72 else normalized[:71] + "…"

    def _request_details(self) -> None:
        if self._full_detail:
            self.details_requested.emit(self._full_detail)

    def _move_to_anchor_center(self) -> None:
        if self._anchor is not None:
            center = self._anchor.frameGeometry().center()
            self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)
            return
        screen = self.screen()
        if screen is None and self.windowHandle() is not None:
            screen = self.windowHandle().screen()
        if screen is None:
            return
        area = screen.availableGeometry()
        center = area.center()
        self.move(center.x() - self.width() // 2, center.y() - self.height() // 2)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape and self._state in {"paused", "error"}:
            event.accept()
            self.postpone_requested.emit()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor(255, 255, 255, 246))
        painter.setPen(QPen(QColor("#DDE7E4"), 1))
        painter.drawEllipse(8, 8, 244, 244)
        color = self.COLORS[self._state]
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor("#E5ECEA"), 8, Qt.SolidLine, Qt.RoundCap))
        painter.drawArc(18, 18, 224, 224, 0, 360 * 16)
        painter.setPen(QPen(color, 8, Qt.SolidLine, Qt.RoundCap))
        span = int(max(0.08, self._progress) * 360 * 16)
        painter.drawArc(18, 18, 224, 224, 90 * 16, -span)
