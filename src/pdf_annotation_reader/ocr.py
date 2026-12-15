from __future__ import annotations

import csv
import io
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .models import Rect


@dataclass
class OcrText:
    text: str
    rect: Rect
    confidence: float = 100.0
    source: str = "ocr"  # ocr / text_layer


class OcrService:
    """OCR・文字抽出モジュール。結果データだけを返す。"""

    def __init__(self, config: Config):
        self.config = config

    @staticmethod
    def tesseract_path() -> str | None:
        found = shutil.which("tesseract")
        if found:
            return found
        for candidate in [
            Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
            Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
            Path("/opt/homebrew/bin/tesseract"),
            Path("/usr/local/bin/tesseract"),
        ]:
            if candidate.exists():
                return str(candidate)
        return None

    def recognize_image(
        self, image_png: bytes, page_width_pt: float, page_height_pt: float
    ) -> list[OcrText]:
        executable = self.tesseract_path()
        if not executable:
            raise RuntimeError(
                "Tesseract OCRが見つかりません。Tesseractをインストールし、"
                "日本語データ（jpn）を入れてください。"
            )
        languages = "+".join(self.config.get("ocr.languages", ["jpn", "eng"]))
        dpi = float(self.config.get("ocr.render_dpi", 300))
        min_confidence = float(self.config.get("ocr.min_confidence", 40))
        with tempfile.TemporaryDirectory() as tmp:
            image_path = Path(tmp) / "page.png"
            image_path.write_bytes(image_png)
            result = subprocess.run(
                [executable, str(image_path), "stdout", "-l", languages, "--psm", "6", "tsv"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
            )
        if result.returncode != 0:
            raise RuntimeError(f"OCRに失敗しました: {result.stderr.strip()[:500]}")
        scale = 72.0 / dpi
        lines: dict[tuple[str, str, str, str], list[dict]] = {}
        reader = csv.DictReader(io.StringIO(result.stdout), delimiter="\t")
        for row in reader:
            text = (row.get("text") or "").strip()
            if not text:
                continue
            try:
                confidence = float(row.get("conf") or -1)
                left, top = float(row["left"]), float(row["top"])
                width, height = float(row["width"]), float(row["height"])
            except (TypeError, ValueError, KeyError):
                continue
            if confidence < min_confidence:
                continue
            key = (
                row.get("block_num", ""),
                row.get("par_num", ""),
                row.get("line_num", ""),
                row.get("page_num", ""),
            )
            lines.setdefault(key, []).append(
                {
                    "text": text,
                    "left": left,
                    "top": top,
                    "right": left + width,
                    "bottom": top + height,
                    "confidence": confidence,
                }
            )
        results: list[OcrText] = []
        split_gap_px = float(self.config.get("ocr.split_gap_pt", 24.0)) / scale
        split_lines: list[list[dict]] = []
        for words in lines.values():
            ordered = sorted(words, key=lambda word: word["left"])
            group: list[dict] = []
            for word in ordered:
                if group:
                    previous = group[-1]
                    gap = word["left"] - previous["right"]
                    height = max(1.0, previous["bottom"] - previous["top"])
                    if gap > max(split_gap_px, height * 1.5):
                        split_lines.append(group)
                        group = []
                group.append(word)
            if group:
                split_lines.append(group)
        for words in split_lines:
            if all(word["text"].isascii() for word in words):
                text = " ".join(word["text"] for word in words)
            else:
                text = "".join(word["text"] for word in words)
            left = min(word["left"] for word in words) * scale
            top = min(word["top"] for word in words) * scale
            right = max(word["right"] for word in words) * scale
            bottom = max(word["bottom"] for word in words) * scale
            results.append(
                OcrText(
                    text=text,
                    rect=Rect(
                        max(0.0, min(left, page_width_pt)),
                        max(0.0, min(top, page_height_pt)),
                        max(1.0, right - left),
                        max(1.0, bottom - top),
                    ),
                    confidence=sum(word["confidence"] for word in words) / len(words),
                    source="ocr",
                )
            )
        results.sort(key=lambda item: (item.rect.y, item.rect.x))
        return results
