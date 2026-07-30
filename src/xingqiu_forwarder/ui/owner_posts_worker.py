from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..app_context import AppContext
from ..article_cache import OwnerPostsService


class OwnerPostsThread(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, context: AppContext, *, force_full: bool = False) -> None:
        super().__init__()
        self.context = context
        self.force_full = force_full

    def run(self) -> None:
        try:
            result = OwnerPostsService(self.context).load(force_full=self.force_full)
        except Exception as error:
            self.failed.emit(str(error))
            return
        self.succeeded.emit(result)
