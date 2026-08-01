from __future__ import annotations

from unittest.mock import Mock

import pytest

from xingqiu_forwarder.background_jobs import (
    CancellationToken,
    JobCancelled,
    TargetImportJob,
    UnifiedLoginJob,
)
from xingqiu_forwarder.browser import BrowserLoginRequired, WebIdentity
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


def test_switch_login_cancelled_after_new_oauth_logs_out_uncommitted_identity() -> None:
    token = CancellationToken()
    browser = Mock()
    cli = Mock()
    cli.begin_device_authorization.return_value = DeviceAuthorization(
        "device-code", "user-code", "https://example.test/authorize"
    )
    browser.authorize_skill_oauth.side_effect = lambda *_args, **_kwargs: (
        token.cancel() or ZsxqIdentity("user-2", "新用户")
    )

    with pytest.raises(JobCancelled):
        UnifiedLoginJob(browser, cli, switch_account=True).execute(
            token, lambda _value: None
        )

    assert cli.logout.call_count == 2
