from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pdf_annotation_reader.annotation_service import AnnotationService
from pdf_annotation_reader.config import Config
from pdf_annotation_reader.geometry import (
    mirror_annotations_across_line,
    point_symmetry_annotations,
    select_by_rectangle,
    set_annotation_angle_about_center,
)
from pdf_annotation_reader.models import Rect
from pdf_annotation_reader.pdf_core import PdfDocument, pdf_number_text


class CoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.config = Config.load(ROOT / "config/defaults.toml", ROOT / "config/user.toml")

    def test_config_defaults(self) -> None:
        self.assertEqual(self.config.get("annotation.font_family"), "MS Pゴシック")
        self.assertEqual(self.config.get("rotation.shift_snap_degrees"), 15.0)
        self.assertTrue(self.config.get("files.backup_on_open"))

    def test_pdf_number_text_preserves_hex_string(self) -> None:
        self.assertEqual(
            pdf_number_text("1e-05 0 <511693E40637> Tj"),
            "0.00001 0 <511693E40637> Tj",
        )

    def test_rectangle_selection_direction(self) -> None:
        service = AnnotationService(self.config)
        inside = service.create(0, "textbox", Rect(10, 10, 20, 20), "inside")
        crossing = service.create(0, "textbox", Rect(90, 10, 30, 20), "crossing")
        selection = Rect(0, 0, 100, 100)
        self.assertEqual(
            [a.text for a in select_by_rectangle([inside, crossing], selection, False)],
            ["inside"],
        )
        self.assertEqual(
            [a.text for a in select_by_rectangle([inside, crossing], selection, True)],
            ["inside", "crossing"],
        )

    def test_rotation_keeps_annotation_center(self) -> None:
        service = AnnotationService(self.config)
        annotation = service.create(0, "textbox", Rect(100, 80, 60, 30), "rotate")
        center = annotation.rect.center
        set_annotation_angle_about_center(annotation, 45)
        self.assertEqual(annotation.rect.center, center)
        self.assertEqual(annotation.angle_degrees, 45)

    def test_mirror_line_and_point_symmetry(self) -> None:
        service = AnnotationService(self.config)
        first = service.create(0, "rectangle", Rect(10, 10, 20, 10), "")
        second = service.create(0, "rectangle", Rect(10, 40, 20, 10), "")
        mirror_annotations_across_line([first, second], (100, 0), (100, 100), True)
        self.assertEqual(first.rect.center, (180, 15))
        self.assertEqual(second.rect.center, (180, 45))

        point_symmetry_annotations([first], (100, 100), False)
        self.assertEqual(first.rect.center, (20, 185))
        self.assertEqual(first.angle_degrees, 0)

    def test_mirror_shape_choice(self) -> None:
        service = AnnotationService(self.config)
        annotation = service.create(0, "rectangle", Rect(10, 10, 20, 10), "")
        annotation.angle_degrees = 30
        mirror_annotations_across_line([annotation], (100, 0), (100, 100), False)
        self.assertEqual(annotation.angle_degrees, 30)
        mirror_annotations_across_line([annotation], (100, 0), (100, 100), True)
        self.assertEqual(annotation.angle_degrees, 150)

    def test_backup_and_annotation_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.pdf"
            doc = fitz.open()
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 72), "Sample drawing")
            page.draw_rect(fitz.Rect(100, 150, 220, 260))
            doc.save(path)
            doc.close()

            document = PdfDocument(path, self.config)
            self.assertTrue(Path(str(path) + ".bak").exists())
            service = AnnotationService(self.config)
            annotation = service.create(
                0, "textbox", Rect(100, 100, 180, 48), "日本語テスト ABC"
            )
            annotation.angle_degrees = 15
            document.annotations.append(annotation)
            document.save()
            document.close()

            reopened = PdfDocument(path, self.config)
            self.assertEqual(len(reopened.annotations), 1)
            loaded = reopened.annotations[0]
            self.assertEqual(loaded.text, "日本語テスト ABC")
            self.assertEqual(loaded.angle_degrees, 15)
            self.assertAlmostEqual(loaded.rect.x, 100)
            self.assertAlmostEqual(loaded.rect.y, 100)
            reopened.close()
            self.assertLess(path.stat().st_size, 1_000_000)

    def test_layers_ocg_and_fixed_export(self) -> None:
        import pikepdf

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "layers.pdf"
            doc = fitz.open()
            doc.new_page(width=595, height=842)
            doc.save(path)
            doc.close()

            document = PdfDocument(path, self.config)
            service = AnnotationService(self.config)
            visible = service.create(0, "rectangle", Rect(50, 50, 80, 40), "")
            visible.layer = "注釈"
            hidden = service.create(0, "rectangle", Rect(50, 150, 80, 40), "")
            hidden.layer = "作業用"
            document.annotations.extend([visible, hidden])
            document.layers.set_visible("作業用", False)
            document.save()
            document.close()

            with pikepdf.open(path) as pdf:
                ocgs = pdf.Root.OCProperties.OCGs
                names = [str(ocg.Name) for ocg in ocgs]
                self.assertIn("注釈", names)
                self.assertIn("作業用", names)
                annots = list(pdf.pages[0].Annots)
                self.assertEqual(len(annots), 2)
                self.assertTrue(all("/OC" in annot for annot in annots))

            reopened = PdfDocument(path, self.config)
            self.assertFalse(reopened.layers.is_visible("作業用"))
            fixed = Path(tmp) / "fixed.pdf"
            reopened.export_fixed(fixed)
            reopened.close()
            with pikepdf.open(fixed) as pdf:
                self.assertNotIn("/Annots", pdf.pages[0])
                contents = pdf.pages[0].Contents.read_bytes()
                self.assertIn(b"PARFlat", contents)
    def test_extract_text_and_text_layer_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "text.pdf"
            doc = fitz.open()
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 72), "Hello annotation")
            doc.save(path)
            doc.close()
            document = PdfDocument(path, self.config)
            results = document.extract_text(0)
            self.assertTrue(any("Hello" in item.text for item in results))
            exported = Path(tmp) / "ocr.pdf"
            document.export_with_text_layer(exported, 0, results)
            document.close()
            self.assertTrue(exported.exists() and exported.stat().st_size > 0)

if __name__ == "__main__":
    unittest.main()
