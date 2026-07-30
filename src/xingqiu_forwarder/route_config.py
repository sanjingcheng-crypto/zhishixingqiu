from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .models import ForwardRoute, TargetType


CSV_FIELDS = (
    "planet_id",
    "planet_name",
    "owner_id",
    "owner_name",
    "target_name",
    "target_type",
    "enabled",
    "position",
)


@dataclass(frozen=True)
class RouteCsvRow:
    planet_id: str
    planet_name: str
    owner_id: str
    owner_name: str
    target_name: str
    target_type: TargetType
    enabled: bool
    position: int


def export_routes_csv(path: Path, routes: Iterable[ForwardRoute]) -> Path:
    resolved = path.expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    with resolved.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for route in routes:
            writer.writerow(
                {
                    "planet_id": route.planet_id,
                    "planet_name": route.planet_name,
                    "owner_id": route.owner_id,
                    "owner_name": route.owner_name,
                    "target_name": route.target_name,
                    "target_type": route.target_type.value,
                    "enabled": "1" if route.enabled else "0",
                    "position": route.position,
                }
            )
    return resolved


def read_routes_csv(path: Path) -> list[RouteCsvRow]:
    resolved = path.expanduser().resolve(strict=True)
    if resolved.suffix.casefold() != ".csv":
        raise ValueError("请选择 CSV 路由配置文件")
    if resolved.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("CSV 文件超过 2 MB，拒绝导入")
    with resolved.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = [field for field in CSV_FIELDS if field not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"CSV 缺少字段：{'、'.join(missing)}")
        rows: list[RouteCsvRow] = []
        for line_number, value in enumerate(reader, start=2):
            try:
                row = RouteCsvRow(
                    planet_id=str(value["planet_id"]).strip(),
                    planet_name=str(value["planet_name"]).strip(),
                    owner_id=str(value["owner_id"]).strip(),
                    owner_name=str(value["owner_name"]).strip(),
                    target_name=str(value["target_name"]).strip(),
                    target_type=TargetType(str(value["target_type"]).strip()),
                    enabled=str(value["enabled"]).strip().casefold() in {"1", "true", "yes", "是"},
                    position=int(str(value["position"]).strip()),
                )
            except Exception as error:
                raise ValueError(f"CSV 第 {line_number} 行格式错误：{error}") from error
            if not all(
                (row.planet_id, row.planet_name, row.owner_id, row.owner_name, row.target_name)
            ):
                raise ValueError(f"CSV 第 {line_number} 行包含空字段")
            rows.append(row)
    if len(rows) > 50:
        raise ValueError("CSV 最多包含 50 条转发规则")
    return rows
