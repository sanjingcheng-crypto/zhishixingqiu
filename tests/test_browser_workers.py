from __future__ import annotations

from unittest.mock import Mock

from xingqiu_forwarder.background_jobs import CancellationToken, JobCancelled
from xingqiu_forwarder.browser import WebIdentity
from xingqiu_forwarder.ui.browser_workers import BrowserLoginThread, UnifiedLoginThread


def test_browser_login_thread_maps_success_signal(qtbot) -> None:
    browser = Mock()
    identity = WebIdentity("user-1", "用户")
    browser.login_interactive.return_value = identity
    thread = BrowserLoginThread(browser, "group-1", force_relogin=True)
    results = []
    thread.succeeded.connect(results.append)

    thread.run()

    assert results == [identity]


def test_unified_login_qt_adapter_maps_job_result(qtbot) -> None:
    browser = Mock()
    cli = Mock()
    thread = UnifiedLoginThread(browser, cli)
    expected = object()
    thread.job.execute = Mock(return_value=expected)
    results = []
    thread.succeeded.connect(results.append)

    thread.run()

    assert results == [expected]


def test_unified_login_qt_adapter_maps_cooperative_cancel(qtbot) -> None:
    thread = UnifiedLoginThread(Mock(), Mock())
    thread.job.execute = Mock(side_effect=JobCancelled("cancelled"))
    cancelled = []
    failures = []
    thread.cancelled.connect(lambda: cancelled.append(True))
    thread.failed.connect(failures.append)

    thread.run()

    assert cancelled == [True]
    assert failures == []
