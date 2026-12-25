"""
finding_view.py — show where the PDF's text and the AI's reading differ.

Flags hold short snippets with the spaces taken out (page_compare._squash), often
cut in the middle of a Thai syllable. These helpers find such a snippet again in
the page text or on the page image, and mark what differs. Offline; the result is
for display only. Returned strings use Streamlit's coloured-text Markdown.
"""
from __future__ import annotations
import re
from difflib import SequenceMatcher

import fitz  # PyMuPDF
from page_compare import Finding

_SKIP = re.compile(r"[\s*_\-.…:]")            # what page_compare ignores
_MARK = "\u0E31\u0E34-\u0E3A\u0E47-\u0E4E"     # Thai marks that sit on a letter
_CLUSTER = re.compile(f".[{_MARK}]*", re.S)
_MD = re.compile(r"([\\`*_~$\[\]<>#:|])")
MAX_HITS = 6                                   # more places than this says nothing


def escape(text: str) -> str:
    return _MD.sub(r"\\\1", text)


def _spans(chars: list[str], needle: str) -> list[tuple[int, int]]:
    """(first, last + 1) positions of `needle` in `chars`, ignoring spacing."""
    want = _SKIP.sub("", needle)
    if not want:
        return []
    keep = [i for i, c in enumerate(chars) if len(c) == 1 and not _SKIP.match(c)]
    text = "".join(chars[i] for i in keep)
    out, at = [], text.find(want)
    while at >= 0:
        first, last = keep[at], keep[at + len(want) - 1]
        # "5" must not match inside "150" or "2.5"
        before = "".join(chars[max(0, first - 2):first])
        after = "".join(chars[last + 1:last + 3])
        if not (want[0].isdigit() and re.search(r"\d[.,]?$", before)
                or want[-1].isdigit() and re.match(r"[.,]?\d", after)):
            out.append((first, last + 1))
        at = text.find(want, at + 1)
    return out if len(out) <= MAX_HITS else []


def needles(f: Finding, side: str) -> list[str]:
    """What to look for: side is "pdf" or "vision"."""
    value = getattr(f, side)
    if not value or f.kind in ("order", "word"):     # a list of values, no one place
        return []
    parts = value.split(", ") if f.kind == "number" else [value]
    # numbers were normalised ("5 มก"); long snippets end in "…"
    return [p.rstrip("…").strip() for p in parts if p.rstrip("…").strip()]


def page_rects(page, findings: list[Finding]) -> list[fitz.Rect]:
    """Places on the PDF page to look at: the PDF's version of each finding, or
    the AI's version where the PDF's can't be found."""
    chars, boxes = [], []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for c in span["chars"]:
                    chars.append(c["c"])
                    boxes.append((id(line), fitz.Rect(c["bbox"])))
    rects = []
    for f in findings:
        for side in ("pdf", "vision"):
            hits = [s for n in needles(f, side) for s in _spans(chars, n)]
            for a, b in hits:
                by_line = {}
                for line, box in boxes[a:b]:
                    by_line[line] = by_line.get(line, fitz.Rect(box)) | box
                rects += by_line.values()
            if hits:
                break
    return rects


def draw(page, rects) -> None:
    """Highlight on an open page (in memory only)."""
    for r in rects:
        page.draw_rect(r + (-2, -2, 2, 2), color=(0.9, 0.4, 0), fill=(1, 0.8, 0),
                       fill_opacity=0.35, width=1)


def mark_text(md: str, findings: list[Finding]) -> str:
    """Page Markdown with the AI's version of each finding highlighted. Places
    where a highlight could break the Markdown are left alone."""
    spans = sorted({s for f in findings for n in needles(f, "vision")
                    for s in _spans(list(md), n)})
    out, at = [], 0
    for a, b in spans:
        while b < len(md) and re.match(f"[{_MARK}]", md[b]):
            b += 1                                  # finish the syllable
        while a > at and re.match(f"[{_MARK}]", md[a]):
            a -= 1
        line = md[md.rfind("\n", 0, a) + 1:(md.find("\n", b) + 1 or len(md) + 1) - 1]
        if a < at or re.search(r"[|\n\[\]*_`<>]", md[a:b]) or "$" in line:
            continue
        out += [md[at:a], ":orange-background[", md[a:b], "]"]
        at = b
    return "".join(out) + md[at:]


def side_by_side(f: Finding) -> tuple[str, str]:
    """(PDF, AI) with the differing letters coloured. Whole Thai letters are
    coloured, since a lone vowel or tone mark can't be read."""
    if not f.pdf or not f.vision:
        return tuple(escape(s) if s else "*(ไม่มี)*" for s in (f.pdf, f.vision))
    a, b = (_CLUSTER.findall(re.sub(f"^[{_MARK}]+", "", s)) for s in (f.pdf, f.vision))
    left, right = [], []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        for parts, piece in ((left, "".join(a[i1:i2])), (right, "".join(b[j1:j2]))):
            if piece.strip() and op != "equal":
                parts.append(f":red-background[{escape(piece)}]")
            else:
                parts.append(escape(piece))
    return "".join(left), "".join(right)
