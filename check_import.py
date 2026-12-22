"""
check_import.py — will the exam app accept this export?

    python check_import.py book.pdf out_folder [--app-dir D:/ai/tools/exam-practice-app]

Runs the exam app's real validator (read-only), then checks what it doesn't:
that every picture named in the text exists, and has a matching description.
"""
from __future__ import annotations
import argparse, json, re, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent / "exam-practice-app"
_FILE = re.compile(r"<!--\s*figure_file:\s*([\w.-]+)\s*-->")
_CAPTION = re.compile(r"^\s*\[FIGURE\s*(\d+)\s*:", re.M | re.I)


def figure_problems(out_dir: Path) -> list[str]:
    pages = json.loads((out_dir / "document.json").read_text(encoding="utf-8"))["pages"]
    fig_dir = out_dir / "figures"
    files = {p.name for p in fig_dir.iterdir()} if fig_dir.exists() else set()
    named, problems = set(), []
    for p in pages:
        md = p["markdown"] or ""
        names = _FILE.findall(md)
        named.update(names)
        where = f"pdf_index {p['pdf_index']} (printed {p['printed_page']})"
        for n in names:
            if n not in files:
                problems.append(f"{where}: {n} is named but the file is missing")
        have = sorted(int(m[1]) for n in names if (m := re.search(r"_fig(\d+)\.", n)))
        said = sorted(int(n) for n in _CAPTION.findall(md))
        if have != said:
            problems.append(f"{where}: pictures {have} but descriptions {said}")
    problems += [f"{n} is not used on any page" for n in sorted(files - named)]
    return problems


def app_verdict(pdf: Path, out_dir: Path, app_dir: Path) -> dict:
    if not (app_dir / "node_modules").exists():
        return {"ok": False, "error": f"exam app not found or not installed: {app_dir}"}
    r = subprocess.run(
        ["node", "--conditions=react-server", "--import", "tsx",
         str(HERE / "check_import.ts"), str(app_dir), str(pdf.resolve()),
         str(out_dir.resolve())],
        cwd=app_dir, capture_output=True, text=True, encoding="utf-8")
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {"ok": False, "error": (r.stderr or r.stdout).strip()[-600:]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--app-dir", type=Path, default=APP_DIR)
    args = ap.parse_args()
    verdict = app_verdict(args.pdf, args.out, args.app_dir)
    print("Exam app validator:", "ACCEPTED" if verdict["ok"] else "REJECTED", verdict)
    problems = figure_problems(args.out)
    print(f"Picture check: {len(problems)} problem(s)")
    for p in problems:
        print("  -", p)
    return 0 if verdict["ok"] and not problems else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
