"""
output_review.py — open a finished output folder beside its source PDF.

The web app's "ตรวจผลลัพธ์" screen uses this module. It lists every folder
next to this file that holds a document.json. To add a folder stored elsewhere,
or to say where a folder's PDF is, register it once on this computer:

    python output_review.py ./out_420 --pdf "C:/books/book.pdf"

Read-only: nothing here changes an output folder. Paths are accepted only from
the command line, because the web app has no login.
"""
from __future__ import annotations
import argparse, hashlib, json, sys
from functools import lru_cache
from pathlib import Path

import fitz  # PyMuPDF
import quality

ROOT = Path(__file__).resolve().parent
REGISTRY = ROOT / "review_folders.json"      # {output folder: PDF path or null}


class ReviewError(Exception):
    """A problem to show to the user (Thai message)."""


# ---------------- folders ----------------

def _registry() -> dict:
    if not REGISTRY.exists():
        return {}
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def list_outputs() -> list[Path]:
    """Output folders, newest first."""
    found = {p.parent.resolve() for p in ROOT.glob("*/document.json")}
    found |= {Path(f) for f in _registry() if (Path(f) / "document.json").is_file()}
    return sorted(found, key=lambda d: (d / "document.json").stat().st_mtime,
                  reverse=True)


def load(out_dir: Path) -> dict:
    """document.json with "document", "n_pages" and "pages"."""
    try:
        data = json.loads((out_dir / "document.json").read_text(encoding="utf-8"))
        data["document"], data["n_pages"], data["pages"][0]["pdf_index"]
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        raise ReviewError(f"อ่านไฟล์ document.json ใน {out_dir.name} ไม่ได้") from e
    return data


def flagged(data: dict) -> dict[int, list[str]]:
    """Flags per extracted page: the saved ones, or fresh offline checks for
    outputs made by extractors that don't save flags."""
    out = {}
    for p in data["pages"]:
        if not p.get("extracted"):
            continue
        flags = p.get("quality_flags")
        if flags is None:
            flags = quality.page_flags(p.get("markdown"))
        if flags:
            out[p["pdf_index"]] = flags
    return out


def figures(out_dir: Path, pno: int) -> list[Path]:
    files = (out_dir / "figures").glob(f"page{pno:04d}_fig*")
    return sorted(files, key=lambda f: (len(f.stem), f.stem))    # fig2 before fig10


# ---------------- source PDF ----------------

def check_pdf(data: dict, pdf: bytes) -> None:
    """Raise unless `pdf` is the file this output was made from. Outputs with
    no saved fingerprint can only be checked by page count."""
    want = data["document"].get("source_sha256")
    if want:
        if hashlib.sha256(pdf).hexdigest() != want:
            raise ReviewError("PDF นี้ไม่ใช่ไฟล์เดียวกับที่ใช้ถอดความ")
        return
    try:
        with fitz.open(stream=pdf, filetype="pdf") as doc:
            n = len(doc)
    except Exception as e:
        raise ReviewError("เปิดไฟล์ PDF นี้ไม่ได้") from e
    if n != data["n_pages"]:
        raise ReviewError(f"PDF มี {n} หน้า แต่ผลลัพธ์มี {data['n_pages']} หน้า")


def find_pdf(out_dir: Path, data: dict) -> Path | None:
    """The matching PDF: the registered one, else one with the source file's
    name in a usual place. None if there is no match."""
    registered = _registry().get(str(out_dir))
    candidates = [Path(registered)] if registered else []
    name = data["document"].get("source_file")
    if name:
        name = Path(name).name
        candidates += [d / name for d in (out_dir, out_dir.parent, ROOT, ROOT / "inputs")]
    want = data["document"].get("source_sha256")
    for pdf in candidates:
        try:
            st = pdf.stat()
            if pdf.is_file() and _matches(pdf, st.st_mtime_ns, st.st_size, want,
                                          data["n_pages"]):
                return pdf
        except OSError:
            continue
    return None


@lru_cache(maxsize=64)
def _matches(pdf: Path, mtime: int, size: int, sha: str | None, n_pages: int) -> bool:
    # mtime and size are only cache keys: a changed file is checked again
    try:
        check_pdf({"document": {"source_sha256": sha}, "n_pages": n_pages},
                  pdf.read_bytes())
        return True
    except ReviewError:
        return False


def page_png(pdf: Path | bytes, pno: int, dpi: int = 130) -> bytes:
    with (fitz.open(stream=pdf, filetype="pdf") if isinstance(pdf, bytes)
          else fitz.open(pdf)) as doc:
        return doc[pno].get_pixmap(dpi=dpi).tobytes("png")


# ---------------- command line ----------------

def register(out_dir: Path, pdf: Path | None) -> None:
    out_dir = out_dir.resolve()
    data = load(out_dir)
    if pdf:
        pdf = pdf.resolve()
        check_pdf(data, pdf.read_bytes())
    reg = _registry()
    reg[str(out_dir)] = str(pdf) if pdf else reg.get(str(out_dir))
    tmp = REGISTRY.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(REGISTRY)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path, help="output folder with a document.json")
    ap.add_argument("--pdf", type=Path, help="the PDF it was made from")
    args = ap.parse_args(argv)
    try:
        register(args.out, args.pdf)
    except (ReviewError, OSError) as e:
        print(f"Not registered: {e}")
        return 1
    print(f"Registered {args.out.resolve()}")
    print('Open it with: streamlit run app.py, menu "ตรวจผลลัพธ์"')
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
