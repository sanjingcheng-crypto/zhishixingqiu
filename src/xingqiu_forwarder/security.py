from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from pathlib import Path
from typing import Iterator, Protocol

from .file_names import safe_windows_filename


class Protector(Protocol):
    def protect(self, value: bytes) -> bytes: ...

    def unprotect(self, value: bytes) -> bytes: ...


class WindowsDpapiProtector:
    """Encrypt data for the current Windows user with DPAPI."""

    def __init__(self, description: str = "XingqiuForwarder") -> None:
        if os.name != "nt":
            raise RuntimeError("Windows DPAPI is only available on Windows")
        self.description = description

    def protect(self, value: bytes) -> bytes:
        import win32crypt

        return win32crypt.CryptProtectData(
            value,
            self.description,
            None,
            None,
            None,
            0,
        )

    def unprotect(self, value: bytes) -> bytes:
        import win32crypt

        _description, decrypted = win32crypt.CryptUnprotectData(
            value,
            None,
            None,
            None,
            0,
        )
        return decrypted


class PlaintextProtector:
    """Deterministic test-only protector; never selected by the application."""

    def protect(self, value: bytes) -> bytes:
        return b"TEST:" + value

    def unprotect(self, value: bytes) -> bytes:
        if not value.startswith(b"TEST:"):
            raise ValueError("Invalid test payload")
        return value[5:]


class EncryptedFileVault:
    def __init__(self, root: Path, temporary: Path, protector: Protector) -> None:
        self.root = root
        self.temporary = temporary
        self.protector = protector
        self.root.mkdir(parents=True, exist_ok=True)
        self.temporary.mkdir(parents=True, exist_ok=True)

    def store(self, relative_name: str, content: bytes) -> Path:
        destination = (self.root / relative_name).resolve()
        if self.root.resolve() not in destination.parents:
            raise ValueError("Vault destination escapes records directory")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".tmp")
        temporary.write_bytes(self.protector.protect(content))
        os.replace(temporary, destination)
        return destination

    def read(self, encrypted_path: Path) -> bytes:
        resolved = encrypted_path.resolve(strict=True)
        if self.root.resolve() not in resolved.parents:
            raise ValueError("Vault path is outside records directory")
        return self.protector.unprotect(resolved.read_bytes())

    @contextlib.contextmanager
    def materialize(
        self,
        encrypted_path: Path,
        suffix: str = ".png",
        display_name: str | None = None,
    ) -> Iterator[Path]:
        if display_name:
            safe_name = safe_windows_filename(display_name)
            temporary_dir = Path(
                tempfile.mkdtemp(prefix="xingqiu-forwarder-", dir=self.temporary)
            )
            temporary = temporary_dir / safe_name
            try:
                temporary.write_bytes(self.read(encrypted_path))
                yield temporary
            finally:
                shutil.rmtree(temporary_dir, ignore_errors=True)
            return
        handle = tempfile.NamedTemporaryFile(
            prefix="xingqiu-forwarder-",
            suffix=suffix,
            dir=self.temporary,
            delete=False,
        )
        temporary = Path(handle.name)
        try:
            handle.write(self.read(encrypted_path))
            handle.flush()
            handle.close()
            yield temporary
        finally:
            try:
                temporary.unlink(missing_ok=True)
            finally:
                if not handle.closed:
                    handle.close()
