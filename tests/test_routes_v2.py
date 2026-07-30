from __future__ import annotations

from pathlib import Path

import pytest

from xingqiu_forwarder.models import TargetType, ValidationStatus
from xingqiu_forwarder.security import PlaintextProtector
from xingqiu_forwarder.storage import Storage


def storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "state.db", PlaintextProtector())


def add_planet(value: Storage, index: int = 1) -> None:
    value.upsert_monitored_planet(
        f"planet-{index}", f"星球 {index}", f"owner-{index}", f"星主 {index}"
    )


def test_planet_limit_is_ten(tmp_path: Path) -> None:
    value = storage(tmp_path)
    for index in range(1, 11):
        add_planet(value, index)

    with pytest.raises(ValueError, match="最多监控 10 个"):
        add_planet(value, 11)


def test_group_and_person_names_are_globally_unique(tmp_path: Path) -> None:
    value = storage(tmp_path)
    value.save_wechat_target("唯一名称", TargetType.GROUP)

    with pytest.raises(ValueError, match="同名目标"):
        value.save_wechat_target("唯一名称", TargetType.PERSON)


def test_duplicate_route_is_visible_but_disabled(tmp_path: Path) -> None:
    value = storage(tmp_path)
    add_planet(value)
    target = value.save_wechat_target("项目群", TargetType.GROUP)
    original = value.add_forward_route("planet-1", target.target_id, enabled=True)
    duplicate = value.add_forward_route("planet-1", target.target_id, enabled=True)

    assert original.enabled is True
    assert duplicate.enabled is False
    assert duplicate.duplicate_of_route_id == original.route_id
    with pytest.raises(ValueError, match="重复规则不能启用"):
        value.set_forward_route_enabled(duplicate.route_id, True)


def test_imported_pending_target_cannot_be_enabled(tmp_path: Path) -> None:
    value = storage(tmp_path)
    add_planet(value)
    target = value.save_wechat_target(
        "待验证好友",
        TargetType.PERSON,
        validation_status=ValidationStatus.PENDING,
    )
    route = value.add_forward_route("planet-1", target.target_id)

    with pytest.raises(ValueError, match="尚未验证"):
        value.set_forward_route_enabled(route.route_id, True)


def test_legacy_groups_migrate_to_disabled_routes(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    first = Storage(database, PlaintextProtector())
    first.set_setting("planet_id", "legacy-planet")
    first.set_setting("planet_name", "旧星球")
    first.set_setting("owner_id", "legacy-owner")
    first.set_setting("owner_name", "旧星主")
    first.add_target_group("旧群一")
    first.add_target_group("旧群二")

    migrated = Storage(database, PlaintextProtector())
    routes = migrated.list_forward_routes()

    assert [route.target_name for route in routes] == ["旧群一", "旧群二"]
    assert all(route.target_type is TargetType.GROUP for route in routes)
    assert all(not route.enabled for route in routes)
    assert all(route.validation_status is ValidationStatus.PENDING for route in routes)


def test_removing_last_active_route_disables_planet_and_waiting_candidates(
    tmp_path: Path,
) -> None:
    value = storage(tmp_path)
    add_planet(value)
    target = value.save_wechat_target("唯一好友", TargetType.PERSON)
    route = value.add_forward_route("planet-1", target.target_id, enabled=True)
    value.add_topic_candidate(
        planet_id="planet-1",
        owner_id="owner-1",
        topic_id="topic-1",
        published_at="2026-07-30T04:00:00+00:00",
        eligible_at="2026-07-30T04:10:00+00:00",
        route_ids=[route.route_id],
    )

    value.remove_forward_route(route.route_id)

    planet = next(item for item in value.list_monitored_planets() if item.planet_id == "planet-1")
    assert planet.enabled is False
    assert value.list_topic_candidates()[0]["status"] == "cancelled"
