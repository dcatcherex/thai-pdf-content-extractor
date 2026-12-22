// Runs the exam app's own import validator on an extractor output folder.
// Started by check_import.py; reads the exam app, never writes to it.
import { readFileSync, readdirSync, existsSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [appDir, pdf, out] = process.argv.slice(2);
const types: Record<string, string> = { ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp" };
const read = (file: string) => new Uint8Array(readFileSync(file));

(async () => {
  const module = path.join(appDir, "src/features/sources/validate-import.ts");
  const { validateImport } = await import(pathToFileURL(module).href);
  const figuresDir = path.join(out, "figures");
  const figures = existsSync(figuresDir)
    ? readdirSync(figuresDir).map((name) => ({ name, bytes: read(path.join(figuresDir, name)), contentType: types[path.extname(name).toLowerCase()] ?? "" }))
    : [];
  const result = await validateImport({
    pdfBytes: read(pdf),
    documentJsonBytes: read(path.join(out, "document.json")),
    chunksJsonlBytes: read(path.join(out, "chunks.jsonl")),
    documentMarkdownBytes: read(path.join(out, "document.md")),
    figures,
  });
  console.log(JSON.stringify(result.ok
    ? { ok: true, pages: result.value.pageCount, extracted: result.value.pages.filter((p: { extracted: boolean }) => p.extracted).length, figures: figures.length }
    : { ok: false, error: result.message ?? result.error ?? result }));
})();
