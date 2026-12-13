from pathlib import Path

import fitz

root = Path(__file__).resolve().parents[1]
output = root / "samples/sample-drawing.pdf"
output.parent.mkdir(parents=True, exist_ok=True)
doc = fitz.open()
page = doc.new_page(width=595, height=842)
page.insert_text((72, 64), "Sample drawing / annotation test", fontsize=16)
page.draw_rect(fitz.Rect(100, 140, 240, 280), color=(0, 0, 0), width=2)
page.draw_circle(fitz.Point(380, 210), 70, color=(0, 0, 0), width=2)
page.draw_line(fitz.Point(100, 380), fitz.Point(495, 380), color=(0, 0, 0), width=1)
page.insert_text((100, 420), "Part A", fontsize=12)
page.insert_text((350, 420), "Part B", fontsize=12)
doc.save(output)
print(output)
