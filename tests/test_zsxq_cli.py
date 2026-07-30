from __future__ import annotations

import json
import subprocess
from pathlib import Path

from xingqiu_forwarder.zsxq_cli import ZsxqCli


def test_begin_device_authorization_parses_cli_mixed_output(monkeypatch) -> None:
    cli = ZsxqCli(executable=Path("zsxq-cli.exe"))
    payload = {
        "ok": True,
        "data": {
            "device_code": "device-secret",
            "user_code": "ABCD-EFGH",
            "verification_uri_complete": "https://garden.zsxq.com/jasmine/index.html?code=ABCD-EFGH",
        },
    }

    def fake_run(*arguments: str, timeout=None):
        assert arguments == ("auth", "login", "--no-browser", "--no-wait", "--json")
        return subprocess.CompletedProcess(
            ["zsxq-cli.exe", *arguments],
            0,
            stdout="请在浏览器中完成授权\n" + json.dumps(payload),
            stderr="",
        )

    monkeypatch.setattr(cli, "_run", fake_run)
    authorization = cli.begin_device_authorization()

    assert authorization.device_code == "device-secret"
    assert authorization.user_code == "ABCD-EFGH"
    assert authorization.verification_uri_complete.startswith("https://garden.zsxq.com/")


def test_logout_uses_cli_auth_logout(monkeypatch) -> None:
    cli = ZsxqCli(executable=Path("zsxq-cli.exe"))
    calls = []

    def fake_run(*arguments, **_kwargs):
        calls.append(arguments)
        return subprocess.CompletedProcess(
            ["zsxq-cli.exe", *arguments],
            0,
            stdout="",
            stderr="",
        )

    monkeypatch.setattr(cli, "_run", fake_run)

    cli.logout()

    assert calls == [("auth", "logout")]


def test_owner_topic_ids_filters_latest_topics_by_owner(monkeypatch) -> None:
    cli = ZsxqCli(executable=Path("zsxq-cli.exe"))
    def run_json(*arguments):
        assert arguments == (
            "group",
            "+topics",
            "--group-id",
            "group-1",
            "--limit",
            "30",
            "--json",
        )
        return {
            "topics_brief": [
                {"topic_id": "new-topic", "owner": {"user_id": "owner-1"}},
                {"topic_id": "other-topic", "owner": {"user_id": "owner-2"}},
                {"topic_id": "old-topic", "owner": {"user_id": "owner-1"}},
            ]
        }

    monkeypatch.setattr(cli, "run_json", run_json)

    assert cli.owner_topic_ids("group-1", "owner-1") == [
        "new-topic",
        "old-topic",
    ]


def test_owner_topics_excludes_non_talk_topics(monkeypatch) -> None:
    cli = ZsxqCli(executable=Path("zsxq-cli.exe"))
    monkeypatch.setattr(
        cli,
        "run_json",
        lambda *args: {
            "topics_brief": [
                {"topic_id": "talk-1", "type": "talk", "owner": {"user_id": "owner-1"}},
                {"topic_id": "question-1", "type": "question", "owner": {"user_id": "owner-1"}},
                {"topic_id": "talk-2", "type": "talk", "owner": {"user_id": "owner-2"}},
            ]
        },
    )

    assert [item["topic_id"] for item in cli.owner_topics("group-1", "owner-1")] == [
        "talk-1"
    ]
