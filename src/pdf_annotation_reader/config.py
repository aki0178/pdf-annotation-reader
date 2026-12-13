from __future__ import annotations

import copy
import tomllib
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    pass


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class Config:
    """設定ファイルの読み取りを集約するサービス。

    各モジュールは設定ファイルを直接読まず、検証済みの値だけを受け取る。
    """

    def __init__(self, data: dict[str, Any], warnings: list[str] | None = None):
        self._data = data
        self.warnings = warnings or []

    @classmethod
    def load(cls, defaults_path: Path, user_path: Path | None = None) -> "Config":
        with defaults_path.open("rb") as f:
            data = tomllib.load(f)
        warnings: list[str] = []
        if user_path and user_path.exists():
            with user_path.open("rb") as f:
                user_data = tomllib.load(f)
            unknown = cls._unknown_keys(data, user_data)
            warnings.extend(f"未知の設定項目: {key}" for key in unknown)
            data = _deep_merge(data, user_data)
        config = cls(data, warnings)
        config.validate()
        return config

    @staticmethod
    def _unknown_keys(base: dict[str, Any], override: dict[str, Any], prefix: str = "") -> list[str]:
        unknown: list[str] = []
        for key, value in override.items():
            path = f"{prefix}.{key}" if prefix else key
            if key not in base:
                unknown.append(path)
            elif isinstance(value, dict) and isinstance(base.get(key), dict):
                unknown.extend(Config._unknown_keys(base[key], value, path))
        return unknown

    def get(self, dotted_key: str, default: Any = None) -> Any:
        current: Any = self._data
        for part in dotted_key.split("."):
            if not isinstance(current, dict) or part not in current:
                return default
            current = current[part]
        return current

    def section(self, name: str) -> dict[str, Any]:
        value = self._data.get(name, {})
        return copy.deepcopy(value) if isinstance(value, dict) else {}

    def validate(self) -> None:
        checks = [
            ("meta.schema_version", int, 1, None),
            ("viewer.initial_zoom", (int, float), 0.01, 100),
            ("viewer.min_zoom", (int, float), 0.01, 100),
            ("viewer.max_zoom", (int, float), 0.01, 100),
            ("annotation.font_size_pt", (int, float), 1, 500),
            ("annotation.border_width_pt", (int, float), 0, 100),
            ("rotation.snap_degrees", (int, float), 0, 180),
            ("rotation.shift_snap_degrees", (int, float), 0, 180),
            ("ocr.min_confidence", (int, float), 0, 100),
            ("shape_detection.threshold", (int, float), 0, 255),
            ("shape_detection.min_area_pt2", (int, float), 0, None),
            ("shape_detection.max_area_pt2", (int, float), 0, None),
            ("shape_detection.merge_distance_pt", (int, float), 0, None),
            ("shape_detection.margin_pt", (int, float), 0, None),
        ]
        for key, types, minimum, maximum in checks:
            value = self.get(key)
            if not isinstance(value, types) or isinstance(value, bool):
                raise ConfigError(f"{key} の型が不正です: {value!r}")
            if minimum is not None and value < minimum:
                raise ConfigError(f"{key} が下限未満です: {value}")
            if maximum is not None and value > maximum:
                raise ConfigError(f"{key} が上限超過です: {value}")
        if self.get("rotation.pivot") not in {
            "center",
            "top_left",
            "top_right",
            "bottom_left",
            "bottom_right",
        }:
            raise ConfigError("rotation.pivot が不正です")
        if self.get("annotation.border_style") not in {"none", "solid", "dashed", "dotted"}:
            raise ConfigError("annotation.border_style が不正です")
