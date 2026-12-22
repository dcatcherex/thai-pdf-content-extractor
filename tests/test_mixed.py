"""
Tests for mixed mode: text-layer routing and repair, PDF-vs-vision comparison,
figure order, paid-answer reuse, and the export. No network, no real API calls.
"""
from __future__ import annotations
import base64, io, json, sys, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fitz  # PyMuPDF

import batch_extractor, check_import, common, mixed_extractor, providers
from page_compare import compare
from text_layer import Book, garble_reason, repair

LONG = "This page has plain words only, enough of them to be trusted as text."


def make_book(path: Path):
    """0: text, 1: two pictures stored bottom first, 2: table, 3: sideways."""
    doc = fitz.open()
    for i in range(4):
        page = doc.new_page(width=400, height=600)
        page.insert_text((150, 590), "Running footer")
        if i == 3:
            for k in range(6):
                page.insert_text((100 + 20 * k, 500), LONG[:50], rotate=90)
            continue
        page.insert_text((40, 80), "Big title", fontsize=20)
        page.insert_text((40, 110), LONG)
        page.insert_text((40, 125), f"Take {i + 5} mg after meals, three times a day.")
        if i == 1:
            for y, shade in ((400, 200), (200, 50)):
                pix = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 30, 30))
                pix.clear_with(shade)
                page.insert_image(fitz.Rect(50, y, 150, y + 100), pixmap=pix)
        if i == 2:
            for r in range(4):
                page.draw_line((40, 200 + 30 * r), (340, 200 + 30 * r))
                page.draw_line((40 + 100 * r, 200), (40 + 100 * r, 290))
            for r in range(3):
                for c in range(3):
                    page.insert_text((50 + 100 * c, 220 + 30 * r), f"cell {r}{c}")
    doc.save(str(path))
    doc.close()


class RepairTests(unittest.TestCase):
    def test_known_symbols(self):
        self.assertEqual(repair("อารมณ\uf70e")[0], "อารมณ์")
        self.assertEqual(repair("\uf0a3 0. ไม่")[0], "☐ 0. ไม่")
        self.assertEqual(repair("น\u0e4d\u0e49\u0e32")[0], "น้ำ")
        self.assertEqual(repair("37.5 \u0e4dc")[0], "37.5°c")

    def test_clean_text_is_untouched(self):
        text = "ผู้สูงอายุ น้ำหนัก 37.5 °C"
        self.assertEqual(repair(text), (text, {}))

    def test_garbled_text_is_refused(self):
        self.assertIsNone(garble_reason("ผู้สูงอายุควรดื่มน้ำวันละ 8 แก้ว " * 10))
        self.assertIn("garbled", garble_reason("îöóøŠĂÜöĆîđî ผู้สูงอายุ"))
        self.assertIn("garbled", garble_reason("คู่่มืือผู้้ดููแล " * 5))


class CompareTests(unittest.TestCase):
    BASE = ("รับประทานยาพาราเซตามอล 500 มก. ทุก 6 ชั่วโมง\n\n"
            "เช็ดแขนด้านไกลตัวจากปลายแขนเข้าหาหัวใจ\n\n"
            "ห้ามใช้น้ำเย็นเช็ดตัวผู้ป่วยโดยเด็ดขาด")

    def kinds(self, vision):
        return {f.kind for f in compare(self.BASE, vision)}

    def test_same_content_in_other_markup(self):
        vision = ("## รับประทานยาพาราเซตามอล **500 มก.** ทุก ๖ ชั่วโมง\n"
                  "| เช็ดแขนด้านไกลตัวจากปลายแขน<br>เข้าหาหัวใจ |\n|---|\n"
                  "ห้ามใช้น้ำเย็นเช็ดตัวผู้ป่วย\nโดยเด็ดขาด\n\n[FIGURE 1: ภาพ 99 มก.]")
        self.assertEqual(compare(self.BASE, vision), [])

    def test_changed_dose(self):
        f = compare(self.BASE, self.BASE.replace("500", "50"))[0]
        self.assertEqual((f.kind, f.pdf, f.vision), ("number", "500 มก", "50 มก"))

    def test_changed_unit(self):
        self.assertIn("number", self.kinds(self.BASE.replace("500 มก", "500 กรัม")))

    def test_swapped_numbers(self):
        swapped = self.BASE.replace("500", "#").replace("6 ชั่วโมง", "500 ชั่วโมง").replace("#", "6")
        self.assertTrue({"number", "order"} & self.kinds(swapped))

    def test_reversed_word(self):
        self.assertIn("word", self.kinds(self.BASE.replace("ไกล", "ใกล้")))

    def test_damaged_word_that_is_also_printed_elsewhere(self):
        text = "ร้อยละ 20 ของผู้สูงอายุ ทั้งหมด\n\nร้อยละ 30 ของผู้หญิง ทั้งหมด"
        found = compare(text, text.replace("ร้อยละ 30", "ร่อยละ 30"))
        self.assertEqual([f.kind for f in found], ["text"])

    def test_missing_and_extra_line(self):
        self.assertIn("missing", self.kinds(self.BASE.split("\n\nห้าม")[0]))
        self.assertIn("extra", self.kinds(self.BASE + "\n\nควรปรึกษาแพทย์ผู้เชี่ยวชาญทุกครั้ง"))

    def test_labels_fit_and_trigger_review_in_the_exam_app(self):
        for f in compare(self.BASE, "ข้อความอื่นที่ไม่เกี่ยวข้องกันเลย 42 กรัม " * 9):
            self.assertLessEqual(len(f.label()), 180)
            self.assertIn("ตรวจ", f.label())


class TidyTests(unittest.TestCase):
    def test_only_markup_the_exam_app_shows(self):
        self.assertEqual(
            mixed_extractor.tidy("ก<u>*เพื่อ*</u> **<u>ห้าม</u> งอ** 2 * 3 * 4 x<sup>2</sup>"),
            "กเพื่อ **ห้าม งอ** 2 * 3 * 4 x$^{2}$")


    def test_repeated_heading_and_empty_comment(self):
        self.assertEqual(mixed_extractor.tidy("## 2.2 A\n\n**2.2 A** text\n\n## 3. B\n\n**C** x"),
                         "**2.2 A** text\n\n## 3. B\n\n**C** x")
        self.assertEqual(mixed_extractor.tidy("<!-- -->"), "")


class MixedRunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.pdf, self.out = self.dir / "book.pdf", self.dir / "out"
        make_book(self.pdf)
        self.calls = []

    def backend(self, img, prompt, max_tokens, model=None):
        self.calls.append((prompt, base64.b64decode(img)))
        providers._last.usage = (1000, 100)
        figs = 2 if "exactly 2 embedded" in prompt else 0
        return (f"# Big title\n\n{LONG}\n\nTake 6 mg after meals, three times a day."
                + "".join(f"\n\n[FIGURE {i + 1}: picture]" for i in range(figs)))

    def run_mixed(self, *extra):
        buf = io.StringIO()
        with mock.patch.dict(providers.BACKENDS, {"anthropic": self.backend}), \
                redirect_stdout(buf):
            code = mixed_extractor.main([str(self.pdf), "--out", str(self.out),
                                         "--page-offset", "0", *extra])
        return code, buf.getvalue()

    def document(self):
        return json.loads((self.out / "document.json").read_text(encoding="utf-8"))

    def test_routes(self):
        with fitz.open(self.pdf) as doc:
            book = Book(doc)
            pages = [book.page(i) for i in range(4)]
        self.assertEqual([p.route for p in pages], ["text", "vision", "vision", "vision"])
        self.assertTrue(pages[0].markdown.startswith("# Big title\n\nThis page"))
        self.assertNotIn("footer", pages[0].markdown)
        self.assertIn("table", " ".join(pages[2].reasons))
        self.assertEqual([p.rotate for p in pages], [0, 0, 0, 90])

    def test_without_run_nothing_is_paid(self):
        code, text = self.run_mixed()
        self.assertEqual((code, self.calls), (0, []))
        self.assertIn("Nothing was sent", text)
        self.assertEqual([p["extracted"] for p in self.document()["pages"]],
                         [True, False, False, False])

    def test_run_flags_differences_and_never_pays_twice(self):
        self.run_mixed("--run")
        self.assertEqual(len(self.calls), 3)
        pages = self.document()["pages"]
        self.assertTrue(all(p["extracted"] for p in pages))
        self.assertEqual(pages[0]["quality_flags"], [])
        self.assertNotIn("model", pages[0])
        self.assertFalse(any("ตัวเลข" in f for f in pages[1]["quality_flags"]))
        self.assertTrue(any("7 mg" in f and "6 mg" in f for f in pages[2]["quality_flags"]))
        self.assertIn("เทียบไม่ได้", pages[3]["quality_flags"][0])
        self.assertEqual(check_import.figure_problems(self.out), [])
        _, text = self.run_mixed("--run")
        self.assertEqual(len(self.calls), 3)
        self.assertIn("3,000 in, 300 out", text)

    def test_sideways_page_is_sent_upright(self):
        self.run_mixed("--run", "--pages", "3")
        pix = fitz.Pixmap(self.calls[0][1])
        self.assertGreater(pix.width, pix.height)

    def test_other_model_does_not_reuse_answers(self):
        self.run_mixed("--run")
        with self.assertRaises(SystemExit):
            self.run_mixed("--run", "--model", "claude-opus-5-6")

    def test_failed_page_is_reported_and_left_out(self):
        def broken(*a, **k):
            raise providers.EmptyOutput("empty output")
        with mock.patch.object(self, "backend", broken):
            code, text = self.run_mixed("--run", "--pages", "0,1")
        self.assertEqual(code, 1)
        self.assertIn("FAILED", text)
        self.assertFalse(self.document()["pages"][1]["extracted"])

    def test_batch_saves_answers_then_reuses_them(self):
        sent = []

        def create(requests):
            sent.extend(requests)
            return SimpleNamespace(id="b1")

        def results(_):
            for r in sent:
                yield SimpleNamespace(custom_id=r["custom_id"], result=SimpleNamespace(
                    type="succeeded", message=SimpleNamespace(
                        stop_reason="end_turn",
                        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
                        content=[SimpleNamespace(type="text", text="[FIGURE 1: a]\n\n[FIGURE 2: b]")])))
        batches = SimpleNamespace(
            create=create, results=results,
            retrieve=lambda _: SimpleNamespace(
                processing_status="ended",
                request_counts=SimpleNamespace(succeeded=1, errored=0, processing=0)))
        client = SimpleNamespace(messages=SimpleNamespace(batches=batches))
        with mock.patch.dict(sys.modules, {"anthropic": SimpleNamespace(Anthropic=lambda: client)}):
            self.run_mixed("--run", "--batch", "--pages", "1")
            self.run_mixed("--run", "--batch", "--pages", "1")
        self.assertEqual(len(sent), 1)
        prompt = sent[0]["params"]["messages"][0]["content"][1]["text"]
        self.assertIn("exactly 2 embedded", prompt)
        md = self.document()["pages"][1]["markdown"]
        self.assertEqual(md.count("figure_file"), 2)
        batch_extractor.PROMPTS = {}

    def test_figures_are_numbered_top_to_bottom(self):
        with fitz.open(self.pdf) as doc:
            files = common.save_figures(doc, 1, self.dir)
        shades = [fitz.Pixmap(str(f)).pixel(5, 5)[0] for f in files]
        self.assertEqual(shades, [50, 200])


if __name__ == "__main__":
    unittest.main()
