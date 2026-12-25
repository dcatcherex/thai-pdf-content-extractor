"""
page_compare.py — compare a page's own PDF text with a vision transcription.

    findings = compare(pdf_text, vision_text)    # -> [Finding, ...]

Offline. Layout, spacing and Markdown are ignored; what counts is numbers
(with their unit), words that reverse an instruction, and lines that only one
side has. It never decides who is right: a person does.
"""
from __future__ import annotations
import re, unicodedata
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher

_THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
_UNITS = ("มิลลิเมตรปรอท|มม\\.?ปรอท|มิลลิกรัม|ไมโครกรัม|กิโลกรัม|กิโลแคลอรี|มิลลิลิตร|"
          "เซนติเมตร|มิลลิเมตร|มก|มคก|มล|กก|กรัม|ลิตร|ซีซี|ซม|มม|เมตร|"
          "ช้อนโต๊ะ|ช้อนชา|ช้อนกินข้าว|ทัพพี|แก้ว|เม็ด|หยด|ครั้ง|วินาที|นาที|ชั่วโมง|"
          "วัน|สัปดาห์|เดือน|ปี|องศา|คน|เท่า|"
          "mmHg|mcg|mg|ml|kg|cc|cm|mm|kcal|°[cCfF]|%|g")
_NUMBER = re.compile(rf"(?<![\w.])([<>≤≥]?\d+(?:[.,/:]\d+)*(?:[-–]\d+(?:[.,/]\d+)*)?|[½¼¾])"
                     rf"\s*({_UNITS})?")
# Words where a misread reverses or changes an instruction.
_CRITICAL = ("ไม่ควร", "ไม่ต้อง", "ไม่", "ห้าม", "ควร", "ต้อง", "ไกล", "ใกล้",
             "ซ้าย", "ขวา", "ก่อน", "หลัง", "มากกว่า", "น้อยกว่า", "เพิ่ม", "ลด",
             "งด", "ยกเว้น")
_CRITICAL_RE = re.compile("|".join(_CRITICAL))

MIN_LINE = 8            # shorter fragments are covered by the number check
MISSING = 0.6           # less alike than this = the other side doesn't have it


@dataclass
class Finding:
    kind: str           # number | order | word | missing | extra | text
    pdf: str
    vision: str

    def label(self) -> str:
        """Short Thai text for the exam app's review list (max 180 chars)."""
        p, v = _cut(self.pdf), _cut(self.vision)
        return {
            "number": f"ตรวจตัวเลข: PDF = {p or '(ไม่มี)'} | AI = {v or '(ไม่มี)'}",
            "order": f"ตรวจลำดับตัวเลข: PDF = {p} | AI = {v}",
            "word": f"ตรวจคำสำคัญ: PDF = {p or '(ไม่มี)'} | AI = {v or '(ไม่มี)'}",
            "missing": f"ตรวจข้อความที่ AI อาจตกหล่น: {p}",
            "extra": f"ตรวจข้อความที่ไม่มีใน PDF: {v}",
            "text": f"ตรวจคำที่ต่างกัน: PDF = {p} | AI = {v}",
        }[self.kind]

    @classmethod
    def parse(cls, label: str) -> "Finding | None":
        """The finding behind a label(), or None for any other flag."""
        for kind, name in (("number", "ตรวจตัวเลข"), ("order", "ตรวจลำดับตัวเลข"),
                           ("word", "ตรวจคำสำคัญ"), ("text", "ตรวจคำที่ต่างกัน")):
            if m := re.fullmatch(re.escape(name) + r": PDF = (.*) \| AI = (.*)", label):
                return cls(kind, *("" if v == "(ไม่มี)" else v for v in m.groups()))
        for kind, name in (("missing", "ตรวจข้อความที่ AI อาจตกหล่น: "),
                           ("extra", "ตรวจข้อความที่ไม่มีใน PDF: ")):
            if label.startswith(name):
                value = label[len(name):]
                return cls(kind, value, "") if kind == "missing" else cls(kind, "", value)
        return None


def _cut(s, n=70):
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def plain(md: str) -> str:
    """Visible page text only: no Markdown, figure descriptions or comments."""
    md = re.sub(r"<!--.*?-->", "", md, flags=re.S)
    md = re.sub(r"\[FIGURE.*?\](?=\s*(?:\n|$))", "", md, flags=re.S)
    md = re.sub(r"<br\s*/?>", "\n", md)
    md = re.sub(r"</?\w+[^>]*>", "", md)
    md = re.sub(r"\$\^\{?([^${}]*)\}?\$", r"\1", md)
    md = re.sub(r"^\s*\|?[\s:|-]*-{3,}[\s:|-]*$", "", md, flags=re.M)
    md = re.sub(r"^\s*#+\s*", "", md, flags=re.M)
    md = re.sub(r"\\([.*_#|>()\[\]-])", r"\1", md)
    md = md.replace("**", "").replace("|", "\n")
    md = unicodedata.normalize("NFC", md).translate(_THAI_DIGITS)
    md = md.translate(str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹–—‘’“”•▪", "0123456789--''\"\"--"))
    return md.replace("˚", "°").replace("º", "°")


def _squash(s):
    return re.sub(r"[\s*_\-.…:]+", "", s)


def numbers(text: str) -> list[str]:
    return [(m[1] + (" " + m[2] if m[2] else "")).replace("–", "-")
            for m in _NUMBER.finditer(text)]


def _bare(token):
    return token.split(" ")[0]


def _diff_numbers(a, b):
    """Numbers on one side only. A unit is compared only when both sides have
    one next to the number: tables often keep units in a header cell."""
    left, right = Counter(numbers(a)), Counter(numbers(b))
    common = left & right
    left, right = left - common, right - common
    for x in list(left.elements()):
        for y in list(right.elements()):
            if _bare(x) == _bare(y) and (" " not in x or " " not in y):
                left[x] -= 1
                right[y] -= 1
                break
    return list((+left).elements()), list((+right).elements())


def _lines(text):
    return [l for l in (x.strip() for x in text.split("\n"))
            if len(_squash(l)) >= MIN_LINE]


def _best(line, other):
    """(similarity, matching piece) of `line` inside `other` (both squashed)."""
    m = SequenceMatcher(None, line, other, autojunk=False).find_longest_match()
    if m.size < 4:
        return 0.0, ""
    start = max(0, m.b - m.a)
    piece = other[start:start + len(line) + 4]
    blocks = [b for b in SequenceMatcher(None, line, piece, autojunk=False)
              .get_matching_blocks() if b.size]
    if not blocks:
        return 0.0, ""
    piece = piece[blocks[0].b:blocks[-1].b + blocks[-1].size
                  + len(line) - blocks[-1].a - blocks[-1].size]
    return SequenceMatcher(None, line, piece, autojunk=False).ratio(), piece


def _snippets(a, b, pad=8):
    """The differing parts of two similar strings, with some context."""
    out = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            out.append((a[max(0, i1 - pad):i2 + pad], b[max(0, j1 - pad):j2 + pad]))
    return out


def compare(pdf_md: str, vision_md: str) -> list[Finding]:
    a, b = plain(pdf_md), plain(vision_md)
    sa, sb = _squash(a), _squash(b)
    found = []

    left, right = _diff_numbers(a, b)
    if left or right:
        found.append(Finding("number", ", ".join(left), ", ".join(right)))
    else:
        na, nb = ([_bare(x) for x in numbers(t)] for t in (a, b))
        if na != nb:
            k = next((i for i, (x, y) in enumerate(zip(na, nb)) if x != y), 0)
            found.append(Finding("order", " ".join(na[k:k + 6]), " ".join(nb[k:k + 6])))

    ca, cb = (Counter(_CRITICAL_RE.findall(t)) for t in (sa, sb))
    if ca != cb:
        found.append(Finding("word", ", ".join((ca - cb).elements()),
                             ", ".join((cb - ca).elements())))

    seen = set()
    for kind, src, own, other in (("missing", a, sa, sb), ("extra", b, sb, sa)):
        for line in _lines(src):
            s = _squash(line)
            if s in other:
                continue
            # Table cells can be cut up differently, so the words may sit
            # apart. Counting them still exposes one damaged copy; "extra"
            # skips the count, as merged cells are repeated on purpose.
            words = [w for w in map(_squash, line.split()) if w]
            if all(w in other and (kind == "extra" or
                                   other.count(w) >= own.count(w)) for w in words):
                continue
            score, piece = _best(s, other)
            if score < MISSING:
                found.append(Finding(kind, *((line, "") if kind == "missing"
                                             else ("", line))))
            elif kind == "missing":
                for x, y in _snippets(s, piece):
                    if (x, y) not in seen:
                        seen.add((x, y))
                        found.append(Finding("text", x, y))
    return found
