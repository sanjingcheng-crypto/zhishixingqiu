from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..app_context import AppContext
from ..browser import KnowledgePlanetBrowser
from ..pipeline import DetectionPipeline, ManualPostPreparation
from ..renderer import PostRenderer
from ..topic_reader import TopicCandidate


class ManualLatestThread(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        context: AppContext,
        topic_id: str | None = None,
        selected_post: TopicCandidate | None = None,
    ) -> None:
        super().__init__()
        self.context = context
        self.topic_id = topic_id
        self.selected_post = selected_post

    def run(self) -> None:
        pipeline = DetectionPipeline(
            storage=self.context.storage,
            paths=self.context.paths,
            browser=KnowledgePlanetBrowser(
                self.context.paths,
                cli=self.context.zsxq,
            ),
            renderer=PostRenderer(self.context.vault),
        )
        try:
            result: ManualPostPreparation = pipeline.prepare_manual_send(
                self.topic_id,
                selected_post=self.selected_post,
            )
        except Exception as error:
            self.failed.emit(str(error))
            return
        self.succeeded.emit(result)
