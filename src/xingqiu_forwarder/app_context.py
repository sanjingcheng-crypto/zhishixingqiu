from __future__ import annotations

from dataclasses import dataclass

from .input_monitor import PhysicalInputMonitor
from .paths import AppPaths
from .security import EncryptedFileVault, WindowsDpapiProtector
from .sender import SendCoordinator
from .send_session import SendSessionStore
from .storage import Storage
from .wechat import PyWeixinAdapter
from .zsxq_cli import ZsxqCli


@dataclass
class AppContext:
    paths: AppPaths
    storage: Storage
    vault: EncryptedFileVault
    wechat: PyWeixinAdapter
    zsxq: ZsxqCli
    input_monitor: PhysicalInputMonitor
    sender: SendCoordinator
    sessions: SendSessionStore

    @classmethod
    def create(cls) -> "AppContext":
        paths = AppPaths.discover()
        paths.ensure()
        protector = WindowsDpapiProtector()
        storage = Storage(paths.database, protector)
        vault = EncryptedFileVault(paths.records, paths.temporary, protector)
        wechat = PyWeixinAdapter()
        input_monitor = PhysicalInputMonitor()
        sessions = SendSessionStore(storage)
        sessions.recover_after_restart()
        sender = SendCoordinator(storage, vault, wechat, sessions=sessions)
        return cls(paths, storage, vault, wechat, ZsxqCli(), input_monitor, sender, sessions)
