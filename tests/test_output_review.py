"""Opening an output folder beside its PDF. No network, no API keys."""
from __future__ import annotations
import hashlib, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fitz  # noqa: E402
import common, output_review as rv  # noqa: E402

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
        self.assertTrue(any("ตรวจตัวเลข" in w.value for w in at.warning))
        self.assertTrue(any("คู่มือผู้ดำเนินการ" in m.value for m in at.markdown))
        at.toggle[0].set_value(False).run()                      # every page
        at.selectbox(key=f"out-page-{out}").set_value(2).run()   # not extracted
        self.assertEqual([e.value for e in at.exception], [])
        self.assertTrue(any("ยังไม่ได้ถอดความ" in i.value for i in at.info))
        self.assertEqual(before, {f: f.read_bytes() for f in out.iterdir() if f.is_file()})


if __name__ == "__main__":
    unittest.main()
