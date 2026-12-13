from __future__ import annotations

import copy

from .models import Annotation


class History:
    """注釈一覧のスナップショットによるUndo/Redo。

    初期版では単純さを優先する。将来、コマンド方式へ置き換えられるよう
    UIからはこのクラスだけを通して履歴を扱う。
    """

    def __init__(self, limit: int = 100):
        self.limit = limit
        self._undo: list[list[Annotation]] = []
        self._redo: list[list[Annotation]] = []

    def push(self, annotations: list[Annotation]) -> None:
        self._undo.append(copy.deepcopy(annotations))
        if len(self._undo) > self.limit:
            self._undo.pop(0)
        self._redo.clear()

    def undo(self, current: list[Annotation]) -> list[Annotation] | None:
        if not self._undo:
            return None
        self._redo.append(copy.deepcopy(current))
        return self._undo.pop()

    def redo(self, current: list[Annotation]) -> list[Annotation] | None:
        if not self._redo:
            return None
        self._undo.append(copy.deepcopy(current))
        return self._redo.pop()
