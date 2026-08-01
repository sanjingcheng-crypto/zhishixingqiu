from __future__ import annotations

from typing import Any, Callable, Protocol

from PySide6.QtCore import QThread, Signal

from ..background_jobs import CancellationToken, JobCancelled


class SynchronousJob(Protocol):
    def execute(
        self,
        cancellation: CancellationToken,
        progress: Callable[[str], None],
    ) -> Any: ...


class CooperativeJobThread(QThread):
    """Qt lifecycle adapter for synchronously testable cooperative jobs."""

    progress = Signal(str)
    succeeded = Signal(object)
    failed = Signal(object)
    cancelled = Signal()
    cooperative_cancellation = True

    def __init__(
        self,
        job: SynchronousJob,
        *,
        success_mapper: Callable[[Any], Any] | None = None,
        failure_mapper: Callable[[Exception], Any] | None = None,
    ) -> None:
        super().__init__()
        self.job = job
        self.cancellation = CancellationToken()
        self.success_mapper = success_mapper or (lambda value: value)
        self.failure_mapper = failure_mapper or (lambda error: error)

    def request_cancel(self) -> None:
        self.cancellation.cancel()
        super().requestInterruption()

    def requestInterruption(self) -> None:
        self.request_cancel()

    def run(self) -> None:
        try:
            result = self.job.execute(self.cancellation, self.progress.emit)
            self.cancellation.checkpoint()
        except JobCancelled:
            self.cancelled.emit()
            return
        except Exception as error:
            self.failed.emit(self.failure_mapper(error))
            return
        self.succeeded.emit(self.success_mapper(result))
