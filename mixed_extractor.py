"""
Mixed-mode extractor: the PDF's own text where it is clean, vision AI only for
pages with tables, pictures, columns, formulas or damaged text.

    python mixed_extractor.py book.pdf --out ./out --page-offset 4
        FREE. Builds the text pages, lists the vision pages and their cost.
    python mixed_extractor.py book.pdf --out ./out --page-offset 4 --run
        PAID. Sends the vision pages to the model, then builds everything.
    ... --run --batch [--no-wait]     half price, asynchronous (Anthropic)

Each paid answer is saved in <out>/vision/ and reused, so a rerun never pays
twice for a page. Where a page has both versions they are compared, and every
difference becomes a review flag in document.json and review.md.
Afterwards: python check_import.py book.pdf ./out
"""
from __future__ import annotations
import argparse, datetime, hashlib, json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import fitz  # PyMuPDF
import common, estimate_cost, extractor, providers, quality
from page_compare import compare
from text_layer import Book

MAX_FLAGS = 12          # per page; review.md always has the full list

PROMPT_EXTRA = """
- Copy numbers, units, doses and symbols exactly as printed. Keep the book's own
  spelling, even where it looks like a typo. Never correct, complete or guess.
- Repeat the text of a merged table cell in every row it covers."""


def page_prompt(page) -> str:
    """The shared prompt, plus where this page's pictures are, so that
    [FIGURE n] always describes the file pageNNNN_fign."""
    figs = common.figure_order(page)
    text = common.PROMPT + PROMPT_EXTRA
    if figs:
        w, h = page.rect.width, page.rect.height
        spots = "; ".join(
            f"{i}: {round(100 * (r.x0 + r.x1) / 2 / w)}% across, "
            f"{round(100 * (r.y0 + r.y1) / 2 / h)}% down" if r else f"{i}"
            for i, (_, r) in enumerate(figs, 1))
        text += (f"\n- This page has exactly {len(figs)} embedded picture(s), centred at: "
                 f"{spots}. Write exactly one [FIGURE n: ...] line for each, using "
                 f"these numbers. Text printed as part of a picture belongs in its "
                 f"description, not in the body.")
    return text


def render(doc, pno, dpi, rotate) -> str:
    page = doc[pno]
    if not rotate:
        return common.render_page_b64(doc, pno, dpi)
    before = page.rotation
    page.set_rotation((before + rotate) % 360)
    try:
        return common.render_page_b64(doc, pno, dpi)
    finally:
        page.set_rotation(before)


def tidy(md: str) -> str:
    """Keep to the Markdown the exam app shows: it has no underline or italics."""
    md = re.sub(r"</?u>", "", md)
    md = re.sub(r"<!--\s*-->", "", md)
    # a run-in heading written twice: as a heading and as the bold opening words
    md = re.sub(r"^#+ +(.+?) *\n+(?=\*\*\1\*\*)", "", md, flags=re.M)
    md = re.sub(r"<sup>\s*([^<]{1,8}?)\s*</sup>", r"$^{\1}$", md)
    return re.sub(r"(?<![*\\])\*(?![\s*])([^*\n]+?)(?<!\s)\*(?!\*)", r"\1", md).strip()


# ---------- saved vision answers ----------

class VisionStore:
    """One JSON file per paid answer. Refuses to mix models, DPI or PDFs."""
    def __init__(self, out_dir: Path, pdf_sha: str, model: str, dpi: int):
        self.dir = out_dir / "vision"
        self.stamp = {"pdf_sha256": pdf_sha, "model": model, "dpi": dpi}

    def _path(self, pno):
        return self.dir / f"page_{pno:04d}.json"

    def get(self, pno):
        if not self._path(pno).exists():
            return None
        rec = json.loads(self._path(pno).read_text(encoding="utf-8"))
        wrong = {k: rec.get(k) for k, v in self.stamp.items() if rec.get(k) != v}
        if wrong:
            raise SystemExit(f"{self._path(pno)} was made with {wrong}, not "
                             f"{self.stamp}. Use another --out for a different run.")
        return rec

    def put(self, pno, markdown, provider, usage):
        self.dir.mkdir(exist_ok=True)
        rec = {**self.stamp, "provider": provider, "markdown": markdown,
               "input_tokens": usage[0], "output_tokens": usage[1],
               "created_at_utc": datetime.datetime.now(datetime.timezone.utc)
               .isoformat(timespec="seconds")}
        tmp = self._path(pno).with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self._path(pno))


def call_pages(doc, todo, plan, args, store):
    """Live calls. Rendering stays on this thread; returns failed pages."""
    failed = {}

    def work(pno, img, prompt):
        providers.last_usage()
        md, _, err = extractor.vision_with_retry(img, args.provider, pno,
                                                 args.model, prompt)
        return pno, md, err, providers.last_usage() or (0, 0)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        step = args.workers * 2                       # bounds rendered images
        for i in range(0, len(todo), step):
            jobs = [pool.submit(work, p, render(doc, p, args.dpi, plan[p].rotate),
                                page_prompt(doc[p])) for p in todo[i:i + step]]
            for job in as_completed(jobs):
                pno, md, err, usage = job.result()
                if md is None:
                    failed[pno] = err
                else:
                    store.put(pno, md, args.provider, usage)
                print(f"  {common.page_label(pno, args.page_offset)}: "
                      f"{'FAILED ' + str(err) if md is None else 'ok'}")
    return failed


def batch_pages(doc, todo, book, args, store, out_dir, client=None):
    """Anthropic Message Batches (half price). Returns failed pages, or None
    if the batch is still running (--no-wait)."""
    import batch_extractor as be
    if client is None:
        from anthropic import Anthropic
        client = Anthropic()
    be.EFFORT = args.effort or None
    state_path = out_dir / "batch.json"
    pdf = Path(args.pdf)
    if state_path.exists():
        state = be._load_state(state_path)
        if not be._check_resume_matches(state, state["pages"], args.dpi,
                                        args.model, pdf):
            sys.exit(1)
        print(f"Resuming batch {state['batch_ids']}; nothing is resubmitted.")
    else:
        state = {"batch_ids": [], "submitted_pages": [], "pages": todo,
                 "model": args.model, "dpi": args.dpi, "n_pages": len(doc),
                 "pdf_name": pdf.name, "pdf_size": pdf.stat().st_size,
                 "submitted_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    be.PROMPTS = {p: page_prompt(doc[p]) for p in state["pages"]}
    turned = {p: r for p in state["pages"] if (r := book.page(p).rotate)}
    for p, r in turned.items():             # sideways pages render upright
        doc[p].set_rotation(r)
    state = be.submit_batch(client, doc, state["pages"], args.dpi, args.model,
                            state, state_path)
    for p in turned:
        doc[p].set_rotation(0)
    if args.no_wait:
        print("\nSubmitted. Rerun the same command later to collect the results.")
        return None
    be.poll_until_ended(client, state["batch_ids"])
    fig_dir = out_dir / "figures"
    fig_dir.mkdir(exist_ok=True)
    pages, *bad = be.collect_results(client, state["batch_ids"], doc, fig_dir)
    for pno, rec in pages.items():
        md = rec["markdown"].split("\n\n<!-- figure_file:")[0]
        store.put(pno, md, args.provider, be.USAGE.get(pno, (0, 0)))
    # every answer is saved, so a rerun may submit a new batch for the rest
    state_path.rename(out_dir / f"batch_done_{int(time.time())}.json")
    names = ("errored", "expired", "truncated", "empty")
    return {p: name for name, group in zip(names, bad) for p in group}


# ---------- building the result ----------

def build_page(doc, pno, tp, vision, fig_dir, sha):
    """One output record, plus the full list of findings, or (None, [])
    if the page still waits for vision."""
    if tp.route == "vision" and vision is None:
        return None, []
    use_text = tp.route == "text"
    md = tp.markdown if use_text else tidy(vision["markdown"]) or "(หน้าว่าง)"
    flags, findings = [], []
    if vision and tp.usable:
        findings = compare(tp.cells, vision["markdown"])
        flags += [f.label() for f in findings]
    elif vision:
        flags.append("ตรวจกับภาพหน้าจริง: ข้อความใน PDF ใช้เทียบไม่ได้ อ่านด้วย AI อย่างเดียว")
    flags += [f"ตรวจ: {f}" for f in quality.page_flags(md)]
    saved = common.save_figures(doc, pno, fig_dir)
    n_figs = md.count("[FIGURE")
    if n_figs != len(saved):
        flags.append(f"ตรวจรูปภาพ: คำบรรยาย {n_figs} รูป แต่ไฟล์รูป {len(saved)} ไฟล์")
    if saved:
        md += "\n\n" + "\n".join(f"<!-- figure_file: {p.name} -->" for p in saved)
    if len(flags) > MAX_FLAGS:
        more = len(flags) - MAX_FLAGS + 1
        flags = flags[:MAX_FLAGS - 1] + [f"ตรวจเพิ่ม: ยังมีอีก {more} จุด ดู review.md"]
    source = "pdf-text-layer" if use_text else "page-image"
    return {
        "markdown": md, "n_figures": n_figs, "quality_flags": flags,
        "extractor": "mixed_extractor",
        "model": None if use_text else vision["model"],
        "transcription_provenance": {
            "provider": "pdf" if use_text else vision["provider"],
            "model": source if use_text else vision["model"],
            "source": source, "source_pdf_sha256": sha,
            "created_at_utc": None if use_text else vision["created_at_utc"],
            "status": "compared" if vision and tp.usable else "single_source",
        },
    }, findings


def write_review(path, rows, offset):
    lines = ["# Pages to review", ""]
    flagged = [r for r in rows if r[2]["quality_flags"]]
    lines += [f"{len(flagged)} of {len(rows)} pages have flags.", ""]
    for pno, tp, rec, findings in flagged:
        lines.append(f"## {common.page_label(pno, offset)}")
        lines.append(f"Source: {rec['transcription_provenance']['source']}"
                     + (f" ({', '.join(tp.reasons)})" if tp.reasons else ""))
        labels = [f.label() for f in findings]
        labels += [f for f in rec["quality_flags"] if f not in labels]
        lines += [f"- {l}" for l in labels] + [""]
    path.write_text("\n".join(lines), encoding="utf-8")


def cost(model, provider, tokens, batch):
    price = providers.PRICING.get(provider, {}).get(model)
    if not price:
        return None
    usd = (tokens[0] * price[0] + tokens[1] * price[1]) / 1e6
    return usd * (providers.BATCH_MULTIPLIER[provider] if batch else 1)


def estimate(doc, pages, args):
    """(low, high) US$ for the pages, or None if the model has no price."""
    tin = tout = 0
    for p in pages:
        r = doc[p].rect
        tin += estimate_cost.image_tokens(args.model, int(r.width * args.dpi / 72),
                                          int(r.height * args.dpi / 72))
        tin += len(page_prompt(doc[p])) / 3.5
        tout += estimate_cost.output_factor(args.model)
    if cost(args.model, args.provider, (0, 0), False) is None:
        return None
    return tuple(cost(args.model, args.provider, (tin, tout * o), args.batch)
                 for o in (750, 1500))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdf")
    ap.add_argument("--out", default="./out_mixed")
    ap.add_argument("--run", action="store_true",
                    help="make the PAID vision calls (default: free plan only)")
    ap.add_argument("--dpi", type=int, default=150)
    ap.add_argument("--provider", default="anthropic",
                    choices=["anthropic", "openai", "gemini"])
    ap.add_argument("--model", default="", help="default: see models.py")
    ap.add_argument("--effort", default="", choices=["", "low", "medium", "high"])
    ap.add_argument("--pages", default="",
                    help="only these pdf_index pages (0-based), e.g. '9,20-30'")
    ap.add_argument("--vision-all", action="store_true",
                    help="also read clean text pages with vision, to compare them")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--batch", action="store_true",
                    help="half price via Anthropic Message Batches")
    ap.add_argument("--no-wait", action="store_true",
                    help="with --batch: submit and exit; rerun to collect")
    common.add_meta_args(ap)
    args = ap.parse_args(argv)
    if args.batch and args.provider != "anthropic":
        ap.error("--batch is Anthropic only here")
    args.model = args.model or providers.DEFAULT_MODELS[args.provider]
    if args.effort:
        os.environ["EXTRACTOR_EFFORT"] = args.effort

    out_dir = Path(args.out)
    fig_dir = out_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(Path(args.pdf).read_bytes()).hexdigest()
    with fitz.open(args.pdf) as doc:
        pages = common.resolve_pages(args.pages, args.printed, args.page_offset, len(doc))
        print("Reading the PDF's own text...")
        book = Book(doc)
        plan = {p: book.page(p) for p in pages}
        store = VisionStore(out_dir, sha, args.model, args.dpi)
        want = [p for p in pages if args.vision_all or plan[p].route == "vision"]
        todo = [p for p in want if store.get(p) is None]
        n_text = sum(plan[p].route == "text" for p in pages)
        print(f"{len(pages)} pages: {n_text} use the PDF text, "
              f"{len(pages) - n_text} need vision.")
        for p in pages:
            if plan[p].route == "vision":
                print(f"  vision  {common.page_label(p, args.page_offset)}: "
                      f"{', '.join(plan[p].reasons)}")
            if plan[p].repairs:
                print(f"  repair  {common.page_label(p, args.page_offset)}: {plan[p].repairs}")
        est = estimate(doc, todo, args)
        print(f"Vision pages still to pay for: {len(todo)} with {args.model}"
              f"{' (batch)' if args.batch else ''}, about "
              + (f"${est[0]:.2f}–${est[1]:.2f}" if est else "unknown cost (no price)"))

        failed = {}
        if todo and args.run:
            failed = (batch_pages(doc, todo, book, args, store, out_dir) if args.batch
                      else call_pages(doc, todo, plan, args, store))
            if failed is None:
                return 0
        elif todo:
            print("Nothing was sent. Add --run to make the paid calls.")

        for old in fig_dir.glob("page????_fig*"):     # rebuilt below
            old.unlink()
        records, rows, used = {}, [], [0, 0]
        for p in pages:
            vision = store.get(p)
            if vision:
                used[0] += vision["input_tokens"]
                used[1] += vision["output_tokens"]
            rec, findings = build_page(doc, p, plan[p], vision, fig_dir, sha)
            if rec:
                records[p] = rec
                rows.append((p, plan[p], rec, findings))
        any_vision = any(r["model"] for r in records.values())
        meta = common.build_doc_meta(
            args, f"pdf-text + {args.model}" if any_vision else "pdf-text")
        meta["source_sha256"] = sha
        common.assemble_from_pages(records, out_dir, len(doc), meta)
    write_review(out_dir / "review.md", rows, args.page_offset)
    print(f"Flagged for review: {sum(bool(r[2]['quality_flags']) for r in rows)} "
          f"pages (see {out_dir / 'review.md'})")
    if any(used):
        usd = cost(args.model, args.provider, used, args.batch)
        print(f"Tokens used so far: {used[0]:,} in, {used[1]:,} out"
              + (f" = ${usd:.2f}" if usd is not None else ""))
    for p, err in sorted(failed.items()):
        print(f"FAILED {common.page_label(p, args.page_offset)}: {err}")
    if failed:
        print("Rerun the same command to retry only the failed pages.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    common.load_env()
    sys.exit(main())
