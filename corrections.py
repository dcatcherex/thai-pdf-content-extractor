"""
corrections.py — text fixed by a person, kept apart from the extractor's text.

<output>/corrections.json holds each corrected page plus the extractor's own
version of it, and the pages a person has checked against the PDF. A check holds
only while the page's text stays the same. common.assemble_from_pages() calls apply(), so every extractor
puts the corrections back whenever it rebuilds an output folder. The person's
text always wins; if a rerun reads the page differently, the page is flagged.

Saving and undoing is done by output_review.py.
"""
from __future__ import annotations
import json, re, time
from pathlib import Path

import quality

NAME = "corrections.json"
STALE = "ตรวจ: การถอดความรอบใหม่ได้ข้อความต่างจากเดิม หน้านี้ยังใช้ข้อความที่แก้ด้วยมือ"
_TAIL = re.compile(r"(?:\s*<!--\s*figure_file:[^>]*-->)+\s*\Z")


def split_figures(md: str) -> tuple[str, str]:
    """(text, picture-file comments at the end). People edit only the text."""
    m = _TAIL.search(md)
    return (md[:m.start()], md[m.start():]) if m else (md, "")


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def read(out_dir: Path) -> dict:
    """{"source": {...}, "pages": {"12": entry}, "undone": {"12": entry},
    "checked": {"12": check}}"""
    path = out_dir / NAME
    if not path.exists():
        return {"source": None, "pages": {}, "undone": {}, "checked": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"source": data["source"], "pages": data["pages"],
                "undone": data.get("undone", {}), "checked": data.get("checked", {})}
    except (ValueError, KeyError, TypeError) as e:
        # never carry on without them: that would drop someone's work silently
        raise ValueError(f"{path} is damaged. Repair it, or move it away to "
                         "build the output without corrections.") from e


def write(out_dir: Path, data: dict) -> None:
    write_atomic(out_dir / NAME, json.dumps(data, ensure_ascii=False, indent=2))


def source_of(meta: dict) -> dict:
    return {"file": meta.get("source_file"), "sha256": meta.get("source_sha256")}


def same_source(a: dict | None, b: dict) -> bool:
    if a is None:
        return True
    if a["sha256"] and b["sha256"]:
        return a["sha256"] == b["sha256"]
    return a["file"] == b["file"]


def same_text(a: dict, b: dict) -> bool:
    """Same words from the extractor (picture-file names may differ)."""
    return (split_figures(a["markdown"])[0].strip()
            == split_figures(b["markdown"])[0].strip())


def original(rec: dict) -> dict:
    return {"markdown": rec.get("markdown") or "", "n_figures": rec.get("n_figures") or 0,
            "quality_flags": rec.get("quality_flags")}


def apply(out_dir: Path, pages: dict, meta: dict) -> dict:
    """`pages` as the extractor read them -> pages with corrections put in."""
    data = read(out_dir)
    if not data["pages"] and not data["checked"]:
        return pages
    if not same_source(data["source"], source_of(meta)):
        print(f"WARNING: {out_dir / NAME} belongs to another PDF; not applied")
        return pages
    pages, dirty = dict(pages), False
    for key, fix in data["pages"].items():
        rec = pages.get(int(key))
        if rec is None:                      # page not extracted in this run
            continue
        now = original(rec)
        if now != fix["original"]:
            if not same_text(now, fix["original"]):
                fix["stale"] = True
            fix["original"], dirty = now, True
        md = fix["markdown"] + split_figures(now["markdown"])[1]
        flags = [] if fix["resolved"] else now["quality_flags"]
        if fix.get("stale"):
            flags = [STALE] + (now["quality_flags"] if now["quality_flags"] is not None
                               else quality.page_flags(md))
        pages[int(key)] = {**rec, "markdown": md, "n_figures": md.count("[FIGURE"),
                           "quality_flags": flags, "corrected": True}
        if fix["resolved"] and not fix.get("stale"):
            pages[int(key)]["checked"] = True
    for key, check in data["checked"].items():
        rec = pages.get(int(key))
        if rec is None or key in data["pages"] or not check["active"]:
            continue
        now = original(rec)
        if not same_text(now, check["original"]):
            continue                         # read differently now: check again
        if now != check["original"]:
            check["original"], dirty = now, True
        pages[int(key)] = {**rec, "quality_flags": [], "checked": True}
    if dirty:
        write(out_dir, data)
    return pages


def check(rec: dict) -> dict:
    return {"active": True, "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "original": original(rec)}


def entry(text: str, resolved: bool, rec: dict) -> dict:
    return {"markdown": text, "resolved": resolved, "stale": False,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"), "original": original(rec)}
