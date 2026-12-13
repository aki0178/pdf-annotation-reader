from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Layer:
    name: str
    visible: bool = True
    locked: bool = False


class LayerService:
    """注釈レイヤーの状態を担当する。OCG保存は第4段階でPDFコアへ接続する。"""

    def __init__(self, names: list[str]):
        self.layers = [Layer(name) for name in names]

    def is_selectable(self, layer_name: str) -> bool:
        for layer in self.layers:
            if layer.name == layer_name:
                return layer.visible and not layer.locked
        return True
