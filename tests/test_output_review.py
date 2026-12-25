"""Opening an output folder beside its PDF. No network, no API keys."""
from __future__ import annotations
import hashlib, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fitz  # noqa: E402
import common, corrections, finding_view, output_review as rv  # noqa: E402
from page_compare import Finding  # noqa: E402

GOOD = "# หัวข้อ\n\nคู่มือผู้ดำเนินการดูแลผู้สูงอายุ ข้อความปกติที่ยาวพอสมควร\n"


class OutputReview(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        for name, value in (("ROOT", self.tmp / "tool"),
                            ("REGISTRY", self.tmp / "tool" / "review_folders.json")):
            p = mock.patch.object(rv, name, value)
            p.start(); self.addCleanup(p.stop)
        (self.tmp / "tool").mkdir()
        (self.tmp / "books").mkdir()
        self.pdf = self.make_pdf("book.pdf", 3)

    def make_pdf(self, name, n):
        path = self.tmp / "books" / name
        with fitz.open() as doc:
            for i in range(n):
                doc.new_page().insert_text((72, 72), f"{name} {i}")
            doc.save(path)
        return path

    def make_out(self, where="tool/out_a", sha=True):
        out = self.tmp / where
        out.mkdir(parents=True)
        meta = {"source_file": "book.pdf", "title": "คู่มือ", "page_offset": 0}
        if sha:
            meta["source_sha256"] = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        common.assemble_from_pages({
            0: {"markdown": GOOD, "quality_flags": []},
            1: {"markdown": GOOD, "quality_flags": ["ตรวจตัวเลข: PDF = 5 | AI = 6"]},
        }, out, 3, meta)
        return out

    def test_register_folder_elsewhere_and_find_its_pdf(self):
        inside, outside = self.make_out(), self.make_out("far/out_b")
        self.assertEqual(rv.list_outputs(), [inside])
        self.assertIsNone(rv.find_pdf(inside, rv.load(inside)))
        self.assertEqual(rv.main([str(outside), "--pdf", str(self.pdf)]), 0)
        self.assertEqual(set(rv.list_outputs()), {inside, outside})
        self.assertEqual(rv.find_pdf(outside, rv.load(outside)), self.pdf)

    def test_wrong_pdf_is_refused(self):
        out, other = self.make_out(), self.make_pdf("other.pdf", 3)
        self.assertEqual(rv.main([str(out), "--pdf", str(other)]), 1)
        (out / "book.pdf").write_bytes(other.read_bytes())       # right name only
        self.assertIsNone(rv.find_pdf(out, rv.load(out)))
        (out / "book.pdf").write_bytes(self.pdf.read_bytes())
        self.assertEqual(rv.find_pdf(out, rv.load(out)), out / "book.pdf")

    def test_without_fingerprint_page_count_must_match(self):
        data = rv.load(self.make_out(sha=False))
        rv.check_pdf(data, self.pdf.read_bytes())
        with self.assertRaises(rv.ReviewError):
            rv.check_pdf(data, self.make_pdf("short.pdf", 2).read_bytes())

    def test_flags_saved_or_computed(self):
        data = rv.load(self.make_out())
        self.assertEqual(list(rv.flagged(data)), [1])            # page 2 not extracted
        for p in data["pages"]:
            p.pop("quality_flags", None)
        self.assertEqual(rv.flagged(data), {})
        data["pages"][0]["markdown"] = "สั้น"
        self.assertEqual(list(rv.flagged(data)), [0])

    def test_broken_folder(self):
        out = self.make_out()
        (out / "document.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(rv.ReviewError):
            rv.load(out)

    # ---- corrections ----

    FIX = "ข้อความที่แก้ด้วยมือ ยาวพอที่จะไม่ถูกแจ้งเตือนว่าข้อความสั้นเกินไป"
    TAIL = "\n\n<!-- figure_file: page0001_fig1.png -->"

    def rerun(self, out, text=GOOD, only=None, **meta):
        """What an extractor does at the end of a run."""
        pages = {0: {"markdown": GOOD, "quality_flags": []},
                 1: {"markdown": text.strip() + self.TAIL, "quality_flags": ["ตรวจ: x"]}}
        common.assemble_from_pages({p: r for p, r in pages.items() if only in (None, p)},
                                   out, 3, {**rv.load(out)["document"], **meta})
        return rv.load(out)["pages"][1]

    def test_correction_reaches_every_file_and_survives_rerun(self):
        out = self.make_out()
        self.rerun(out)
        rv.save_page(out, 1, self.FIX, GOOD.strip(), resolved=True)
        page = rv.load(out)["pages"][1]
        self.assertEqual(page["markdown"], self.FIX + self.TAIL)
        self.assertEqual(rv.flagged(rv.load(out)), {})
        for name in ("document.md", "chunks.jsonl"):
            self.assertIn(self.FIX, (out / name).read_text(encoding="utf-8"))
        self.assertEqual(self.rerun(out), page)
        self.rerun(out, only=0)                            # page left out of one run
        self.assertEqual(self.rerun(out), page)

    def test_new_reading_keeps_fix_but_flags_it(self):
        out = self.make_out()
        self.rerun(out)
        rv.save_page(out, 1, self.FIX, GOOD.strip(), resolved=True)
        page = self.rerun(out, text=GOOD + "ใหม่")
        self.assertEqual(page["markdown"], self.FIX + self.TAIL)
        self.assertEqual(page["quality_flags"], [corrections.STALE, "ตรวจ: x"])
        self.assertIn(corrections.STALE, self.rerun(out, text=GOOD + "ใหม่")["quality_flags"])
        rv.undo_page(out, 1, self.FIX)
        self.assertEqual(rv.load(out)["pages"][1]["markdown"], GOOD + "ใหม่" + self.TAIL)

    def test_other_pdf_never_gets_the_fix(self):
        out = self.make_out()
        rv.save_page(out, 1, self.FIX, GOOD, resolved=False)
        page = self.rerun(out, source_sha256="other", source_file="other.pdf")
        self.assertEqual(page["markdown"], GOOD.strip() + self.TAIL)
        rv.save_page(out, 0, self.FIX, GOOD, resolved=False)
        self.assertEqual(list(corrections.read(out)["pages"]), ["0"])
        self.assertEqual(len(list(out.glob("corrections-*.json"))), 1)   # old ones kept

    def test_refused_saves_change_nothing(self):
        out = self.make_out()
        rv.save_page(out, 1, self.FIX, GOOD, resolved=False)
        before = {f: f.read_bytes() for f in out.iterdir() if f.is_file()}
        for pno, text, seen in ((1, "ฉบับอื่น", GOOD), (1, "  ", self.FIX),
                                (0, GOOD, GOOD), (2, "x", "")):
            with self.assertRaises(rv.ReviewError):
                rv.save_page(out, pno, text, seen, False)
        self.assertEqual(before, {f: f.read_bytes() for f in out.iterdir() if f.is_file()})

    def test_damaged_corrections_stop_the_rebuild(self):
        out = self.make_out()
        (out / corrections.NAME).write_text("{", encoding="utf-8")
        with self.assertRaises(rv.ReviewError):
            rv.save_page(out, 1, self.FIX, GOOD, False)
        with self.assertRaises(ValueError):
            self.rerun(out)

    def test_failed_rebuild_can_be_retried(self):
        out = self.make_out()
        with mock.patch.object(common, "assemble_from_pages", side_effect=PermissionError):
            with self.assertRaises(rv.ReviewError):
                rv.save_page(out, 1, self.FIX, GOOD, False)
        rv.save_page(out, 1, self.FIX, GOOD, False)
        self.assertEqual(rv.load(out)["pages"][1]["markdown"], self.FIX)
        rv.undo_page(out, 1, self.FIX)
        self.assertEqual(rv.load(out)["pages"][1]["markdown"], GOOD)

    # ---- checked pages ----

    def test_check_clears_flags_until_the_text_changes(self):
        out = self.make_out()
        self.rerun(out)
        before = (out / "document.json").read_bytes()
        rv.check_page(out, 1, GOOD.strip())
        page = rv.load(out)["pages"][1]
        self.assertTrue(page["checked"])
        self.assertEqual(rv.flagged(rv.load(out)), {})
        self.assertEqual(self.rerun(out), page)                   # same text: still checked
        again = self.rerun(out, text=GOOD + "ใหม่")
        self.assertNotIn("checked", again)
        self.assertEqual(again["quality_flags"], ["ตรวจ: x"])
        self.rerun(out)
        rv.uncheck_page(out, 1, GOOD.strip())
        self.assertEqual((out / "document.json").read_bytes(), before)

    def test_check_and_corrections_together(self):
        out = self.make_out()
        self.rerun(out)
        rv.check_page(out, 1, GOOD.strip())
        rv.save_page(out, 1, self.FIX, GOOD.strip(), resolved=False)   # edit ends the check
        page = rv.load(out)["pages"][1]
        self.assertNotIn("checked", page)
        self.assertEqual(page["quality_flags"], ["ตรวจ: x"])
        rv.check_page(out, 1, self.FIX)
        self.assertTrue(rv.load(out)["pages"][1]["checked"])
        rv.uncheck_page(out, 1, self.FIX)
        self.assertEqual(rv.load(out)["pages"][1], page)
        rv.undo_page(out, 1, self.FIX)
        self.assertNotIn("checked", rv.load(out)["pages"][1])

    # ---- differences ----

    def test_labels_parse_back(self):
        for f in (Finding("number", "", "256"), Finding("order", "1 30", "30 1"),
                  Finding("word", "ไม่", ""), Finding("missing", "ก ข", ""),
                  Finding("extra", "", "C. x"), Finding("text", "กา", "กี")):
            self.assertEqual(Finding.parse(f.label()), f)
        self.assertIsNone(Finding.parse("ตรวจ: ตารางมีช่องว่างมาก"))

    def test_places_are_found_despite_spacing(self):
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 72), "Dose 5 mg, not 150 mg")
            page.insert_text((72, 200), "take it be-fore meals")
            near = lambda f: [round(r.y1 / 100) for r in finding_view.page_rects(page, [f])]
            self.assertEqual(near(Finding("text", "itbeforemeals", "x")), [2])
            self.assertEqual(near(Finding("number", "5 mg", "")), [1])       # not in 150
            self.assertEqual(near(Finding("number", "", "150 mg")), [1])     # AI side
            self.assertEqual(near(Finding("text", "absent", "gone")), [])

    def test_highlight_never_breaks_markdown(self):
        mark = lambda md, v: finding_view.mark_text(md, [Finding("text", "", v)])
        self.assertEqual(mark("ผู้ สูงอายุ ดี", "ูงอาย"), "ผู้ :orange-background[สูงอายุ] ดี")
        for md, v in (("| ก | ข |", "ก|ข"), ("**กข**ค", "ขค"), ("$x^25$", "25")):
            self.assertEqual(mark(md, v), md)
        left, right = finding_view.side_by_side(Finding("text", "ีวีธี", "ีวิธี"))
        self.assertEqual((left, right), (":red-background[วี]ธี", ":red-background[วิ]ธี"))

    def test_screen_navigation_and_check(self):
        from streamlit.testing.v1 import AppTest
        out = self.make_out()
        rv.register(out, self.pdf)
        at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
        at.session_state["goto"] = "ตรวจผลลัพธ์"
        at.run()
        page = lambda: at.selectbox(key=f"out-page-{out}").value
        button = lambda text: [b for b in at.button if text in b.label][0]
        at.toggle[0].set_value(False).run()
        self.assertEqual(page(), 1)
        button("ก่อนหน้า").click().run()
        self.assertEqual(page(), 0)
        at.text_area[0].set_value("ร่างที่ยังไม่บันทึก").run()
        self.assertTrue(button("ตรวจแล้ว ถูกต้อง").disabled)
        button("หน้าที่ควรตรวจถัดไป").click().run()
        self.assertEqual(page(), 1)
        button("ก่อนหน้า").click().run()
        self.assertEqual(at.text_area[0].value, "ร่างที่ยังไม่บันทึก")      # draft kept
        button("หน้าที่ควรตรวจถัดไป").click().run()
        button("ตรวจแล้ว ถูกต้อง").click().run()
        self.assertEqual([e.value for e in at.exception], [])
        self.assertTrue(rv.load(out)["pages"][1]["checked"])

    def test_screen(self):
        from streamlit.testing.v1 import AppTest
        out = self.make_out()

        def open_app():
            at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
            at.session_state["goto"] = "ตรวจผลลัพธ์"
            at.run()
            self.assertEqual([e.value for e in at.exception], [])
            return at
        at = open_app()                                          # PDF not found yet
        self.assertTrue(any("ไม่พบไฟล์ PDF" in w.value for w in at.warning))
        rv.register(out, self.pdf)
        before = {f: f.read_bytes() for f in out.iterdir() if f.is_file()}
        at = open_app()
        self.assertTrue(any("| ตัวเลข | :red-background[5]" in m.value for m in at.markdown))
        self.assertTrue(any("คู่มือผู้ดำเนินการ" in m.value for m in at.markdown))
        at.text_area[0].set_value("ข้อความที่แก้แล้ว ยาวพอที่จะไม่ถูกแจ้งเตือนว่าหน้าสั้นเกินไป")
        [b for b in at.button if b.label == "บันทึกการแก้ไข"][0].click().run()
        self.assertEqual([e.value for e in at.exception], [])
        self.assertIn("ข้อความที่แก้แล้ว", rv.load(out)["pages"][1]["markdown"])
        [b for b in at.button if b.label == "ยืนยันคืนค่า"][0].click().run()
        self.assertEqual([e.value for e in at.exception], [])
        self.assertEqual(at.text_area[0].value, GOOD)
        at.toggle[0].set_value(False).run()                      # every page
        at.selectbox(key=f"out-page-{out}").set_value(2).run()   # not extracted
        self.assertEqual([e.value for e in at.exception], [])
        self.assertTrue(any("ยังไม่ได้ถอดความ" in i.value for i in at.info))
        self.assertEqual(before, {f: f.read_bytes() for f in before})   # undo restores all


if __name__ == "__main__":
    unittest.main()
