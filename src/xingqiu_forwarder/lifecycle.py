from __future__ import annotations

from datetime import date
from uuid import uuid4

from .storage import Storage
from .version import BUILD_EXPIRES_ON


def days_until_expiry(today: date | None = None) -> int:
    return (date.fromisoformat(BUILD_EXPIRES_ON) - (today or date.today())).days


def is_build_expired(today: date | None = None) -> bool:
    return days_until_expiry(today) < 0


def ensure_install_id(storage: Storage) -> str:
    current = str(storage.get_setting("install_id", ""))
    if current:
        return current
    generated = str(uuid4())
    storage.set_setting("install_id", generated)
    return generated
