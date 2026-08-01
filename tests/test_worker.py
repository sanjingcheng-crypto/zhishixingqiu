from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from xingqiu_forwarder import worker


class FakeStorage:
    def __init__(self, settings: dict[str, object]) -> None:
        self.settings = settings

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key, value) -> None:
        self.settings[key] = value


class FakeCli:
    def __init__(self, observed: list[str]) -> None:
        self.observed = observed

    def owner_topics(self, group_id: str, owner_id: str, *, limit: int) -> list[dict]:
        assert group_id == "group-1"
        assert owner_id == "owner-1"
        assert limit == 30
        return [
            {"topic_id": topic_id, "owner": {"user_id": owner_id}}
            for topic_id in self.observed
        ]


def prepare_worker(monkeypatch, storage: FakeStorage, observed: list[str]) -> None:
    paths = SimpleNamespace(database=Path("state.db"), ensure=lambda: None)
    monkeypatch.setattr(worker.AppPaths, "discover", lambda: paths)
    monkeypatch.setattr(worker, "WindowsDpapiProtector", lambda: object())
    monkeypatch.setattr(worker, "Storage", lambda *_args: storage)
    monkeypatch.setattr(worker, "ZsxqCli", lambda: FakeCli(observed))
    monkeypatch.setattr(worker, "is_build_expired", lambda: False)


def monitored_storage(**extra) -> FakeStorage:
    return FakeStorage(
        {
            "monitor_enabled": True,
            "planet_id": "group-1",
            "owner_id": "owner-1",
            "known_topic_ids": [],
            **extra,
        }
    )


def test_empty_owner_topic_baseline_initializes_only_once(monkeypatch) -> None:
    storage = monitored_storage()
    prepare_worker(monkeypatch, storage, [])

    first = worker.check_skill_once()
    second = worker.check_skill_once()

    assert first.status == "baseline_initialized"
    assert second.status == "unchanged"
    assert storage.settings["owner_topic_baseline"] == []
    assert storage.settings["known_topic_baseline_initialized"] is True


def test_first_snapshot_is_safe_baseline_and_does_not_run_browser(monkeypatch) -> None:
    storage = monitored_storage(known_topic_ids=["old-topic"])
    prepare_worker(monkeypatch, storage, ["current-topic", "old-topic"])
    pipeline = SimpleNamespace(run_browser_check=lambda: (_ for _ in ()).throw(
        AssertionError("首次主题快照不应抓取或排队")
    ))
    monkeypatch.setattr(worker, "_pipeline", lambda *_args: pipeline)

    result = worker.check_skill_once()

    assert result.status == "baseline_initialized"
    assert storage.settings["known_topic_ids"] == ["old-topic", "current-topic"]


def test_topic_change_triggers_browser_pipeline_and_updates_baseline(monkeypatch) -> None:
    storage = monitored_storage(
        owner_topic_baseline=["old-topic"],
        known_topic_ids=["old-topic"],
        known_topic_baseline_initialized=True,
    )
    prepare_worker(monkeypatch, storage, ["new-topic", "old-topic"])
    pipeline = SimpleNamespace(
        run_browser_check=lambda: SimpleNamespace(
            status="processed", discovered=1, queued=1, needs_attention=0
        )
    )
    monkeypatch.setattr(worker, "_pipeline", lambda *_args: pipeline)

    result = worker.check_skill_once()

    assert result.status == "processed"
    assert result.detail == "发现 1 篇，排队 1 篇，需处理 0 篇"
    assert storage.settings["owner_topic_baseline"] == ["new-topic", "old-topic"]
