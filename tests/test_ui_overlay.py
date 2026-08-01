from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from xingqiu_forwarder.ui.overlay import SendOverlay


def test_overlay_states_render_without_showing(qtbot) -> None:
    overlay = SendOverlay()
    qtbot.addWidget(overlay)

    overlay.show_preparing(5)
    assert overlay.title.text() == "5 秒后开始"
    overlay.show_sending(3, 10, 1, 2)
    assert "群 3/10" in overlay.progress_label.text()
    overlay.show_paused()
    assert overlay.continue_button.isVisible()
    overlay.show_uncertain("微信显示红色叹号")
    assert overlay.continue_button.text() == "已确认发送成功"
    assert overlay.postpone_button.text() == "稍后处理"
    overlay.show_success()
    assert overlay.message.text() == "可以继续操作"


def test_overlay_is_centered_on_main_window(qtbot) -> None:
    anchor = QWidget()
    anchor.setGeometry(120, 160, 920, 650)
    anchor.show()
    qtbot.addWidget(anchor)
    overlay = SendOverlay()
    overlay.set_anchor(anchor)
    qtbot.addWidget(overlay)

    overlay.show_preparing(5)

    assert abs(overlay.frameGeometry().center().x() - anchor.frameGeometry().center().x()) <= 1
    assert abs(overlay.frameGeometry().center().y() - anchor.frameGeometry().center().y()) <= 1


def test_long_overlay_error_is_keyboard_accessible_and_recoverable(qtbot) -> None:
    overlay = SendOverlay()
    qtbot.addWidget(overlay)
    detail = "微信错误详情" * 80
    emitted = []
    overlay.details_requested.connect(emitted.append)

    overlay.show_uncertain(detail)

    assert not (overlay.windowFlags() & Qt.WindowDoesNotAcceptFocus)
    assert overlay.message.text().endswith("…")
    assert overlay.message.toolTip() == detail
    overlay.details_button.click()
    assert emitted == [detail]

    postponed = []
    overlay.postpone_requested.connect(lambda: postponed.append(True))
    qtbot.keyClick(overlay, Qt.Key_Escape)
    assert postponed == [True]

    overlay.show_sending(1, 1, 1, 1)
    assert overlay.windowFlags() & Qt.WindowDoesNotAcceptFocus


def test_automation_overlay_warns_until_validation_finishes(qtbot) -> None:
    overlay = SendOverlay()
    qtbot.addWidget(overlay)

    overlay.show_automation("测试群")

    assert overlay.isVisible()
    assert overlay.title.text() == "正在验证微信目标"
    assert "不要操作鼠标和键盘" in overlay.message.text()
    assert "测试群" in overlay.progress_label.text()
    assert overlay.windowFlags() & Qt.WindowDoesNotAcceptFocus
    assert not overlay.continue_button.isVisible()
    assert not overlay.postpone_button.isVisible()
