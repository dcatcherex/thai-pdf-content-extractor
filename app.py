"""
app.py — web interface for staff (Thai UI).

Run:   streamlit run app.py         (or double-click start_app.bat on Windows)
Then open the address it prints (http://localhost:8501).

API keys come from .env on the machine running this app; staff never see them.
"""
from __future__ import annotations
import re

import fitz  # PyMuPDF
import streamlit as st

import common
import finding_view
import jobs
import offset_detect
import output_review

common.load_env()
st.set_page_config(page_title="แปลง PDF ภาษาไทย", layout="wide")

STATUS_TH = {
    "queued": "รอเริ่ม", "running": "กำลังทำงาน", "submitting": "กำลังส่งงาน",
    "submitted": "ส่งแล้ว รอผล (ภายใน 24 ชม.)", "done": "เสร็จสมบูรณ์",
    "incomplete": "เสร็จบางส่วน", "stopped": "หยุดไว้", "failed": "เกิดข้อผิดพลาด",
}
MODE_NOW, MODE_BATCH = "now", "batch"


def status_th(job):
    return STATUS_TH.get(jobs.effective_status(job), job["status"])


# ---------------- sidebar ----------------

if "goto" in st.session_state:          # set by buttons; must happen before the radio
    st.session_state["nav"] = st.session_state.pop("goto")

with st.sidebar:
    st.title("แปลง PDF ภาษาไทย")
    st.caption("แปลงเอกสาร PDF ภาษาไทย (รวมตารางและภาพ) เป็นข้อความพร้อมใช้งานกับ AI")
    page = st.radio("เมนู", ["งานใหม่", "งานทั้งหมด", "ตรวจผลลัพธ์", "ตั้งค่า"],
                    key="nav", label_visibility="collapsed")
    st.divider()
    for prov, label in (("anthropic", "Claude"), ("gemini", "Gemini"),
                        ("openai", "OpenAI")):
        st.write(("🟢 " if jobs.has_key(prov) else "⚪ ") + label)
    st.caption("🟢 = ตั้งค่าคีย์แล้ว (ผู้ดูแลระบบตั้งค่าในไฟล์ .env)")

settings = jobs.load_settings()


# ---------------- new job ----------------

def new_job_page():
    st.header("สร้างงานใหม่")

    up = st.file_uploader("1. เลือกไฟล์ PDF", type=["pdf"])
    if not up:
        st.info("เริ่มจากเลือกไฟล์ PDF ที่ต้องการแปลง")
        return
    pdf_bytes = up.getvalue()
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    n = len(doc)
    st.success(f"ไฟล์ **{up.name}** มีทั้งหมด {n} หน้า")

    st.subheader("2. ข้อมูลเอกสาร")
    c1, c2 = st.columns(2)
    title = c1.text_input("ชื่อเอกสาร", placeholder="เช่น คู่มือผู้ดำเนินการ...")
    publisher = c2.text_input("หน่วยงานผู้จัดพิมพ์", placeholder="เช่น กรมสนับสนุนบริการสุขภาพ")

    st.subheader("3. ระดับคุณภาพ")
    options = [k for k in jobs.PRESETS]
    preset = st.radio(
        "ระดับคุณภาพ", options, index=1, label_visibility="collapsed",
        format_func=lambda k: f"{jobs.PRESETS[k]['label']} — {jobs.PRESETS[k]['desc']}"
                              + ("" if jobs.has_key(jobs.PRESETS[k]["provider"])
                                 else "  (ยังไม่ได้ตั้งค่าคีย์)"))
    p = jobs.PRESETS[preset]

    st.subheader("4. เลขหน้า")
    st.caption("เลขที่พิมพ์ในเอกสารมักไม่ตรงกับลำดับหน้าในไฟล์ (เพราะมีปก คำนำ สารบัญ) "
               "ระบบหาความต่างนี้ให้อัตโนมัติ เพื่อให้อ้างอิง \"หน้า 96\" ได้ถูกต้อง")
    no_numbers = st.checkbox("เอกสารนี้ไม่มีเลขหน้าพิมพ์")
    key = f"offset::{up.name}::{n}"
    offset = None
    if not no_numbers:
        if st.button("ตรวจหาเลขหน้าอัตโนมัติ", disabled=not jobs.has_key(p["provider"])):
            with st.spinner("กำลังอ่านเลขหน้าจากตัวอย่าง 5 หน้า..."):
                st.session_state[key] = offset_detect.detect_offset(
                    doc, p["provider"], p["model"])
        det = st.session_state.get(key)
        if det:
            if det["offset"] is None:
                st.warning("อ่านเลขหน้าไม่ได้ กรุณากรอกเอง: ดูหน้าใดก็ได้ในโปรแกรมอ่าน PDF "
                           "แล้วคำนวณ (ลำดับหน้าในโปรแกรม − 1) − เลขที่พิมพ์")
            else:
                good = "✅" if det["confident"] else "⚠️ ไม่แน่ใจ ตรวจสอบอีกครั้ง —"
                st.write(f"{good} พบ {det['agree']}/{len(det['readings'])} หน้าที่สอดคล้องกัน")
        default = (det or {}).get("offset") or 0
        offset = st.number_input(
            "ค่าชดเชยเลขหน้า (page offset)", value=int(default), step=1,
            help="= ลำดับหน้าในไฟล์ (เริ่มนับ 0) − เลขที่พิมพ์บนหน้า")
        with st.expander("ตรวจสอบด้วยตาเอง"):
            printed = st.number_input("ดูหน้าที่พิมพ์เลข", min_value=1,
                                      value=max(1, min(n - offset, n // 2) if n > offset else 1))
            idx = printed + offset
            if 0 <= idx < n:
                st.image(doc[idx].get_pixmap(dpi=70).tobytes("png"),
                         caption=f"ลำดับในไฟล์ {idx + 1} — ควรเห็นเลข {printed} ที่ท้ายหรือหัวกระดาษ",
                         width=360)
            else:
                st.caption("หน้านี้อยู่นอกไฟล์")

    st.subheader("5. เลือกหน้า")
    scope = st.radio("หน้า", ["ทั้งเล่ม", "เฉพาะบางหน้า"], horizontal=True,
                     label_visibility="collapsed")
    try:
        if scope == "ทั้งเล่ม":
            pages = list(range(n))
        elif no_numbers:
            spec = st.text_input("ลำดับหน้าในไฟล์ (เริ่มที่ 1) เช่น 5, 10-20")
            pages = [p0 - 1 for p0 in common.parse_page_list(spec)] if spec else []
            pages = common._check_range(pages, n)
        else:
            spec = st.text_input("เลขหน้าที่พิมพ์ในเอกสาร เช่น 96 หรือ 96, 120-150")
            pages = common.resolve_pages("", spec, offset, n) if spec else []
    except (SystemExit, ValueError) as e:
        st.error(f"เลขหน้าไม่ถูกต้อง: {e}")
        pages = []
    if pages:
        st.caption(f"จะประมวลผล {len(pages)} หน้า")

    st.subheader("6. วิธีประมวลผล")
    modes = [MODE_NOW] + ([MODE_BATCH] if p["batch_ok"] else [])
    mode = st.radio("วิธี", modes, horizontal=True, label_visibility="collapsed",
                    format_func=lambda m: "เริ่มทันที (ดูความคืบหน้าได้)" if m == MODE_NOW
                    else "แบบประหยัด ลด 50% (ได้ผลภายใน 24 ชม.)")

    est = jobs.estimate_thb(doc, pages, settings["dpi"], preset, mode == MODE_BATCH,
                            settings) if pages else None
    over = bool(est and est[1] > settings["budget_limit_thb"])
    if est:
        st.metric("ค่าใช้จ่ายโดยประมาณ", f"{est[0]:,.0f} – {est[1]:,.0f} บาท")
        if over:
            st.error(f"เกินวงเงินต่องาน ({settings['budget_limit_thb']:,.0f} บาท) "
                     "ลดจำนวนหน้า เลือกระดับที่ถูกกว่า หรือติดต่อผู้ดูแลระบบ")

    ready = bool(pages) and jobs.has_key(p["provider"]) and not over
    if st.button("เริ่มแปลงเอกสาร", type="primary", disabled=not ready):
        job = jobs.create_job(pdf_bytes, up.name, title=title, publisher=publisher,
                              preset=preset, mode=mode, pages=pages,
                              offset=None if no_numbers else int(offset),
                              dpi=settings["dpi"], estimate_thb=est)
        if mode == MODE_NOW:
            jobs.start(job["id"], settings["workers"])
        else:
            jobs.submit_batch(job["id"])
        st.session_state["open_job"] = job["id"]
        st.session_state["goto"] = "งานทั้งหมด"
        st.rerun()


# ---------------- job list / detail ----------------

def jobs_page():
    all_jobs = jobs.list_jobs()
    if not all_jobs:
        st.info("ยังไม่มีงาน เริ่มจากเมนู \"งานใหม่\"")
        return
    ids = [j["id"] for j in all_jobs]
    current = st.session_state.get("open_job")
    idx = ids.index(current) if current in ids else 0
    labels = {j["id"]: f"{j['title'] or j['filename']} — {status_th(j)} ({j['created'][:16]})"
              for j in all_jobs}
    job_id = st.selectbox("เลือกงาน", ids, index=idx, format_func=labels.get)
    st.session_state["open_job"] = job_id
    job_detail(job_id)


@st.fragment(run_every="4s")
def live_progress(job_id):
    job = jobs.load_job(job_id)
    c = jobs.progress(job)
    status = jobs.effective_status(job)
    st.write(f"**สถานะ:** {STATUS_TH.get(status, status)}")
    total = max(1, c["total"])
    st.progress((c["done"] + c["failed"]) / total,
                text=f"สำเร็จ {c['done']} · ไม่สำเร็จ {c['failed']} · เหลือ {c['pending']} "
                     f"จาก {c['total']} หน้า")
    if job.get("error"):
        st.error(job["error"])
    if status not in ("running", "submitting"):
        st.rerun()        # refresh the whole page once, to show results


def job_detail(job_id):
    job = jobs.load_job(job_id)
    p = jobs.PRESETS.get(job["preset"], {})
    status = jobs.effective_status(job)
    st.subheader(job["title"] or job["filename"])
    st.caption(f"{job['filename']} · {p.get('label', job['model'])} · "
               f"{'เริ่มทันที' if job['mode'] == MODE_NOW else 'แบบประหยัด (batch)'} · "
               f"{len(job['pages'])} หน้า"
               + (f" · ประมาณ {job['estimate_thb'][0]:,.0f}–{job['estimate_thb'][1]:,.0f} บาท"
                  if job.get("estimate_thb") else ""))

    if status in ("running", "submitting"):
        live_progress(job_id)
        if status == "running" and st.button("หยุดชั่วคราว"):
            jobs.stop(job_id)
            st.toast("กำลังหยุดหลังหน้าที่กำลังทำอยู่เสร็จ")
        return

    c = jobs.progress(job)
    st.write(f"**สถานะ:** {STATUS_TH.get(status, status)}")
    st.progress((c["done"] + c["failed"]) / max(1, c["total"]),
                text=f"สำเร็จ {c['done']} · ไม่สำเร็จ {c['failed']} · เหลือ {c['pending']} "
                     f"จาก {c['total']} หน้า")
    if job.get("error"):
        st.error(job["error"])

    b1, b2, _ = st.columns([1, 1, 3])
    if status == "submitted":
        if b1.button("ตรวจสอบผล", type="primary"):
            try:
                st.toast(jobs.check_batch(job_id))
            except Exception as e:
                st.error(f"ตรวจสอบไม่สำเร็จ: {e}")
            st.rerun()
    elif job["mode"] == MODE_NOW and (c["pending"] or c["failed"]):
        if b1.button("ทำต่อ / ลองหน้าที่ไม่สำเร็จอีกครั้ง", type="primary"):
            jobs.start(job_id, settings["workers"])
            st.rerun()
    elif status == "failed" and job["mode"] == MODE_BATCH:
        if b1.button("ส่งงานอีกครั้ง", type="primary"):
            jobs.submit_batch(job_id)
            st.rerun()

    z = jobs.output_zip(job)
    if z:
        b2.download_button("ดาวน์โหลดผลลัพธ์ (.zip)", z,
                           file_name=f"{job['id']}.zip", mime="application/zip")

    if c["done"] or c["failed"]:
        review(job)


def review(job):
    st.divider()
    st.subheader("ตรวจทาน")
    flags = jobs.flagged_pages(job)
    offset = job["page_offset"]
    label = lambda pno: (f"หน้า {pno - offset}" if offset is not None and pno - offset >= 1
                         else f"ลำดับ {pno + 1}")
    if flags:
        st.warning(f"มี {len(flags)} หน้าที่ควรตรวจ (ระบบตรวจพบอัตโนมัติ)")
    else:
        st.success("ไม่พบหน้าที่น่าสงสัย ลองสุ่มตรวจสัก 2–3 หน้า")

    only_flagged = st.toggle("แสดงเฉพาะหน้าที่ควรตรวจ", value=bool(flags))
    choices = sorted(flags) if only_flagged and flags else sorted(job["pages"])
    pno = st.selectbox(
        "เลือกหน้า", choices,
        format_func=lambda x: label(x) + (" ⚠️ " + " / ".join(flags[x]) if x in flags else ""))

    rows = jobs.page_rows(job)
    row = rows.get(pno, {})
    left, right = st.columns(2)
    left.image(jobs.page_png(job, pno), caption=f"{label(pno)} (ลำดับในไฟล์ {pno + 1})",
               width="stretch")
    with right:
        if pno in flags:
            for f in flags[pno]:
                st.warning(f)
        text = st.text_area("ข้อความที่ถอดได้ (แก้ไขได้)", row.get("markdown") or "",
                            height=520, key=f"edit-{job['id']}-{pno}")
        c1, c2 = st.columns(2)
        if c1.button("บันทึกการแก้ไข", key=f"save-{pno}"):
            jobs.save_edit(job["id"], pno, text)
            st.toast("บันทึกแล้ว และอัปเดตไฟล์ผลลัพธ์")
            st.rerun()
        stronger = [k for k in jobs.PRESETS if k != job["preset"]
                    and jobs.has_key(jobs.PRESETS[k]["provider"])]
        if stronger:
            k = c2.selectbox("อ่านหน้านี้ใหม่ด้วย", stronger,
                             format_func=lambda k: jobs.PRESETS[k]["label"],
                             key=f"redo-model-{pno}")
            if c2.button("อ่านใหม่", key=f"redo-{pno}"):
                with st.spinner("กำลังอ่านหน้านี้ใหม่..."):
                    ok = jobs.redo_page(job["id"], pno, k)
                (st.toast if ok else st.error)(
                    "อ่านใหม่เรียบร้อย" if ok else "อ่านใหม่ไม่สำเร็จ ข้อความเดิมยังอยู่")
                st.rerun()
        if pno in job.get("edited_pages", []):
            st.caption("หน้านี้แก้ไขด้วยมือแล้ว")


# ---------------- finished output folders ----------------

def outputs_page():
    st.header("ตรวจผลลัพธ์เทียบกับต้นฉบับ")
    outs = output_review.list_outputs()
    if not outs:
        st.info("ยังไม่มีโฟลเดอร์ผลลัพธ์")
        return
    out = st.selectbox("เลือกโฟลเดอร์ผลลัพธ์", outs, format_func=lambda d: d.name,
                       help="โฟลเดอร์ที่อยู่ที่อื่น ผู้ดูแลระบบเพิ่มได้ด้วยคำสั่ง "
                            "python output_review.py")
    try:
        data = output_review.load(out)
    except output_review.ReviewError as e:
        st.error(str(e))
        return
    meta = data["document"]
    pages = {p["pdf_index"]: p for p in data["pages"]}
    n_done = sum(bool(p.get("extracted")) for p in pages.values())
    st.caption(f"{meta.get('title') or meta.get('source_file') or out.name} · "
               f"ถอดความแล้ว {n_done} จาก {len(pages)} หน้า · {meta.get('model') or ''}")

    pdf = output_review.find_pdf(out, data) or uploaded_source(out, data)
    if pdf is None:
        return
    if not meta.get("source_sha256"):
        st.caption("ผลลัพธ์นี้ไม่มีข้อมูลยืนยันไฟล์ต้นฉบับ ตรวจได้เพียงว่าจำนวนหน้าตรงกัน")

    flags = output_review.flagged(data)
    n_checked = sum(bool(p.get("checked")) for p in pages.values())
    st.progress(n_checked / max(1, n_done),
                text=f"ตรวจแล้ว {n_checked} จาก {n_done} หน้า · ควรตรวจอีก {len(flags)} หน้า")
    only_flagged = st.toggle(f"แสดงเฉพาะหน้าที่ควรตรวจ ({len(flags)} หน้า)",
                             value=bool(flags), disabled=not flags, key=f"out-only-{out}")

    def label(pno):
        printed = pages[pno].get("printed_page")
        name = f"ลำดับ {pno + 1}" if printed is None else f"หน้า {printed} (ลำดับ {pno + 1})"
        if not pages[pno].get("extracted"):
            return name + " · ยังไม่ได้ถอดความ"
        return (name + (" ✅" if pages[pno].get("checked") else "")
                + (" ✏️ แก้แล้ว" if pages[pno].get("corrected") else "")
                + (f" ⚠️ {len(flags[pno])} จุด" if pno in flags else ""))

    pno = pick_page(out, sorted(flags) if only_flagged and flags else sorted(pages),
                    sorted(flags), label)
    rec = pages[pno]
    marks = output_review.findings(flags.get(pno, []))
    left, right = st.columns(2)
    left.image(output_review.page_png(pdf, pno, marks=marks), caption=f"ต้นฉบับ {label(pno)}",
               width="stretch")
    with right:
        if not rec.get("extracted"):
            st.info("หน้านี้ยังไม่ได้ถอดความ")
            return
        try:
            fix = output_review.correction(out, pno)
        except output_review.ReviewError as e:
            st.error(str(e))
            return
        show_flags(flags.get(pno, []), marks)
        check_button(out, pno, rec, sorted(pages), sorted(flags))
        formatted, editor, raw = st.tabs(["แบบจัดรูป", "แก้ไข", "ข้อความที่ระบบถอดได้"])
        with formatted, st.container(border=True):
            text = finding_view.mark_text(rec["markdown"], marks)
            text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
            st.markdown(text.replace("<br>", " ↵ "))     # raw HTML stays off
            for fig in output_review.figures(out, pno):
                st.image(str(fig), caption=fig.name, width=260)
        with editor:
            edit_page(out, pno, rec, fix)
        raw.code(fix["original"]["markdown"] if fix and rec.get("corrected")
                 else rec["markdown"], language=None, wrap_lines=True)


def pick_page(out, choices, flagged, label):
    """Page list with previous / next / next-flagged buttons."""
    ss, key = st.session_state, f"out-page-{out}"
    if f"out-goto-{out}" in ss:                    # set after a page is checked
        ss[key] = ss.pop(f"out-goto-{out}")
    now = ss.get(key, choices[0])
    if now not in choices:                         # it left the list: take the next one
        now = next((p for p in choices if p > now), choices[0])
    ss[key] = now

    def go(target):
        ss[key] = target
    at = choices.index(now)
    prev = choices[at - 1] if at else None
    nxt = choices[at + 1] if at + 1 < len(choices) else None
    warn = next_flagged(now, flagged)
    pno = st.selectbox("เลือกหน้า", choices, format_func=label, key=key)
    b1, b2, b3, _ = st.columns([1, 1, 2, 3])
    b1.button("◀ ก่อนหน้า", on_click=go, args=(prev,), disabled=prev is None,
              key=f"out-prev-{out}", width="stretch")
    b2.button("ถัดไป ▶", on_click=go, args=(nxt,), disabled=nxt is None,
              key=f"out-next-{out}", width="stretch")
    b3.button("⚠️ หน้าที่ควรตรวจถัดไป", on_click=go, args=(warn,), disabled=warn is None,
              key=f"out-warn-{out}", width="stretch")
    return pno


def next_flagged(pno, flagged):
    """The next flagged page, starting again from the front. None if no other."""
    others = [p for p in flagged if p != pno]
    return next((p for p in others if p > pno), others[0] if others else None)


def show_flags(flags, marks):
    """PDF-against-AI differences as a table, anything else as a warning."""
    names = {"number": "ตัวเลข", "order": "ลำดับตัวเลข", "word": "คำสำคัญ",
             "text": "คำที่ต่างกัน", "missing": "AI อาจตกหล่น", "extra": "ไม่มีใน PDF"}
    if marks:
        rows = ["| จุดที่ต่างกัน | ข้อความในไฟล์ PDF | AI อ่านได้ |", "|---|---|---|"]
        for f in marks:
            rows.append("| {} | {} | {} |".format(names[f.kind],
                                                  *finding_view.side_by_side(f)))
        st.markdown("\n".join(rows))
        st.caption("ทั้งสองฝั่งผิดได้ ให้ยึดภาพหน้าจริง · แถบสีเหลืองในภาพและข้อความคือตำแหน่งที่หาพบ")
    for f in flags:
        if output_review.Finding.parse(f) is None:
            st.warning(finding_view.escape(f))


def check_button(out, pno, rec, pages, flagged):
    """Mark the page as read against the PDF, then move on."""
    ss = st.session_state
    seen = output_review.page_text(rec)
    if rec.get("checked"):
        c1, c2 = st.columns([2, 1])
        c1.success("ตรวจเทียบกับต้นฉบับแล้ว")
        action, clicked = output_review.uncheck_page, c2.button(
            "ยกเลิกเครื่องหมาย", key=f"out-uncheck-{out}-{pno}")
    else:
        draft = f"out-draft-{out}-{pno}" in ss
        action, clicked = output_review.check_page, st.button(
            "✅ ตรวจแล้ว ถูกต้อง ไปหน้าถัดไป", key=f"out-check-{out}-{pno}", disabled=draft,
            help="บันทึกข้อความที่แก้ค้างไว้ก่อน" if draft else None)
    if not clicked:
        return
    try:
        action(out, pno, seen)
    except output_review.ReviewError as e:
        st.error(str(e))
        return
    if action is output_review.check_page:
        target = (next_flagged(pno, flagged) if pno in flagged
                  else next((p for p in pages if p > pno), None))
        if target is not None:
            ss[f"out-goto-{out}"] = target
    st.rerun()


def edit_page(out, pno, rec, fix):
    """Edit one page. `seen` is the text the person started from, so a save
    can't overwrite a change made elsewhere in the meantime. Unsaved typing is
    kept as a draft while the browser tab stays open."""
    ss = st.session_state
    version = ss.setdefault(f"out-ver-{out}-{pno}", 0)
    key, draft = f"{out}-{pno}-{version}", f"out-draft-{out}-{pno}"
    box, seen = f"out-text-{key}", f"out-seen-{key}"
    if box not in ss:
        if draft not in ss:
            ss[seen] = output_review.page_text(rec)
        ss[box] = ss.get(draft, ss[seen])

    def keep_draft():
        if ss[box] != ss[seen]:
            ss[draft] = ss[box]
        else:
            ss.pop(draft, None)
    text = st.text_area("ข้อความของหน้านี้", height=520, key=box, on_change=keep_draft)
    if draft in ss:
        st.caption("⚠️ มีการแก้ไขที่ยังไม่ได้บันทึก")
    resolved = st.checkbox("ตรวจครบทั้งหน้าแล้ว (นำหน้านี้ออกจากรายการที่ควรตรวจ)",
                           value=bool(fix and fix["resolved"] and not fix["stale"]),
                           key=f"out-ok-{key}")

    def finish(action, done):
        try:
            action()
        except output_review.ReviewError as e:
            st.error(str(e))
            return
        ss[f"out-ver-{out}-{pno}"] = version + 1         # fresh editor
        ss.pop(draft, None)
        st.toast(done)
        st.rerun()

    c1, c2 = st.columns(2)
    if c1.button("บันทึกการแก้ไข", type="primary", key=f"out-save-{key}"):
        finish(lambda: output_review.save_page(out, pno, text, ss[seen], resolved),
               "บันทึกแล้ว และอัปเดตไฟล์ผลลัพธ์")
    if fix and rec.get("corrected"):
        with c2.popover("คืนค่าข้อความเดิม"):
            st.write("เลิกใช้ข้อความที่แก้ และกลับไปใช้ข้อความที่ระบบถอดได้")
            if st.button("ยืนยันคืนค่า", key=f"out-undo-{key}"):
                finish(lambda: output_review.undo_page(out, pno, ss[seen]),
                       "คืนค่าข้อความเดิมแล้ว")
        st.caption(f"แก้ไขล่าสุด {fix['saved_at']}")


def uploaded_source(out, data):
    """Ask for the PDF when it isn't on this computer. Kept for this session only."""
    st.warning("ไม่พบไฟล์ PDF ต้นฉบับบนเครื่องนี้ กรุณาเลือกไฟล์ที่ใช้ถอดความ")
    up = st.file_uploader(f"ไฟล์ PDF: {data['document'].get('source_file') or ''}",
                          type="pdf", key=f"out-pdf-{out}")
    if up is None:
        return None
    pdf = up.getvalue()
    try:
        output_review.check_pdf(data, pdf)
    except output_review.ReviewError as e:
        st.error(str(e))
        return None
    return pdf


# ---------------- settings ----------------

def settings_page():
    st.header("ตั้งค่า (สำหรับผู้ดูแลระบบ)")
    s = dict(settings)
    s["thb_per_usd"] = st.number_input("อัตราแลกเปลี่ยน (บาท ต่อ 1 USD)",
                                       value=float(s["thb_per_usd"]), step=0.5,
                                       help="ใช้คำนวณค่าใช้จ่ายโดยประมาณ ควรปรับตามอัตราปัจจุบัน")
    s["budget_limit_thb"] = st.number_input("วงเงินสูงสุดต่องาน (บาท)",
                                            value=float(s["budget_limit_thb"]), step=100.0)
    s["workers"] = st.slider("จำนวนหน้าที่ประมวลผลพร้อมกัน", 1, 16, int(s["workers"]),
                             help="มากขึ้น = เร็วขึ้น แต่อาจติดขีดจำกัดของผู้ให้บริการ")
    s["dpi"] = st.select_slider("ความละเอียดภาพ (DPI)", [120, 150, 200], value=int(s["dpi"]),
                                help="200 ช่วยให้อ่านตารางแน่นๆ ได้ดีขึ้นกับ Claude แต่แพงขึ้น")
    if st.button("บันทึกการตั้งค่า", type="primary"):
        jobs.save_settings(s)
        st.success("บันทึกแล้ว")
    st.divider()
    st.caption("คีย์ API ตั้งค่าในไฟล์ .env บนเครื่องที่รันโปรแกรมนี้ ใช้ `python check_keys.py --ping` "
               "เพื่อตรวจสอบ ระดับคุณภาพ/โมเดลแก้ได้ที่ PRESETS ใน models.py")


if page == "งานใหม่":
    new_job_page()
elif page == "งานทั้งหมด":
    jobs_page()
elif page == "ตรวจผลลัพธ์":
    outputs_page()
else:
    settings_page()
