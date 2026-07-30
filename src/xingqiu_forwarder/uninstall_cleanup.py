from __future__ import annotations

from .scheduler import WindowsTaskScheduler
from .zsxq_cli import ZsxqCli


def prepare_uninstall(*, clear_credentials: bool) -> list[str]:
    """Remove non-file state while the installed helpers are still available."""
    errors: list[str] = []
    try:
        WindowsTaskScheduler().remove()
    except Exception as error:
        errors.append(f"计划任务清理失败：{error}")
    if clear_credentials:
        try:
            ZsxqCli().logout()
        except Exception as error:
            errors.append(f"知识星球系统凭据清理失败：{error}")
    return errors
