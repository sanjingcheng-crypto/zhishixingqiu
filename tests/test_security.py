from __future__ import annotations

from xingqiu_forwarder.security import PlaintextProtector


def test_plaintext_protector_round_trip() -> None:
    protector = PlaintextProtector()
    encrypted = protector.protect("星球内容".encode())

    assert encrypted != "星球内容".encode()
    assert protector.unprotect(encrypted).decode() == "星球内容"

