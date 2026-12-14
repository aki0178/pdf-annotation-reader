from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Layer:
    name: str
    visible: bool = True
    locked: bool = False


class LayerService:
    """注釈レイヤーの状態を担当する。PDFへのOCG保存はPDFコアが行う。"""

    def __init__(self, names: list[str], default_layer: str | None = None):
        self.layers: list[Layer] = []
        for name in names:
            self.ensure(name)
        if not self.layers:
            self.ensure(default_layer or "注釈")
        self.active_layer = (
            default_layer if default_layer and self.get(default_layer) else self.layers[0].name
        )

    def get(self, name: str) -> Layer | None:
        for layer in self.layers:
            if layer.name == name:
                return layer
        return None

    def ensure(self, name: str, visible: bool = True) -> Layer:
        layer = self.get(name)
        if layer is None:
            layer = Layer(name=name, visible=visible)
            self.layers.append(layer)
        return layer

    def add(self, name: str) -> Layer:
        layer = self.ensure(name)
        self.active_layer = layer.name
        return layer

    def rename(self, old_name: str, new_name: str) -> bool:
        layer = self.get(old_name)
        if layer is None or not new_name or self.get(new_name) is not None:
            return False
        layer.name = new_name
        if self.active_layer == old_name:
            self.active_layer = new_name
        return True

    def remove(self, name: str) -> str | None:
        """レイヤーを外し、注釈の移動先レイヤー名を返す。最後の1つは外さない。"""
        if len(self.layers) <= 1 or self.get(name) is None:
            return None
        self.layers = [layer for layer in self.layers if layer.name != name]
        if self.active_layer == name:
            self.active_layer = self.layers[0].name
        return self.layers[0].name

    def set_visible(self, name: str, visible: bool) -> None:
        layer = self.ensure(name)
        layer.visible = visible

    def set_locked(self, name: str, locked: bool) -> None:
        layer = self.ensure(name)
        layer.locked = locked

    def solo(self, name: str) -> None:
        for layer in self.layers:
            layer.visible = layer.name == name
        self.active_layer = name

    def show_all(self) -> None:
        for layer in self.layers:
            layer.visible = True

    def is_visible(self, layer_name: str) -> bool:
        layer = self.get(layer_name)
        return True if layer is None else layer.visible

    def is_locked(self, layer_name: str) -> bool:
        layer = self.get(layer_name)
        return False if layer is None else layer.locked

    def is_selectable(
        self,
        layer_name: str,
        exclude_hidden: bool = True,
        exclude_locked: bool = True,
    ) -> bool:
        layer = self.get(layer_name)
        if layer is None:
            return True
        if exclude_hidden and not layer.visible:
            return False
        if exclude_locked and layer.locked:
            return False
        return True

    def visible_names(self) -> list[str]:
        return [layer.name for layer in self.layers if layer.visible]
