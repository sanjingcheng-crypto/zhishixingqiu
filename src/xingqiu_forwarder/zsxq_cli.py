from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .paths import installation_root


@dataclass(frozen=True)
class ZsxqIdentity:
    user_id: str
    name: str


@dataclass(frozen=True)
class ZsxqGroup:
    group_id: str
    name: str
    owner_id: str
    owner_name: str
    owner_avatar_url: str = ""


@dataclass(frozen=True)
class DeviceAuthorization:
    device_code: str
    user_code: str
    verification_uri_complete: str


class ZsxqCliError(RuntimeError):
    pass


def is_skill_permission_error(error: BaseException | str) -> bool:
    """Return whether the CLI explicitly reports a planet Skill permission gap."""
    text = str(error).casefold()
    permission_markers = (
        "permission",
        "skill permission",
        "\u6743\u9650",
        "\u672a\u5f00\u901a",
    )
    scope_markers = ("get_group_topics", "mcp tool error", "skill")
    return any(marker in text for marker in permission_markers) and any(
        marker in text for marker in scope_markers
    )


class ZsxqCli:
    def __init__(self, executable: Path | None = None, timeout: int = 45) -> None:
        self.executable = executable or self.discover_executable()
        self.timeout = timeout

    @staticmethod
    def discover_executable() -> Path:
        override = os.environ.get("XINGQIU_FORWARDER_ZSXQ_CLI")
        candidates = [
            Path(override) if override else None,
            installation_root() / "vendor" / "zsxq-cli" / "zsxq-cli.exe",
            Path(shutil.which("zsxq-cli") or "") if shutil.which("zsxq-cli") else None,
            Path(os.environ.get("LOCALAPPDATA", "")) / "pnpm" / "bin" / "zsxq-cli.CMD",
        ]
        for candidate in candidates:
            if candidate and candidate.is_file():
                return candidate.resolve()
        raise FileNotFoundError("未找到知识星球官方 CLI")

    def auth_status(self) -> ZsxqIdentity:
        payload = self.run_json("auth", "status", "--json")
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            value = payload["data"]
        elif isinstance(payload, dict) and isinstance(payload.get("user"), dict):
            value = payload["user"]
        else:
            value = payload
        if not isinstance(value, dict) or value.get("loggedIn") is False:
            raise ZsxqCliError("知识星球 Skill 尚未授权")
        return ZsxqIdentity(
            user_id=str(value.get("userId") or value.get("user_id") or value.get("id") or ""),
            name=str(value.get("userName") or value.get("name") or value.get("nickname") or ""),
        )

    def logout(self) -> None:
        self._run("auth", "logout")

    def begin_device_authorization(self) -> DeviceAuthorization:
        payload = self._run_mixed_json(
            "auth", "login", "--no-browser", "--no-wait", "--json"
        )
        value = payload.get("data", payload) if isinstance(payload, dict) else {}
        device_code = str(value.get("device_code") or "")
        user_code = str(value.get("user_code") or "")
        verification_uri = str(value.get("verification_uri_complete") or "")
        if not all((device_code, user_code, verification_uri)):
            raise ZsxqCliError("知识星球 Skill 未返回完整的设备授权信息")
        return DeviceAuthorization(device_code, user_code, verification_uri)

    def finish_device_authorization(self, device_code: str) -> ZsxqIdentity:
        if not device_code:
            raise ValueError("设备授权码不能为空")
        self._run_mixed_json(
            "auth",
            "login",
            "--device-code",
            device_code,
            "--no-browser",
            "--json",
            timeout=650,
        )
        return self.auth_status()

    def list_groups(self) -> list[ZsxqGroup]:
        payload = self.run_json("group", "+list", "--json")
        values = payload.get("groups", payload) if isinstance(payload, dict) else payload
        if not isinstance(values, list):
            raise ZsxqCliError("知识星球列表响应格式不正确")
        return [
            self._parse_group(item)
            for item in values
        ]

    @staticmethod
    def _parse_group(item: dict[str, Any]) -> ZsxqGroup:
        owner = item.get("owner") if isinstance(item.get("owner"), dict) else {}
        return ZsxqGroup(
            group_id=str(item.get("group_id") or item.get("id")),
            name=str(item.get("name") or item.get("group_name") or ""),
            owner_id=str(owner.get("user_id") or owner.get("id") or ""),
            owner_name=str(owner.get("name") or owner.get("alias") or ""),
            owner_avatar_url=str(owner.get("avatar_url") or ""),
        )

    def hashtag_counts(self, group_id: str) -> dict[str, dict[str, Any]]:
        payload = self.run_json("group", "+hashtags", "--group-id", str(group_id), "--json")
        values = payload.get("hashtags", payload) if isinstance(payload, dict) else payload
        if not isinstance(values, list):
            raise ZsxqCliError("知识星球标签响应格式不正确")
        return {
            str(item["hashtag_id"]): {
                "title": str(item.get("title", "")),
                "topics_count": int(item.get("topics_count", 0)),
            }
            for item in values
        }

    def owner_topic_ids(
        self,
        group_id: str,
        owner_id: str,
        *,
        limit: int = 30,
    ) -> list[str]:
        return [
            str(item.get("topic_id") or item.get("id") or "")
            for item in self.owner_topics(group_id, owner_id, limit=limit)
            if str(item.get("topic_id") or item.get("id") or "")
        ]

    def owner_topics(
        self,
        group_id: str,
        owner_id: str,
        *,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Return the official CLI topic summaries for one exact star owner."""
        payload = self.run_json(
            "group",
            "+topics",
            "--group-id",
            str(group_id),
            "--limit",
            str(limit),
            "--json",
        )
        values = payload.get("topics_brief", payload) if isinstance(payload, dict) else payload
        if not isinstance(values, list):
            raise ZsxqCliError("知识星球主题列表响应格式不正确")
        topics: list[dict[str, Any]] = []
        for item in values:
            if not isinstance(item, dict):
                continue
            owner = item.get("owner") if isinstance(item.get("owner"), dict) else {}
            if str(owner.get("user_id") or owner.get("id") or "") != str(owner_id):
                continue
            if str(item.get("type") or "talk").casefold() not in {"talk", "flow"}:
                continue
            if str(item.get("topic_id") or item.get("id") or ""):
                topics.append(dict(item))
        return topics

    def topic_info(self, topic_id: str) -> dict[str, Any]:
        payload = self.run_json(
            "topic",
            "+detail",
            "--topic-id",
            str(topic_id),
            "--json",
        )
        value = payload.get("topic", payload) if isinstance(payload, dict) else payload
        if not isinstance(value, dict):
            raise ZsxqCliError("知识星球主题详情响应格式不正确")
        return dict(value)

    def topic_comments(
        self,
        topic_id: str,
        *,
        page_size: int = 30,
        max_pages: int = 50,
    ) -> list[dict[str, Any]]:
        comments: list[dict[str, Any]] = []
        index = ""
        for _page in range(max_pages):
            params: dict[str, Any] = {
                "topic_id": str(topic_id),
                "count": int(page_size),
            }
            if index:
                params["index"] = index
            payload = self.run_json(
                "api",
                "call",
                "get_topic_comments",
                "--params",
                json.dumps(params, ensure_ascii=False),
            )
            values = payload.get("comments", []) if isinstance(payload, dict) else []
            if not isinstance(values, list):
                raise ZsxqCliError("知识星球评论响应格式不正确")
            comments.extend(dict(item) for item in values if isinstance(item, dict))
            has_more = bool(payload.get("has_more")) if isinstance(payload, dict) else False
            next_index = str(payload.get("index") or "") if isinstance(payload, dict) else ""
            if not has_more:
                return comments
            if not next_index or next_index == index:
                raise ZsxqCliError("知识星球评论分页游标无效")
            index = next_index
        raise ZsxqCliError("知识星球评论页数超过安全上限")

    def run_json(self, *arguments: str) -> Any:
        completed = self._run(*arguments)
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise ZsxqCliError("知识星球 CLI 未返回有效 JSON") from error
        if isinstance(payload, dict) and payload.get("success") is False:
            raise ZsxqCliError(str(payload.get("error") or "知识星球请求失败"))
        return payload

    def _run_mixed_json(self, *arguments: str, timeout: int | None = None) -> Any:
        completed = self._run(*arguments, timeout=timeout)
        output = completed.stdout
        start = output.find("{")
        end = output.rfind("}")
        if start < 0 or end < start:
            raise ZsxqCliError("知识星球 CLI 未返回设备授权 JSON")
        try:
            return json.loads(output[start : end + 1])
        except json.JSONDecodeError as error:
            raise ZsxqCliError("知识星球 CLI 设备授权响应格式不正确") from error

    def _run(self, *arguments: str, timeout: int | None = None) -> subprocess.CompletedProcess[str]:
        completed = subprocess.run(
            [str(self.executable), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout or self.timeout,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout).strip()
            raise ZsxqCliError(message or f"知识星球 CLI 退出码：{completed.returncode}")
        return completed
