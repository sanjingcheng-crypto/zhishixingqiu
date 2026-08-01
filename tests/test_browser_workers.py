from __future__ import annotations

from unittest.mock import Mock

from xingqiu_forwarder.browser import (
    BrowserLoginRequired,
    BrowserMembershipRequired,
    WebIdentity,
)
from xingqiu_forwarder.ui.browser_workers import BrowserLoginThread, UnifiedLoginThread
from xingqiu_forwarder.zsxq_cli import DeviceAuthorization, ZsxqIdentity


def test_unified_login_reuses_valid_web_session_without_interactive_browser(qtbot) -> None:
    browser = Mock()
    browser.check_login.return_value = WebIdentity("user-1", "测试用户")
    cli = Mock()
    cli.auth_status.return_value = ZsxqIdentity("user-1", "测试用户")
    thread = UnifiedLoginThread(browser, cli, "group-1")
    results = []
    thread.succeeded.connect(results.append)

    thread.run()

    assert results[0].web_identity == WebIdentity("user-1", "测试用户")
    browser.check_login.assert_called_once_with("group-1")
    browser.login_interactive.assert_not_called()


def test_unified_login_preserves_cookies_when_silent_check_fails(qtbot) -> None:
    browser = Mock()
    browser.check_login.side_effect = BrowserLoginRequired("登录失效")
    browser.login_interactive.return_value = WebIdentity("user-1", "测试用户")
    cli = Mock()
    cli.auth_status.return_value = ZsxqIdentity("user-1", "测试用户")
    thread = UnifiedLoginThread(browser, cli, "group-1")
    results = []
    thread.succeeded.connect(results.append)

    thread.run()

    assert results[0].web_identity == WebIdentity("user-1", "测试用户")
    browser.check_login.assert_called_once_with("group-1")
    browser.login_interactive.assert_called_once_with("group-1", force_relogin=False)


def test_unified_login_does_not_relogin_for_membership_or_paywall(qtbot) -> None:
    browser = Mock()
    error = BrowserMembershipRequired("已登录但需要付费加入")
    browser.check_login.side_effect = error
    cli = Mock()
    cli.auth_status.return_value = ZsxqIdentity("user-1", "测试用户")
    thread = UnifiedLoginThread(browser, cli, "group-1")
    failures = []
    thread.failed.connect(failures.append)

    thread.run()

    assert failures == [error]
    browser.login_interactive.assert_not_called()


def test_unified_login_does_not_turn_unknown_page_failure_into_login(qtbot) -> None:
    browser = Mock()
    error = RuntimeError("页面结构变化或暂时不可用")
    browser.check_login.side_effect = error
    cli = Mock()
    cli.auth_status.return_value = ZsxqIdentity("user-1", "测试用户")
    thread = UnifiedLoginThread(browser, cli, "group-1")
    failures = []
    thread.failed.connect(failures.append)

    thread.run()

    assert failures == [error]
    browser.login_interactive.assert_not_called()


def test_browser_login_thread_can_force_relogin_without_rechecking_skill(qtbot) -> None:
    browser = Mock()
    browser.login_interactive.return_value = WebIdentity("user-1", "测试用户")
    thread = BrowserLoginThread(browser, "group-1", force_relogin=True)
    results = []
    thread.succeeded.connect(results.append)

    thread.run()

    assert results[0] == WebIdentity("user-1", "测试用户")
    browser.login_interactive.assert_called_once_with("group-1", force_relogin=True)


def test_unified_login_can_force_web_relogin(qtbot) -> None:
    browser = Mock()
    browser.login_interactive.return_value = WebIdentity("user-1", "测试用户")
    cli = Mock()
    cli.auth_status.return_value = ZsxqIdentity("user-1", "测试用户")
    thread = UnifiedLoginThread(
        browser,
        cli,
        "group-1",
        force_web_relogin=True,
    )
    results = []
    thread.succeeded.connect(results.append)

    thread.run()

    assert results[0].web_identity == WebIdentity("user-1", "测试用户")
    browser.check_login.assert_not_called()
    browser.login_interactive.assert_called_once_with("group-1", force_relogin=True)


def test_unified_login_switches_account_by_logging_out_and_forcing_oauth(qtbot) -> None:
    browser = Mock()
    browser.authorize_skill_oauth.return_value = ZsxqIdentity("user-2", "新用户")
    cli = Mock()
    cli.begin_device_authorization.return_value = DeviceAuthorization(
        "device-code",
        "user-code",
        "https://garden.zsxq.com/authorize",
    )
    thread = UnifiedLoginThread(browser, cli, switch_account=True)
    results = []
    thread.succeeded.connect(results.append)

    thread.run()

    cli.logout.assert_called_once_with()
    cli.auth_status.assert_not_called()
    browser.authorize_skill_oauth.assert_called_once()
    assert browser.authorize_skill_oauth.call_args.kwargs["force_relogin"] is True
    assert results[0].skill_identity == ZsxqIdentity("user-2", "新用户")
    assert results[0].web_identity is None


def test_switch_account_rejects_same_identity_and_logs_it_out_again(qtbot) -> None:
    browser = Mock()
    browser.authorize_skill_oauth.side_effect = [
        ZsxqIdentity("user-1", "原用户"),
        ZsxqIdentity("user-1", "原用户"),
    ]
    cli = Mock()
    cli.begin_device_authorization.side_effect = [
        DeviceAuthorization("device-code-1", "user-code-1", "https://garden.zsxq.com/authorize"),
        DeviceAuthorization("device-code-2", "user-code-2", "https://garden.zsxq.com/authorize"),
    ]
    thread = UnifiedLoginThread(
        browser,
        cli,
        switch_account=True,
        previous_user_id="user-1",
    )
    results = []
    failures = []
    thread.succeeded.connect(results.append)
    thread.failed.connect(failures.append)

    thread.run()

    assert results == []
    assert len(failures) == 1
    assert "仍检测到原知识星球账号" in str(failures[0])
    assert browser.authorize_skill_oauth.call_count == 2
    assert cli.logout.call_count == 3


def test_switch_account_reopens_authorization_once_when_first_result_is_old_account(qtbot) -> None:
    browser = Mock()
    browser.authorize_skill_oauth.side_effect = [
        ZsxqIdentity("user-1", "原用户"),
        ZsxqIdentity("user-2", "新用户"),
    ]
    cli = Mock()
    cli.begin_device_authorization.side_effect = [
        DeviceAuthorization("device-code-1", "user-code-1", "https://garden.zsxq.com/authorize"),
        DeviceAuthorization("device-code-2", "user-code-2", "https://garden.zsxq.com/authorize"),
    ]
    thread = UnifiedLoginThread(
        browser,
        cli,
        switch_account=True,
        previous_user_id="user-1",
    )
    results = []
    failures = []
    progress = []
    thread.succeeded.connect(results.append)
    thread.failed.connect(failures.append)
    thread.progress.connect(progress.append)

    thread.run()

    assert failures == []
    assert results[0].skill_identity == ZsxqIdentity("user-2", "新用户")
    assert browser.authorize_skill_oauth.call_count == 2
    assert all(
        call.kwargs["force_relogin"] is True
        for call in browser.authorize_skill_oauth.call_args_list
    )
    assert cli.logout.call_count == 2
    assert any("重新打开" in message for message in progress)
