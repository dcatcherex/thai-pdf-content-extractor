"""
text_layer.py — use a PDF's own text when it is trustworthy. Offline, free.

    book = Book(doc)          # scans the whole PDF once
    book.page(pno)            # -> TextPage: markdown, route, reasons, repairs

Many Thai PDFs have a scrambled text layer (see ARCHITECTURE.md §1), so every
page must earn the "text" route: enough text, no sign of scrambling, and no
picture, table, columns or drawing that plain text would lose. Everything else
is routed to "vision".
"""
from __future__ import annotations
import re, unicodedata
from collections import Counter
from dataclasses import dataclass, field

# Private-use code points that Thai fonts use for shifted vowels/tone marks.
_THAI_PUA = dict(zip(
    range(0xF700, 0xF71B),
    "ฐ" "ิีึื" "่้๊๋์" "่้๊๋์" "ญ" "ัํ็" "่้๊๋์" "ฺุู"))
# Symbol-font characters: Wingdings 2 / Wingdings / Symbol.
_SYMBOLS = {0xF0A3: "☐", 0xF052: "☑", 0xF0FE: "☑", 0xF0A8: "☐", 0xF06F: "☐",
            0xF0FC: "✓", 0xF0B7: "•", 0xF0A7: "▪", 0xF0D8: "➢", 0xF0E0: "→"}
_REPAIR = {**_THAI_PUA, **_SYMBOLS}

_MARK = "\u0E31\u0E34-\u0E3A\u0E47-\u0E4E"
_SARA_AM = re.compile("\u0E4D([\u0E48-\u0E4B]?)\u0E32")        # ํ + tone + า
_DEGREE = re.compile("(\\d)\\s*ํ\\s*(?=[cCfF]\\b)")          # 37.5 ํc = 37.5°c
_DOUBLED = re.compile(f"([{_MARK}])\\1|[\u0E48-\u0E4B]{{2}}")
_ORPHAN = re.compile(f"(?:^|[\\sA-Za-z0-9])[{_MARK}\u0E33]", re.M)
# Letters a Thai page never needs, but scrambled fonts produce in bulk.
_MOJIBAKE = re.compile("[\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u024F\u0370-\u03FF"
                       "\u0400-\u04FF\uE000-\uF8FF\uFFFD]")

MIN_CHARS = 40          # less text than this: let vision look at the page
COLUMN_GAP = 40         # points between fragments on one line = separate columns
COLUMN_ROWS = 4         # this many such lines = a column layout
DRAWING_SHAPES = 8      # this many shapes of its own = a drawn diagram


def repair(text: str) -> tuple[str, Counter]:
    """Fix characters with one certain meaning. Returns (text, repairs made)."""
    done = Counter()
    out = []
    for ch in text:
        new = _REPAIR.get(ord(ch))
        if new:
            done[f"U+{ord(ch):04X} → {new}"] += 1
        out.append(new or ch)
    text = "".join(out)
    text, n = _SARA_AM.subn("\\1\u0E33", text)
    if n:
        done["ํ+า → ำ"] += n
    text, n = _DEGREE.subn("\\1°", text)
    if n:
        done["ํ → °"] += n
    return unicodedata.normalize("NFC", text), done


def garble_reason(text: str) -> str | None:
    """Why this (repaired) text can't be trusted, or None if it looks clean."""
    thai = len(re.findall("[\u0E00-\u0E7F]", text))
    bad = len(_MOJIBAKE.findall(text))
    if bad >= 3 and bad > 0.01 * (thai + bad):
        return f"garbled text ({bad} wrong characters)"
    marks = len(_DOUBLED.findall(text)) + len(_ORPHAN.findall(text))
    if marks >= 3 and marks > 0.002 * max(thai, 1):
        return f"garbled text ({marks} misplaced Thai marks)"
    return None


@dataclass
class TextPage:
    pno: int
    markdown: str
    route: str                                  # "text" | "vision"
    reasons: list[str] = field(default_factory=list)
    repairs: dict = field(default_factory=dict)
    usable: bool = True                         # clean enough to compare with
    rotate: int = 0                             # degrees clockwise to read it
    cells: str = ""                             # same text, table cells apart


def _key(text: str) -> str:
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", text)).strip()


class Book:
    def __init__(self, doc):
        self.doc = doc
        self._lines = [self._read(p) for p in doc]
        self._find_furniture()
        sizes = Counter()
        for lines in self._lines:
            for ln in lines:
                for s in ln["spans"]:
                    sizes[round(s["size"])] += len(s["text"].strip())
        self.body_size = sizes.most_common(1)[0][0] if sizes else 12

    # ---- reading ----

    @staticmethod
    def _read(page):
        out = []
        for b in page.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                raw = "".join(s["text"] for s in ln["spans"])
                if raw.strip() or "\r" in raw:
                    x0, y0, x1, y1 = ln["bbox"]
                    out.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1,
                                "text": raw, "spans": ln["spans"],
                                "level": ln["dir"][0] > 0.9, "dir": ln["dir"]})
        return out

    def _find_furniture(self):
        """Lines repeated on many pages at the page edge (or sideways) are
        running headers, footers or page numbers, not content."""
        n, text_n, draw_n = len(self.doc), Counter(), Counter()
        self._drawings = []
        for page, lines in zip(self.doc, self._lines):
            h = page.rect.height
            text_n.update({_key(l["text"]) for l in lines
                           if l["text"].strip() and self._at_edge(l, h)})
            boxes = {tuple(round(v / 4) for v in d["rect"]):
                     {"rect": tuple(d["rect"])} for d in page.get_drawings()}
            self._drawings.append(boxes)
            draw_n.update(boxes.keys())
        need = max(3, 0.2 * n)
        self._furniture = {k for k, c in text_n.items() if c >= need}
        self._draw_furniture = {k for k, c in draw_n.items()
                                if c >= max(3, 0.02 * n)}

    @staticmethod
    def _at_edge(line, height):
        return (not line["level"] or line["y0"] > 0.9 * height
                or line["y1"] < 0.08 * height)

    def body(self, pno):
        h = self.doc[pno].rect.height
        return [l for l in self._lines[pno] if l["level"] and not (
            self._at_edge(l, h) and _key(l["text"]) in self._furniture)]

    # ---- layout ----

    @staticmethod
    def _rows(lines):
        """Merge fragments that sit on the same printed line, left to right."""
        rows = []
        for ln in sorted(lines, key=lambda l: (l["y0"] + l["y1"], l["x0"])):
            mid = (ln["y0"] + ln["y1"]) / 2
            if rows and abs(mid - rows[-1]["mid"]) < 0.35 * (ln["y1"] - ln["y0"]):
                rows[-1]["parts"].append(ln)
            else:
                rows.append({"mid": mid, "parts": [ln]})
        for r in rows:
            r["parts"].sort(key=lambda l: l["x0"])
            r["ends"] = any("\r" in l["text"] for l in r["parts"])
            r["inked"] = [l for l in r["parts"] if l["text"].strip()]
        return rows

    def _tables(self, pno):
        """Ruled tables with real content (banners and footers are ignored)."""
        found = 0
        for t in self.doc[pno].find_tables().tables:
            x0, y0, x1, y1 = t.bbox
            inside = [l for l in self.body(pno) if l["text"].strip()
                      and x0 <= (l["x0"] + l["x1"]) / 2 <= x1
                      and y0 <= (l["y0"] + l["y1"]) / 2 <= y1]
            cells = [(r, c) for r, row in enumerate(t.extract())
                     for c, v in enumerate(row) if v and v.strip()]
            if (len(inside) >= 3 and len(cells) >= 4
                    and len({r for r, _ in cells}) > 1
                    and len({c for _, c in cells}) > 1
                    and not all(s["size"] > 1.2 * self.body_size
                                for l in inside for s in l["spans"])):
                found += 1
        return found

    # ---- one page ----

    def page(self, pno) -> TextPage:
        page, body = self.doc[pno], self.body(pno)
        md, repairs = self._markdown(body)
        reasons, usable = [], True
        plain = re.sub(r"[#*\s]", "", md)
        bad = garble_reason(md)
        if len(plain) < MIN_CHARS:
            reasons.append("little or no text")
            usable = len(plain) > 0
        if bad:
            reasons.append(bad)
            usable = False
        n = len(page.get_images())
        if n:
            reasons.append(f"{n} picture(s)")
        n = self._tables(pno)
        if n:
            reasons.append(f"{n} table(s)")
        rows = self._rows(body)
        n = sum(any(b["x0"] - a["x1"] > COLUMN_GAP
                    for a, b in zip(r["inked"], r["inked"][1:])) for r in rows)
        if n >= COLUMN_ROWS:
            reasons.append(f"columns ({n} lines)")
        own = self._own_drawings(pno)
        if any(self._is_fraction(d, body) for d in own):
            reasons.append("formula")
        if len(own) >= DRAWING_SHAPES:
            reasons.append(f"drawing ({len(own)} shapes)")
        rotate = self._rotation(pno)
        if rotate:
            reasons.append("sideways page")
            usable = False
        return TextPage(pno, md, "vision" if reasons else "text", reasons,
                        dict(repairs), usable, rotate, self._cells(rows))

    @staticmethod
    def _cells(rows):
        """Text for comparing: fragments far apart on a line go on their own
        lines, so a table row isn't mistaken for a sentence."""
        out, last = "", None
        for r in rows:
            for l in r["inked"]:
                if last is not None:
                    apart = last["ends"] or l is r["inked"][0] and len(r["inked"]) > 1
                    gap = l["x0"] - last["x1"] if last["row"] is r else 0
                    out += "\n" if apart or gap > 12 else ""
                out += l["text"].replace("\r", "\n")
                last = {"row": r, "x1": l["x1"], "ends": "\r" in l["text"]}
        return repair(out)[0]

    def _rotation(self, pno):
        """Clockwise turn that makes a sideways page upright, else 0."""
        chars = Counter()
        for l in self._lines[pno]:
            if _key(l["text"]) not in self._furniture:
                chars[tuple(round(v) for v in l["dir"])] += len(l["text"].strip())
        if not chars:
            return 0
        top, n = chars.most_common(1)[0]
        if n < 0.5 * sum(chars.values()):
            return 0
        return {(0, -1): 90, (-1, 0): 180, (0, 1): 270}.get(top, 0)

    @staticmethod
    def _is_fraction(d, body):
        """A short rule with text stacked right above and below it. An
        underline has a full-width text line below it instead."""
        x0, y0, x1, y1 = d["rect"]
        if y1 - y0 > 2 or not 15 < x1 - x0 < 200:
            return False
        ink = [l for l in body if l["text"].strip()]
        above = any(abs(l["y1"] - y0) < 8 and x0 < l["x1"] <= x1 + 15
                    for l in ink)
        below = any(abs(l["y0"] - y0) < 8 and l["x0"] >= x0 - 30
                    and l["x1"] <= x1 + 15 for l in ink)
        return above and below

    def _own_drawings(self, pno):
        """Shapes that belong to this page, not to the book's page design."""
        h = self.doc[pno].rect.height
        return [d for k, d in self._drawings[pno].items()
                if k not in self._draw_furniture
                and 0.05 * h < (d["rect"][1] + d["rect"][3]) / 2 < 0.92 * h]

    # ---- markdown ----

    def _level(self, row):
        """Heading level from the type size, 0 = body text."""
        by_size = Counter()
        for l in row["inked"]:
            for s in l["spans"]:
                by_size[s["size"]] += len(s["text"].strip())
        # mostly body text = not a heading, whatever else is on the line
        if by_size.most_common(1)[0][0] < 1.2 * self.body_size:
            return 0
        ratio = max(z for z, n in by_size.items() if n) / self.body_size
        return 1 if ratio >= 1.55 else 2 if ratio >= 1.4 else 3 if ratio >= 1.2 else 0

    def _markdown(self, body):
        rows = self._rows(body)
        inked = [r for r in rows if r["inked"]]
        if not inked:
            return "", Counter()
        right = max(l["x1"] for r in inked for l in r["inked"])
        marks_ends = any(r["ends"] for r in rows)   # PDF records paragraph ends
        paras, cur = [], None                       # [level, [(bold, text)]]
        for r in rows:
            if not r["inked"]:
                if r["ends"]:
                    cur = None
                continue
            level = self._level(r)
            x0, x1 = r["inked"][0]["x0"], r["inked"][-1]["x1"]
            runs = []
            for i, l in enumerate(r["inked"]):
                if i and runs and not runs[-1][1].endswith((" ", "\t")):
                    runs.append((False, " "))
                for s in l["spans"]:
                    t = s["text"]
                    if s["flags"] & 1 and t.strip().isdigit():     # superscript
                        t = t.replace(t.strip(), f"$^{{{t.strip()}}}$")
                    runs.append((bool(s["flags"] & 16) and not level, t))
            if cur is None or level != cur["level"] or (
                    not level and not marks_ends and x0 > cur["x0"] + 15):
                cur = {"level": level, "runs": [], "x0": x0}
                paras.append(cur)
            cur["runs"] += runs
            cur["x0"] = x0
            # a line that stops well short of the margin was broken on purpose
            if r["ends"] or (not level and x1 < right - 0.2 * (right - 57)):
                cur = None
        text, total = [], Counter()
        for p in paras:
            line, done = repair(self._join(p["runs"]))
            total += done
            line = re.sub(r"\s+", " ", line).strip()
            if line:
                text.append("#" * p["level"] + " " * bool(p["level"]) + line)
        return "\n\n".join(text), total

    @staticmethod
    def _join(runs):
        """Merge runs, wrapping bold ones in ** with the spaces outside."""
        merged = []
        for bold, t in runs:
            if merged and (merged[-1][0] == bold or not t.strip()):
                merged[-1][1] += t
            else:
                merged.append([bold, t])
        out = ""
        for bold, t in merged:
            core = t.strip()
            if bold and core:
                t = t.replace(core, f"**{core}**", 1)
            out += t
        return out
