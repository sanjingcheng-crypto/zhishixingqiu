from __future__ import annotations

from unittest.mock import Mock

import pytest

from xingqiu_forwarder.background_jobs import (
    CancellationToken,
    JobCancelled,
    TargetImportJob,
    UnifiedLoginJob,
)
from xingqiu_forwarder.browser import (
    BrowserLoginRequired,
    BrowserMembershipRequired,
    WebIdentity,
)
from xingqiu_forwarder.zsxq_cli import DeviceAuthorization, ZsxqIdentity


def test_target_import_runs_synchronously_and_returns_only_after_all_validate() -> None:
    wechat = Mock()
    progress: list[str] = []

    result = TargetImportJob(wechat, ["群一", "群二"]).execute(
        CancellationToken(), progress.append
    )

    assert result == ("群一", "群二")
    assert [call.args[0] for call in wechat.validate_target.call_args_list] == [
        "群一",
        "群二",
    ]
    assert progress == ["正在验证 1/2：群一", "正在验证 2/2：群二"]


def test_target_import_cancels_at_safe_checkpoint_without_partial_result() -> None:
    token = CancellationToken()
    wechat = Mock()
    wechat.validate_target.side_effect = lambda *_args, **_kwargs: token.cancel()

    with pytest.raises(JobCancelled):
        TargetImportJob(wechat, ["群一", "群二"]).execute(token, lambda _value: None)

    wechat.validate_target.assert_called_once_with("群一", require_group=True)


def test_unified_login_runs_synchronously_without_qthread() -> None:
    browser = Mock()
    browser.check_login.side_effect = BrowserLoginRequired("登录失效")
    browser.login_interactive.return_value = WebIdentity("user-1", "用户")
    cli = Mock()
    cli.auth_status.return_value = ZsxqIdentity("user-1", "用户")

    result = UnifiedLoginJob(browser, cli, "group-1").execute(
        CancellationToken(), lambda _value: None
    )

    assert result.skill_identity == ZsxqIdentity("user-1", "用户")
    assert result.web_identity == WebIdentity("user-1", "用户")


def test_switch_login_cancelled_before_logout_does_not_mutate_authorization() -> None:
    token = CancellationToken()
    token.cancel()
    cli = Mock()

    with pytest.raises(JobCancelled):
        UnifiedLoginJob(Mock(), cli, switch_account=True).execute(
            token, lambda _value: None
        )

    cli.logout.assert_not_called()


def test_switch_login_defers_cancel_after_logout_until_new_identity_is_complete() -> None:
    token = CancellationToken()
    browser = Mock()
    cli = Mock()
    cli.begin_device_authorization.return_value = DeviceAuthorization(
        "device-code", "user-code", "https://example.test/authorize"
    )
    browser.authorize_skill_oauth.side_effect = lambda *_args, **_kwargs: (
        token.cancel() or ZsxqIdentity("user-2", "新用户")
    )

    result = UnifiedLoginJob(browser, cli, switch_account=True).execute(
        token, lambda _value: None
    )

    assert result.skill_identity == ZsxqIdentity("user-2", "新用户")
    cli.logout.assert_called_once_with()
    assert token.cancelled is False


def test_target_import_timeout_wins_when_blocking_validation_then_fails() -> None:
    token = CancellationToken()
    wechat = Mock()

    def fail_after_cancel(*_args, **_kwargs):
        token.cancel()
        raise RuntimeError("微信调用失败")

    wechat.validate_target.side_effect = fail_after_cancel

    with pytest.raises(JobCancelled):
        TargetImportJob(wechat, ["群一"]).execute(token, lambda _value: None)


@pytest.mark.parametrize(
    "error",
    [BrowserMembershipRequired("需要加入"), RuntimeError("页面结构变化")],
)
def test_unified_login_reports_non_login_web_failures_without_relogin(error) -> None:
    browser = Mock()
    browser.check_login.side_effect = error
    cli = Mock()
    cli.auth_status.return_value = ZsxqIdentity("user-1", "用户")

    with pytest.raises(type(error), match=str(error)):
        UnifiedLoginJob(browser, cli, "group-1").execute(
            CancellationToken(), lambda _value: None
        )

    browser.login_interactive.assert_not_called()


def test_unified_login_can_force_web_relogin() -> None:
    browser = Mock()
    browser.login_interactive.return_value = WebIdentity("user-1", "用户")
    cli = Mock()
    cli.auth_status.return_value = ZsxqIdentity("user-1", "用户")

    result = UnifiedLoginJob(
        browser, cli, "group-1", force_web_relogin=True
    ).execute(CancellationToken(), lambda _value: None)

    assert result.web_identity == WebIdentity("user-1", "用户")
    browser.check_login.assert_not_called()


def test_switch_login_retries_old_identity_once_then_accepts_new_identity() -> None:
    browser = Mock()
    browser.authorize_skill_oauth.side_effect = [
        ZsxqIdentity("user-1", "旧用户"),
        ZsxqIdentity("user-2", "新用户"),
    ]
    cli = Mock()
    cli.begin_device_authorization.side_effect = [
        DeviceAuthorization("code-1", "one", "https://example.test/one"),
        DeviceAuthorization("code-2", "two", "https://example.test/two"),
    ]

    result = UnifiedLoginJob(
        browser,
        cli,
        switch_account=True,
        previous_user_id="user-1",
    ).execute(CancellationToken(), lambda _value: None)

    assert result.skill_identity == ZsxqIdentity("user-2", "新用户")
    assert browser.authorize_skill_oauth.call_count == 2
    assert cli.logout.call_count == 2


def test_switch_login_rejects_old_identity_after_retry() -> None:
    browser = Mock()
    browser.authorize_skill_oauth.return_value = ZsxqIdentity("user-1", "旧用户")
    cli = Mock()
    cli.begin_device_authorization.side_effect = [
        DeviceAuthorization("code-1", "one", "https://example.test/one"),
        DeviceAuthorization("code-2", "two", "https://example.test/two"),
    ]

    with pytest.raises(RuntimeError, match="仍检测到原知识星球账号"):
        UnifiedLoginJob(
            browser,
            cli,
            switch_account=True,
            previous_user_id="user-1",
        ).execute(CancellationToken(), lambda _value: None)


def test_switch_login_defers_cancel_through_web_relogin_checkpoint() -> None:
    token = CancellationToken()
    browser = Mock()
    browser.authorize_skill_oauth.return_value = ZsxqIdentity("user-2", "新用户")
    browser.check_login.side_effect = lambda _group_id: (
        token.cancel() or (_ for _ in ()).throw(BrowserLoginRequired("登录失效"))
    )
    browser.login_interactive.return_value = WebIdentity("user-2", "新用户")
    cli = Mock()
    cli.begin_device_authorization.return_value = DeviceAuthorization(
        "code", "one", "https://example.test/one"
    )

    result = UnifiedLoginJob(
        browser, cli, "group-1", switch_account=True
    ).execute(token, lambda _value: None)

    assert result.web_identity == WebIdentity("user-2", "新用户")
    assert token.cancelled is False
