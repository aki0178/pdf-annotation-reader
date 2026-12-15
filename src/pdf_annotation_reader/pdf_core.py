from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import fitz
import pikepdf
from fontTools import subset
from fontTools.ttLib import TTFont

from .config import Config
from .geometry import annotation_bounds
from .layers import LayerService
from .ocr import OcrService, OcrText
from .models import Annotation, Rect


def pdf_number_text(text: str) -> str:
    """PDFの数値表記では指数表記を使えないため、通常の小数へ直す。"""

    def replace(match: re.Match[str]) -> str:
        value = float(match.group(0))
        return f"{value:.8f}".rstrip("0").rstrip(".") or "0"

    # <...> 内は文字列データなので、指数表記に見えても変換しない。
    parts = re.split(r"(<[^>]*>)", text)
    return "".join(
        part
        if part.startswith("<")
        else re.sub(r"-?\d+(?:\.\d+)?[eE][+-]?\d+", replace, part)
        for part in parts
    )


def hex_to_rgb(value: str) -> tuple[float, float, float]:
    value = value.lstrip("#")
    if len(value) != 6:
        return (0.0, 0.0, 0.0)
    return tuple(int(value[i : i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def rgb_to_hex(rgb: Iterable[float]) -> str:
    values = [max(0, min(255, round(float(v) * 255))) for v in rgb]
    while len(values) < 3:
        values.append(0)
    return "#{:02X}{:02X}{:02X}".format(*values[:3])


def create_backup(path: Path, config: Config) -> Path | None:
    if not config.get("files.backup_on_open", True):
        return None
    suffix = str(config.get("files.backup_suffix", ".bak"))
    backup = path.with_name(path.name + suffix)
    if backup.exists() and not config.get("files.backup_overwrite_existing", True):
        return backup
    shutil.copy2(path, backup)
    return backup


@dataclass
class PageInfo:
    index: int
    width_pt: float
    height_pt: float
    rotation: int


class FontResolver:
    KNOWN_FILES = {
        "MS Pゴシック": ["msgothic.ttc", "MS-PGothic.ttf"],
        "MS PGothic": ["msgothic.ttc"],
        "Yu Gothic": ["YuGothR.ttc", "YuGothic.ttf", "yugothic.ttf"],
        "Hiragino Sans": ["Hiragino Sans GB.ttc", "ヒラギノ角ゴシック W3.ttc"],
        "Noto Sans CJK JP": ["NotoSansCJK-Regular.ttc", "NotoSansJP-Regular.otf"],
        "Noto Sans JP": ["NotoSansJP-Regular.otf", "NotoSansCJK-Regular.ttc"],
    }
    SEARCH_DIRS = [
        Path("C:/Windows/Fonts"),
        Path("/System/Library/Fonts"),
        Path("/Library/Fonts"),
        Path.home() / "Library/Fonts",
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
    ]

    def resolve(self, family: str, fallbacks: list[str]) -> tuple[Path | None, str | None]:
        for candidate_family in [family, *fallbacks]:
            path = self._find(candidate_family)
            if path:
                return path, candidate_family
        return None, None

    def _find(self, family: str) -> Path | None:
        filenames = self.KNOWN_FILES.get(family, [])
        for directory in self.SEARCH_DIRS:
            if not directory.exists():
                continue
            for filename in filenames:
                direct = directory / filename
                if direct.exists():
                    return direct
                matches = list(directory.rglob(filename))
                if matches:
                    return matches[0]
        # Linuxではfontconfigへ問い合わせる。代替フォントを誤認しないよう、
        # 返ってきたファミリー名が一致した場合だけ採用する。
        try:
            result = subprocess.run(
                ["fc-match", "-f", "%{family}\n%{file}", family],
                check=False,
                capture_output=True,
                text=True,
                timeout=3,
            )
            lines = result.stdout.strip().splitlines()
            if result.returncode == 0 and len(lines) >= 2:
                families = [name.strip() for name in lines[0].split(",")]
                path = Path(lines[1].strip())
                if family in families and path.exists():
                    return path
        except Exception:
            pass
        return None


class EmbeddedFont:
    def __init__(self, font_path: Path, family: str, characters: set[str]):
        self.font_path = font_path
        self.family = family
        self.characters = characters
        self._tmpdir = tempfile.TemporaryDirectory()
        self.subset_path = Path(self._tmpdir.name) / "subset.ttf"
        self._build_subset()
        self.font = TTFont(self.subset_path)
        self.cmap = self.font.getBestCmap() or {}
        self.glyph_order = self.font.getGlyphOrder()
        self.units_per_em = self.font["head"].unitsPerEm
        self.ascent = self.font["hhea"].ascent
        self.descent = self.font["hhea"].descent
        self.bbox = (
            self.font["head"].xMin,
            self.font["head"].yMin,
            self.font["head"].xMax,
            self.font["head"].yMax,
        )

    def _font_number(self) -> int:
        if self.font_path.suffix.lower() != ".ttc":
            return 0
        from fontTools.ttLib import TTCollection

        collection = TTCollection(str(self.font_path))
        wanted = self.family.replace(" ", "").lower()
        for index, font in enumerate(collection.fonts):
            names = []
            for record in font["name"].names:
                try:
                    names.append(record.toUnicode())
                except Exception:
                    pass
            normalized = [name.replace(" ", "").lower() for name in names]
            if wanted in normalized:
                return index
        # MS Gothic系TTCでは、見つからなければ先頭を使う。
        return 0

    def _build_subset(self) -> None:
        font = TTFont(str(self.font_path), fontNumber=self._font_number())
        options = subset.Options(
            retain_gids=False,
            notdef_outline=True,
            recommended_glyphs=True,
            layout_features="*",
            name_IDs="*",
            legacy_kern=True,
        )
        subsetter = subset.Subsetter(options=options)
        subsetter.populate(text="".join(sorted(self.characters)))
        subsetter.subset(font)
        font.save(self.subset_path)

    def glyph_id(self, char: str) -> int:
        glyph_name = self.cmap.get(ord(char), ".notdef")
        # CID-keyed CFFでは、PDFのコードはグリフ順序ではなくCIDそのもの。
        if ("CFF " in self.font or "CFF2" in self.font) and glyph_name.startswith("cid"):
            try:
                return int(glyph_name[3:])
            except ValueError:
                pass
        try:
            return self.glyph_order.index(glyph_name)
        except ValueError:
            return 0

    def encode(self, text: str) -> str:
        return "".join(f"{self.glyph_id(char):04X}" for char in text)

    def width_1000(self, glyph_id: int, char: str | None = None) -> float:
        if char is not None:
            glyph_name = self.cmap.get(ord(char), ".notdef")
        elif glyph_id < len(self.glyph_order):
            glyph_name = self.glyph_order[glyph_id]
        else:
            return 1000.0
        advance = self.font["hmtx"][glyph_name][0]
        return advance * 1000 / self.units_per_em

    def to_unicode_cmap(self) -> bytes:
        entries = []
        for char in sorted(self.characters):
            entries.append(f"<{self.glyph_id(char):04X}> <{ord(char):04X}>")
        body = "\n".join(entries)
        return f"""/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Adobe-Identity-UCS def
/CMapType 2 def
1 begincodespacerange
<0000> <FFFF>
endcodespacerange
{len(entries)} beginbfchar
{body}
endbfchar
endcmap
CMapName currentdict /CMap defineresource pop
end
end
""".encode("ascii")

    def pdf_font_object(self, pdf: pikepdf.Pdf) -> pikepdf.Object:
        is_cff = "CFF " in self.font or "CFF2" in self.font
        if is_cff:
            # FontFile3 / CIDFontType0C にはOpenType全体ではなくCFF表そのものを入れる。
            table = "CFF " if "CFF " in self.font else "CFF2"
            font_bytes = self.font.getTableData(table)
        else:
            font_bytes = self.subset_path.read_bytes()
        font_file = pdf.make_stream(font_bytes)
        if is_cff:
            font_file.Subtype = pikepdf.Name("/CIDFontType0C")
        else:
            font_file.Length1 = len(font_bytes)
        scale = 1000 / self.units_per_em
        descriptor = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/FontDescriptor"),
                FontName=pikepdf.Name("/PARSubsetFont"),
                Flags=4,
                FontBBox=pikepdf.Array([value * scale for value in self.bbox]),
                ItalicAngle=0,
                Ascent=self.ascent * scale,
                Descent=self.descent * scale,
                CapHeight=self.ascent * scale,
                StemV=80,
            )
        )
        if is_cff:
            descriptor.FontFile3 = font_file
        else:
            descriptor.FontFile2 = font_file
        widths: list[object] = []
        for char in sorted(self.characters):
            gid = self.glyph_id(char)
            widths.extend([gid, pikepdf.Array([self.width_1000(gid, char)])])
        cid_font = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/CIDFontType0" if is_cff else "/CIDFontType2"),
                BaseFont=pikepdf.Name("/PARSubsetFont"),
                CIDSystemInfo=pikepdf.Dictionary(
                    Registry=pikepdf.String("Adobe"),
                    Ordering=pikepdf.String("Identity"),
                    Supplement=0,
                ),
                FontDescriptor=descriptor,
                DW=1000,
                W=pikepdf.Array(widths),
            )
        )
        to_unicode = pdf.make_stream(self.to_unicode_cmap())
        return pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type0"),
                BaseFont=pikepdf.Name("/PARSubsetFont"),
                Encoding=pikepdf.Name("/Identity-H"),
                DescendantFonts=pikepdf.Array([cid_font]),
                ToUnicode=to_unicode,
            )
        )


class PdfDocument:
    """PDF表示・注釈読み書きを担当するPDFコア。UI状態は持たない。"""

    def __init__(self, path: Path, config: Config):
        self.path = path
        self.config = config
        self.backup_path = create_backup(path, config)
        self.doc = fitz.open(path)
        if self.doc.needs_pass:
            raise ValueError("パスワード保護PDFは初期版の対象外です")
        self.annotations: list[Annotation] = self._load_annotations()
        self.layers = self._load_layers()
        self.font_resolver = FontResolver()
        self.font_warning: str | None = None

    def close(self) -> None:
        self.doc.close()

    @property
    def page_count(self) -> int:
        return self.doc.page_count

    def page_info(self, index: int) -> PageInfo:
        page = self.doc[index]
        rect = page.rect
        return PageInfo(index=index, width_pt=rect.width, height_pt=rect.height, rotation=page.rotation)

    def render_page_png(self, index: int, zoom: float) -> bytes:
        page = self.doc[index]
        dpi = float(self.config.get("viewer.render_dpi", 144))
        matrix = fitz.Matrix(dpi / 72 * zoom, dpi / 72 * zoom)
        pixmap = page.get_pixmap(matrix=matrix, alpha=False)
        return pixmap.tobytes("png")

    def extract_text(self, page_index: int) -> list[OcrText]:
        page = self.doc[page_index]
        results: list[OcrText] = []
        data = page.get_text("dict")
        for block in data.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                # 同じ行でも離れた場所にある文字は別テキストに分ける。
                split_gap = float(self.config.get("ocr.split_gap_pt", 24.0))
                groups: list[list[dict]] = []
                for span in line.get("spans", []):
                    if not span.get("text", "").strip():
                        continue
                    if groups:
                        previous = groups[-1][-1]
                        gap = span["bbox"][0] - previous["bbox"][2]
                        height = max(
                            1.0, previous["bbox"][3] - previous["bbox"][1]
                        )
                        if gap <= max(split_gap, height * 1.5):
                            groups[-1].append(span)
                            continue
                    groups.append([span])
                for group in groups:
                    text = "".join(span.get("text", "") for span in group).strip()
                    if not text:
                        continue
                    x0 = min(span["bbox"][0] for span in group)
                    y0 = min(span["bbox"][1] for span in group)
                    x1 = max(span["bbox"][2] for span in group)
                    y1 = max(span["bbox"][3] for span in group)
                    results.append(
                        OcrText(
                            text=text,
                            rect=Rect(x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0)),
                            confidence=100.0,
                            source="text_layer",
                        )
                    )
        return results

    def ocr_page(self, page_index: int) -> list[OcrText]:
        page = self.doc[page_index]
        dpi = float(self.config.get("ocr.render_dpi", 300))
        pixmap = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), alpha=False)
        service = OcrService(self.config)
        return service.recognize_image(
            pixmap.tobytes("png"), page.rect.width, page.rect.height
        )

    def export_with_text_layer(
        self, destination: Path, page_index: int, results: list[OcrText]
    ) -> Path:
        """OCR結果を透明テキスト層として付けたPDFを書き出す。"""
        destination.parent.mkdir(parents=True, exist_ok=True)
        with fitz.open(self.path) as doc:
            page = doc[page_index]
            for item in results:
                fontsize = max(4.0, item.rect.height * 0.9)
                page.insert_text(
                    (item.rect.x, item.rect.y + item.rect.height * 0.85),
                    item.text,
                    fontsize=fontsize,
                    render_mode=3,
                )
            doc.save(destination)
        return destination

    def _custom_metadata(self) -> dict[int, dict]:
        metadata: dict[int, dict] = {}
        try:
            with pikepdf.open(self.path) as pdf:
                for page in pdf.pages:
                    annots = page.get("/Annots", [])
                    for annot in annots:
                        raw = annot.get("/PARData")
                        if raw is not None:
                            try:
                                metadata[annot.objgen[0]] = json.loads(str(raw))
                            except Exception:
                                pass
        except Exception:
            pass
        return metadata

    def _load_annotations(self) -> list[Annotation]:
        metadata = self._custom_metadata()
        result: list[Annotation] = []
        type_map = {
            "FreeText": "textbox",
            "Square": "rectangle",
            "Circle": "ellipse",
            "Line": "line",
            "Polygon": "polygon",
            "PolyLine": "polygon",
        }
        for page_index, page in enumerate(self.doc):
            for annot in page.annots() or []:
                xref = annot.xref
                if xref in metadata:
                    data = metadata[xref]
                    annotation = Annotation.from_dict(data)
                    annotation.source_xref = xref
                    annotation.dirty = False
                    result.append(annotation)
                    continue
                subtype = annot.type[1]
                if subtype not in type_map:
                    continue
                rect = annot.rect
                colors = annot.colors or {}
                stroke = colors.get("stroke") or [0, 0, 1]
                fill = colors.get("fill") or []
                border = annot.border or {}
                dashes = border.get("dashes")
                annotation = Annotation(
                    page_index=page_index,
                    rect=Rect(rect.x0, rect.y0, rect.width, rect.height),
                    kind=type_map[subtype],
                    text=(annot.info or {}).get("content", ""),
                    font_family=str(self.config.get("annotation.font_family")),
                    font_size_pt=float(self.config.get("annotation.font_size_pt")),
                    background_color=rgb_to_hex(fill) if fill else "#FFFFFF",
                    background_transparent=not bool(fill),
                    border_color=rgb_to_hex(stroke),
                    border_width_pt=float(border.get("width") or 1),
                    border_style="dashed" if dashes else "solid",
                    source_xref=xref,
                    dirty=False,
                )
                if subtype == "FreeText" and not fill:
                    annotation.kind = "text"
                    annotation.background_transparent = True
                result.append(annotation)
        return result

    def _load_layers(self) -> LayerService:
        names = list(self.config.get("layers.initial_layers", ["注釈"]))
        default = str(self.config.get("layers.default_layer", "注釈"))
        service = LayerService(names, default)
        # 既存PDFのOCG（レイヤー）と表示状態を取り込む。
        try:
            with pikepdf.open(self.path) as pdf:
                root = pdf.Root
                properties = root.get("/OCProperties")
                if properties is not None:
                    off = set()
                    config_dict = properties.get("/D")
                    if config_dict is not None:
                        for item in config_dict.get("/OFF", []):
                            off.add(item.objgen)
                    for ocg in properties.get("/OCGs", []):
                        name = str(ocg.get("/Name", ""))
                        if name:
                            service.set_visible(name, ocg.objgen not in off)
        except Exception:
            pass
        for annotation in self.annotations:
            service.ensure(annotation.layer)
        return service

    def export_fixed(self, destination: Path) -> Path:
        """表示中レイヤーの注釈を本文へ平坦化した固定版を書き出す。"""
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            suffix=".pdf", dir=destination.parent, delete=False
        ) as tmp:
            editable_path = Path(tmp.name)
        try:
            self._write_pdf(editable_path)
            visible = set(self.layers.visible_names())
            include = list(self.config.get("export.include_layers", []))
            if include:
                visible = set(include)
            with pikepdf.open(editable_path) as pdf:
                for page in pdf.pages:
                    annots = list(page.get("/Annots", []))
                    if not annots:
                        continue
                    resources = page.get("/Resources")
                    if resources is None:
                        resources = pikepdf.Dictionary()
                        page.Resources = resources
                    xobjects = resources.get("/XObject")
                    if xobjects is None:
                        xobjects = pikepdf.Dictionary()
                        resources.XObject = xobjects
                    commands: list[str] = []
                    for index, annot in enumerate(annots):
                        layer_name = None
                        raw = annot.get("/PARData")
                        if raw is not None:
                            try:
                                layer_name = json.loads(str(raw)).get("layer")
                            except Exception:
                                layer_name = None
                        if layer_name is not None and layer_name not in visible:
                            continue
                        appearance = annot.get("/AP")
                        if appearance is None:
                            continue
                        normal = appearance.get("/N")
                        if normal is None:
                            continue
                        rect = [float(value) for value in annot.Rect]
                        name = f"/PARFlat{index}"
                        xobjects[name] = normal
                        commands.append(
                            f"q 1 0 0 1 {rect[0]:g} {rect[1]:g} cm {name} Do Q"
                        )
                    if commands:
                        stream = pdf.make_stream(
                            ("\n".join(commands) + "\n").encode("ascii")
                        )
                        contents = page.get("/Contents")
                        if contents is None:
                            page.Contents = stream
                        elif isinstance(contents, pikepdf.Array):
                            contents.append(stream)
                        else:
                            page.Contents = pikepdf.Array([contents, stream])
                    if "/Annots" in page:
                        del page.Annots
                pdf.save(destination)
        finally:
            if editable_path.exists():
                editable_path.unlink()
        return destination

    def save(self, destination: Path | None = None) -> Path:
        destination = destination or self.path
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            suffix=".pdf", dir=destination.parent, delete=False
        ) as tmp:
            tmp_path = Path(tmp.name)
        try:
            self._write_pdf(tmp_path)
            os.replace(tmp_path, destination)
        finally:
            if tmp_path.exists():
                tmp_path.unlink()
        if destination == self.path:
            # 保存後の状態を読み直し、source_xrefを更新する。
            self.doc.close()
            self.doc = fitz.open(self.path)
            self.annotations = self._load_annotations()
            self.layers = self._load_layers()
        else:
            for annotation in self.annotations:
                annotation.dirty = False
        return destination

    def _write_pdf(self, output_path: Path) -> None:
        dirty = [a for a in self.annotations if a.dirty and not a.deleted]
        removed_xrefs = {
            a.source_xref
            for a in self.annotations
            if a.source_xref and (a.deleted or a.dirty)
        }
        characters: set[str] = set()
        for annotation in dirty:
            if annotation.kind in {"text", "textbox"}:
                characters.update(annotation.text)
                characters.update("\n ")
        embedded_font: EmbeddedFont | None = None
        font_object: pikepdf.Object | None = None
        self.font_warning = None
        with pikepdf.open(self.path) as pdf:
            if characters:
                family = str(self.config.get("annotation.font_family", "MS Pゴシック"))
                fallbacks = list(self.config.get("annotation.fallback_font_families", []))
                font_path, resolved_family = self.font_resolver.resolve(family, fallbacks)
                if font_path and resolved_family:
                    if resolved_family != family:
                        self.font_warning = (
                            f"既定フォント「{family}」が見つからないため、"
                            f"「{resolved_family}」で保存しました"
                        )
                    embedded_font = EmbeddedFont(font_path, resolved_family, characters)
                    font_object = embedded_font.pdf_font_object(pdf)
                else:
                    self.font_warning = "日本語フォントが見つからないため、非埋め込みフォントで保存しました"
                    font_object = pdf.make_indirect(
                        pikepdf.Dictionary(
                            Type=pikepdf.Name("/Font"),
                            Subtype=pikepdf.Name("/Type0"),
                            BaseFont=pikepdf.Name("/HeiseiKakuGo-W5"),
                            Encoding=pikepdf.Name("/UniJIS-UCS2-H"),
                            DescendantFonts=pikepdf.Array(
                                [
                                    pikepdf.Dictionary(
                                        Type=pikepdf.Name("/Font"),
                                        Subtype=pikepdf.Name("/CIDFontType0"),
                                        BaseFont=pikepdf.Name("/HeiseiKakuGo-W5"),
                                        CIDSystemInfo=pikepdf.Dictionary(
                                            Registry=pikepdf.String("Adobe"),
                                            Ordering=pikepdf.String("Japan1"),
                                            Supplement=5,
                                        ),
                                    )
                                ]
                            ),
                        )
                    )
            ocgs = self._ensure_ocgs(pdf)
            for page_index, page in enumerate(pdf.pages):
                existing = list(page.get("/Annots", []))
                kept = [annot for annot in existing if annot.objgen[0] not in removed_xrefs]
                for annot in kept:
                    raw = annot.get("/PARData")
                    if raw is not None:
                        try:
                            layer_name = json.loads(str(raw)).get("layer")
                        except Exception:
                            layer_name = None
                        if layer_name in ocgs:
                            annot.OC = ocgs[layer_name]
                for annotation in dirty:
                    if annotation.page_index != page_index:
                        continue
                    obj = self._annotation_object(
                        pdf, page, annotation, embedded_font, font_object
                    )
                    if annotation.layer in ocgs:
                        obj.OC = ocgs[annotation.layer]
                    kept.append(obj)
                if kept:
                    page.Annots = pdf.make_indirect(pikepdf.Array(kept))
                elif "/Annots" in page:
                    del page.Annots
            pdf.save(output_path)

    def _ensure_ocgs(self, pdf: pikepdf.Pdf) -> dict[str, pikepdf.Object]:
        root = pdf.Root
        properties = root.get("/OCProperties")
        existing: dict[str, pikepdf.Object] = {}
        other_ocgs: list[pikepdf.Object] = []
        if properties is not None:
            for ocg in properties.get("/OCGs", []):
                name = str(ocg.get("/Name", ""))
                if name and self.layers.get(name) is not None:
                    existing[name] = ocg
                else:
                    other_ocgs.append(ocg)
        result: dict[str, pikepdf.Object] = {}
        for layer in self.layers.layers:
            ocg = existing.get(layer.name)
            if ocg is None:
                ocg = pdf.make_indirect(
                    pikepdf.Dictionary(
                        Type=pikepdf.Name("/OCG"),
                        Name=pikepdf.String(layer.name),
                    )
                )
            state = pikepdf.Name("/ON" if layer.visible else "/OFF")
            ocg.Usage = pikepdf.Dictionary(
                View=pikepdf.Dictionary(ViewState=state),
                Print=pikepdf.Dictionary(PrintState=state),
            )
            result[layer.name] = ocg
        all_ocgs = other_ocgs + [result[layer.name] for layer in self.layers.layers]
        off = [result[layer.name] for layer in self.layers.layers if not layer.visible]
        root.OCProperties = pikepdf.Dictionary(
            OCGs=pikepdf.Array(all_ocgs),
            D=pikepdf.Dictionary(
                BaseState=pikepdf.Name("/ON"),
                ON=pikepdf.Array(
                    [result[layer.name] for layer in self.layers.layers if layer.visible]
                ),
                OFF=pikepdf.Array(off),
                Order=pikepdf.Array(
                    [pikepdf.String(layer.name) for layer in self.layers.layers]
                ),
            ),
        )
        return result

    def _pdf_rect(self, page: pikepdf.Page, bounds: Rect) -> pikepdf.Array:
        cropbox = [float(value) for value in page.CropBox] if "/CropBox" in page else [
            float(value) for value in page.MediaBox
        ]
        return pikepdf.Array(
            [
                cropbox[0] + bounds.x,
                cropbox[3] - bounds.y2,
                cropbox[0] + bounds.x2,
                cropbox[3] - bounds.y,
            ]
        )

    def _annotation_object(
        self,
        pdf: pikepdf.Pdf,
        page: pikepdf.Page,
        annotation: Annotation,
        embedded_font: EmbeddedFont | None,
        font_object: pikepdf.Object | None,
    ) -> pikepdf.Object:
        bounds = annotation_bounds(annotation)
        subtype = {
            "text": "/FreeText",
            "textbox": "/FreeText",
            "rectangle": "/Square",
            "ellipse": "/Circle",
            "line": "/Line",
            "polygon": "/Polygon",
        }.get(annotation.kind, "/FreeText")
        appearance = self._appearance_stream(
            pdf, annotation, bounds, embedded_font, font_object
        )
        text_rgb = hex_to_rgb(annotation.text_color)
        da = (
            f"/F0 {annotation.font_size_pt:g} Tf "
            f"{text_rgb[0]:g} {text_rgb[1]:g} {text_rgb[2]:g} rg"
        )
        border_style = annotation.border_style
        dash_array: list[float] = []
        if border_style == "dashed":
            dash_array = list(self.config.get("annotation.dash_pattern_pt", [4, 2]))
        elif border_style == "dotted":
            dash_array = list(self.config.get("annotation.dot_pattern_pt", [0.5, 2]))
        dictionary = pikepdf.Dictionary(
            Type=pikepdf.Name("/Annot"),
            Subtype=pikepdf.Name(subtype),
            Rect=self._pdf_rect(page, bounds),
            Contents=pikepdf.String(annotation.text),
            DA=pikepdf.String(pdf_number_text(da)),
            F=4,
            NM=pikepdf.String(annotation.id),
            AP=pikepdf.Dictionary(N=appearance),
            PARData=pikepdf.String(json.dumps(annotation.to_dict(), ensure_ascii=False)),
        )
        if border_style != "none" and annotation.border_width_pt > 0:
            dictionary.C = pikepdf.Array(hex_to_rgb(annotation.border_color))
            dictionary.BS = pikepdf.Dictionary(
                W=annotation.border_width_pt,
                S=pikepdf.Name("/D" if dash_array else "/S"),
                D=pikepdf.Array(dash_array),
            )
        if not annotation.background_transparent:
            dictionary.IC = pikepdf.Array(hex_to_rgb(annotation.background_color))
        if annotation.kind == "line" and len(annotation.points) >= 2:
            cropbox = [float(value) for value in page.CropBox] if "/CropBox" in page else [
                float(value) for value in page.MediaBox
            ]
            points = annotation.points[:2]
            dictionary.L = pikepdf.Array(
                [
                    cropbox[0] + points[0][0],
                    cropbox[3] - points[0][1],
                    cropbox[0] + points[1][0],
                    cropbox[3] - points[1][1],
                ]
            )
        if annotation.kind == "polygon" and annotation.points:
            cropbox = [float(value) for value in page.CropBox] if "/CropBox" in page else [
                float(value) for value in page.MediaBox
            ]
            vertices: list[float] = []
            for x, y in annotation.points:
                vertices.extend([cropbox[0] + x, cropbox[3] - y])
            dictionary.Vertices = pikepdf.Array(vertices)
        return pdf.make_indirect(dictionary)

    def _appearance_stream(
        self,
        pdf: pikepdf.Pdf,
        annotation: Annotation,
        bounds: Rect,
        embedded_font: EmbeddedFont | None,
        font_object: pikepdf.Object | None,
    ) -> pikepdf.Object:
        width, height = bounds.width, bounds.height
        rect = annotation.rect
        center_x, center_y = width / 2, height / 2
        angle = math.radians(-annotation.angle_degrees)
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        # 中心を原点へ移し、回転して、注釈矩形の左下を原点に戻す。
        e = center_x - (rect.width / 2 * cos_a - rect.height / 2 * sin_a)
        f = center_y - (rect.width / 2 * sin_a + rect.height / 2 * cos_a)
        commands: list[str] = ["q", f"{cos_a:g} {sin_a:g} {-sin_a:g} {cos_a:g} {e:g} {f:g} cm"]
        border_rgb = hex_to_rgb(annotation.border_color)
        background_rgb = hex_to_rgb(annotation.background_color)
        text_rgb = hex_to_rgb(annotation.text_color)
        dash = ""
        if annotation.border_style == "dashed":
            pattern = " ".join(str(v) for v in self.config.get("annotation.dash_pattern_pt", [4, 2]))
            dash = f"[{pattern}] 0 d"
        elif annotation.border_style == "dotted":
            pattern = " ".join(str(v) for v in self.config.get("annotation.dot_pattern_pt", [0.5, 2]))
            dash = f"[{pattern}] 0 d"
        if dash:
            commands.append(dash)
        commands.append(f"{annotation.border_width_pt:g} w")
        if annotation.kind in {"text", "textbox", "rectangle"}:
            path = f"0 0 {rect.width:g} {rect.height:g} re"
        elif annotation.kind == "ellipse":
            rx, ry = rect.width / 2, rect.height / 2
            kappa = 0.5522847498
            path = (
                f"{rx:g} 0 m "
                f"{rx + kappa * rx:g} 0 {2 * rx:g} {ry - kappa * ry:g} {2 * rx:g} {ry:g} c "
                f"{2 * rx:g} {ry + kappa * ry:g} {rx + kappa * rx:g} {2 * ry:g} {rx:g} {2 * ry:g} c "
                f"{rx - kappa * rx:g} {2 * ry:g} 0 {ry + kappa * ry:g} 0 {ry:g} c "
                f"0 {ry - kappa * ry:g} {rx - kappa * rx:g} 0 {rx:g} 0 c h"
            )
        elif annotation.kind in {"line", "polygon"} and annotation.points:
            local_points = [(x - rect.x, rect.y2 - y) for x, y in annotation.points]
            path = f"{local_points[0][0]:g} {local_points[0][1]:g} m " + " ".join(
                f"{x:g} {y:g} l" for x, y in local_points[1:]
            )
            if annotation.kind == "polygon":
                path += " h"
        else:
            path = f"0 0 {rect.width:g} {rect.height:g} re"

        paint = "S"
        if not annotation.background_transparent and annotation.kind != "line":
            commands.append(
                f"{background_rgb[0]:g} {background_rgb[1]:g} {background_rgb[2]:g} rg"
            )
            paint = "B" if annotation.border_style != "none" else "f"
        if annotation.border_style != "none":
            commands.append(f"{border_rgb[0]:g} {border_rgb[1]:g} {border_rgb[2]:g} RG")
        if annotation.kind != "text" or annotation.border_style != "none" or not annotation.background_transparent:
            commands.append(f"{path} {paint}")

        if annotation.kind in {"text", "textbox"} and annotation.text:
            padding = float(self.config.get("annotation.text_padding_pt", 4))
            line_height = annotation.font_size_pt * float(
                self.config.get("annotation.line_height_ratio", 1.25)
            )
            commands.append("BT")
            commands.append(f"/F0 {annotation.font_size_pt:g} Tf")
            commands.append(f"{text_rgb[0]:g} {text_rgb[1]:g} {text_rgb[2]:g} rg")
            lines = annotation.text.splitlines() or [""]
            for index, line in enumerate(lines):
                baseline = rect.height - padding - annotation.font_size_pt - index * line_height
                commands.append(f"1 0 0 1 {padding:g} {baseline:g} Tm")
                if embedded_font:
                    encoded = embedded_font.encode(line)
                else:
                    encoded = line.encode("utf-16-be").hex().upper()
                commands.append(f"<{encoded}> Tj")
            commands.append("ET")
        commands.append("Q")
        stream = pdf.make_stream(pdf_number_text("\n".join(commands)).encode("ascii"))
        stream.Type = pikepdf.Name("/XObject")
        stream.Subtype = pikepdf.Name("/Form")
        stream.BBox = pikepdf.Array([0, 0, width, height])
        stream.Matrix = pikepdf.Array([1, 0, 0, 1, 0, 0])
        if font_object is not None:
            stream.Resources = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(F0=font_object)
            )
        return stream
