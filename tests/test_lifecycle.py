from __future__ import annotations

from datetime import date

from xingqiu_forwarder.lifecycle import days_until_expiry, ensure_install_id, is_build_expired
from xingqiu_forwarder.security import PlaintextProtector
from xingqiu_forwarder.storage import Storage


def test_build_expiry_boundary() -> None:
    assert days_until_expiry(date(2026, 9, 20)) == 7
    assert not is_build_expired(date(2026, 9, 27))
    assert is_build_expired(date(2026, 9, 28))


def test_install_id_is_generated_once(tmp_path) -> None:
    storage = Storage(tmp_path / "state.db", PlaintextProtector())
    first = ensure_install_id(storage)
    assert first
    assert ensure_install_id(storage) == first
