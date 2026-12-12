# Refactor plan: deepen five modules

You are implementing a behaviour-preserving refactor of this repo (a Thai PDF →
Markdown extractor: CLIs plus a Streamlit web app). Five shallow areas become
five deep modules. Work through the steps in order; each step ends green and is
one commit.

Read `ARCHITECTURE.md` once before starting, and each file a step names before
editing it.

## Vocabulary

Use these words in code, comments and commit messages.

- **Page**: one PDF page, identified by `pdf_index` (0-based). `printed page` is the number printed on it; `page offset` = pdf_index − printed page.
- **Page outcome**: the result of trying to transcribe one page — Markdown text, or a failure label.
- **Page store**: `state.db`, the per-page record of outcomes.
- **Live run**: pages transcribed now through synchronous API calls.
- **Batch run**: pages submitted to a provider's asynchronous Batch API (50% price), collected later.
- **Run options**: model, effort, service tier, max tokens for a run.
- **Job**: one web-app extraction (`jobs/<id>/`), run as either a live run or a batch run.
- **Module / interface / seam / adapter**: a module is anything with an interface and an implementation; the interface is everything a caller must know; a seam is where an interface lives; an adapter is one concrete thing behind a seam.

## Invariants (hold after every step)

1. **On-disk formats stay readable and unchanged.** Users have paid, in-flight batches and half-finished jobs. This covers: the `state.db` schema; `job.json`; `batch.json` (including the old single-`batch_id` form), `gemini_batch.json`, `openai_batch.json` — same filenames, same keys; cached `gemini_results.jsonl` / `openai_results_<id>.jsonl`; `app_settings.json`.
2. **Outputs are byte-identical** for the same page texts: `document.md`, `chunks.jsonl`, `document.json`, `failed_pages.json`, figure filenames.
3. **Request bodies sent to providers are unchanged** (same keys and values for the same inputs), and batch custom ids stay `page_NNNN`.
4. **A batch is never created twice.** State is persisted immediately after each provider-side create call, before anything else can fail.
5. **CLI flags, the `EXTRACTOR_MODEL` / `EXTRACTOR_EFFORT` / `EXTRACTOR_SERVICE_TIER` env vars, exit codes, and the Thai strings the web app shows stay as they are.** English console progress lines may be reworded.
6. **Failure labels keep their spelling**: `TruncatedOutput`, `EmptyOutput`, `errored`, `expired` (live failures keep `TruncatedOutput: …` / `EmptyOutput: …` / the exception text). `quality.page_flags` matches on `"Truncated"` and `"Empty"`.
7. `app.py` changes only where a step says so.

## Testing rules

- Run: `python -m unittest discover -s tests`. No network, no API keys, no provider SDKs needed — keep it that way (fake clients, stub backends).
- **Replace, don't layer.** When a function moves behind a new interface, rewrite its tests to go through that interface and delete the old ones. Every behaviour an existing test asserts must still be asserted by some test afterwards; list any assertion you drop, with the reason, in the commit message.
- A test may reach past an interface (e.g. call a result parser directly) only when driving it through the interface would need more fake than assertion.
- Tests through `jobs.*` (`tests/test_app.py` and the `jobs` tests in the batch test files) are the end-to-end safety net: change their setup when an injection point moves, keep their assertions.

## Step 0 — Green baseline

Today: 58 tests, 11 errors, all in `tests/test_fixes.py`, all `PermissionError [WinError 32]` on Windows because an open `fitz` document still holds `doc.pdf` when the temp directory is removed.

Fix in the tests only: close every opened document (and sqlite connection) before cleanup, e.g. `self.addCleanup(doc.close)` registered after the tempdir cleanup so it runs first.

Then capture two things for the final check, before any production code changes:

- the `--help` output of `extractor.py`, `batch_extractor.py`, `compare.py` and `estimate_cost.py`, saved outside the repo;
- a `batch.json`, `gemini_batch.json` and `openai_batch.json` written by the current code using the tests' fake clients, saved as fixtures under `tests/fixtures/`.

**Done when:** 58 tests run, 0 errors, 0 failures, on Windows; help output and the three state fixtures are captured. Commit.

## Step 1 — Page store

**Problem.** Six functions in `extractor.py` and `jobs.py` run raw SQL on the `pages` table, each restating the schema, status strings and rules. The figure-attach block is copied four times.

**New module `pagestore.py`:**

```python
@dataclass(frozen=True)
class PageOutcome:
    page_no: int
    markdown: str | None        # None = failed
    error: str | None = None    # failure label (invariant 6)
    attempts: int | None = None # None = leave the stored value alone
    @property
    def ok(self) -> bool: ...

def attach_figures(doc, page_no, fig_dir, markdown) -> tuple[str, int]:
    """Save the page's embedded images, append the
    `<!-- figure_file: … -->` lines, return (markdown, n_figures)."""

class PageStore:
    def __init__(self, db_path, n_pages=None, pdf_hash=None): ...
        # n_pages given -> create/upgrade schema and rows (today's init_db,
        # including the stale-hash warning); omitted -> open existing.
    def pending(self, wanted=None) -> list[int]          # status != 'done', ordered
    def record(self, outcome, provider, doc=None, fig_dir=None) -> bool
    def save_edit(self, page_no, text) -> None
    def counts(self, wanted) -> dict    # {"done","failed","pending","total"}
    def rows(self, wanted=None) -> dict[int, dict]  # status, markdown, error, provider
    def pages_for_assembly(self) -> dict[int, dict] # {pno: {"markdown","n_figures"}}
    def close(self) -> None             # also usable as a context manager
```

Rules the store owns (take them from the current code, keep them exactly):

- `record` with an ok outcome: attach figures when `doc` and `fig_dir` are given, set `status='done'`, `markdown`, `n_figures` (count of `[FIGURE`), `provider`, `error=NULL`, `updated_at`; `attempts` only when not None.
- `record` with a failed outcome: set `status='failed'`, `error`, `updated_at` (and `attempts` when not None) — **only where the page is not already `done`**. A done page is never downgraded.
- `save_edit`: `status='done'`, new text, `n_figures` recounted, `error=NULL`; provider and attempts untouched; no figure attach.
- `counts` buckets every status other than `done`/`failed` as pending and returns all-pending when the db file does not exist yet.
- A `PageStore` instance belongs to one thread (sqlite connections are thread-bound). The web app reads from the Streamlit thread while a job thread writes: open a short-lived instance per call, with `timeout=30` as `jobs._read_con` does today.

**Rewire.**

- `extractor.py`: delete `init_db`, `pending_pages`, `record_result`; `assemble(con, …)` becomes a call to `common.assemble_from_pages(store.pages_for_assembly(), …)`. `main` uses the store.
- `jobs.py`: `progress`, `page_rows`, `save_edit`, `redo_page`, `_run`, and the two `UPDATE` loops in `check_batch` go through the store. Delete `_read_con`; `_open` returns `(doc, store)`.
- `batch_extractor.collect_results`, `gemini_batch.collect`, `openai_batch.collect`: replace the inline figure block with `attach_figures`. (Their return shape changes in step 3, not now.)

**Done when:** `grep -n "sqlite3\|UPDATE pages\|FROM pages\|figure_file" *.py` matches only inside `pagestore.py`; tests green; the `extractor.init_db` / `pending_pages` / `record_result` tests are rewritten against `PageStore`. Commit.

## Step 2 — Run options and one wire format per provider

**Problem.** Model, effort and service tier travel through env vars and two mutated module globals (`batch_extractor.EFFORT`, `extractor.BASE_BACKOFF`), so the real interface of `providers.py` is invisible and the web app cannot set them per job. Anthropic and OpenAI request bodies, and the truncated/empty rules, are written once for live calls and again for batch.

**In `providers.py`:**

```python
@dataclass(frozen=True)
class RunOptions:
    model: str
    effort: str | None = None        # low | medium | high
    service_tier: str | None = None  # "flex" or None
    max_tokens: int = 16384

def resolve_options(provider, model=None, effort=None, service_tier=None,
                    max_tokens=16384) -> RunOptions:
    """Explicit argument, else env var, else default. The ONLY place that
    reads EXTRACTOR_MODEL / EXTRACTOR_EFFORT / EXTRACTOR_SERVICE_TIER.
    Keeps today's normalisation (_effort, _service_tier, _model_for)."""

def transcribe(provider, img_b64, prompt, options) -> str:
    """Look up BACKENDS[provider] and call it. Raises TruncatedOutput /
    EmptyOutput / provider errors as today."""

def classify(text, truncated) -> str | None:
    """None when usable; else 'TruncatedOutput' or 'EmptyOutput'.
    check_output() becomes a thin raise-on-label caller of this."""

def anthropic_params(img_b64, prompt, options) -> dict   # messages.create kwargs
def openai_body(img_b64, prompt, options) -> dict        # chat.completions body
# gemini_generation_config(model, max_tokens) gains an explicit effort argument
```

- Backends change signature to `call_x(img_b64, prompt, options)` and build their request from the shared builder. Per-path differences stay in the path: the live Anthropic call moves `output_config` into `extra_body`; the live OpenAI call adds `service_tier`, the 900 s flex timeout, and the `max_completion_tokens` → `max_tokens` fallback; the live Gemini call adds `service_tier` and builds `types.Part` contents.
- Batch request builders (`batch_extractor._build_request`, `openai_batch.build_line`, `gemini_batch.build_line`) take `options` and wrap the same builder output. Check invariant 3 with a test per provider that compares the built batch request against a literal expected dict, with and without effort.
- All six result paths (three live, three batch) decide truncated/empty through `classify`. Unifying the code that *extracts* text and finish reason from an SDK object versus a JSONL dict is optional: do it where it is a few lines, otherwise keep two extractors feeding the one classifier.
- Entry points call `resolve_options` once and pass the value down: `extractor.main`, `batch_extractor.main`, `compare.py` (per entry — delete the env save/restore dance in `run_one`), `offset_detect.detect_offset` (`max_tokens=512`), and `jobs` (with `model=` from the job or preset, so a deployment that sets `EXTRACTOR_EFFORT` in `.env` behaves as before).
- Retry backoff: the 2 s base, 30 s for flex, becomes a function of `options.service_tier` inside the retry code. Delete `global BASE_BACKOFF`, `global EFFORT`, the `os.environ[...] = ` writes in the CLIs, `extractor.call_vision`'s model-conditional call, and `providers._model_for` / `_effort` / `_service_tier` as public touchpoints.
- Test stubs patched into `providers.BACKENDS` take `(img_b64, prompt, options)`; tests that asserted an env var was set now assert the `options` the stub received.

**Done when:** `grep -n "os.environ\[\|EXTRACTOR_" *.py` shows env *writes* nowhere and env *reads* only in `resolve_options` (plus key handling in `common.load_env`, `check_keys.py`, `gemini_client`, `jobs.has_key`); `grep -n "^\s*global " *.py` is empty; tests green. Commit.

## Step 3 — Batch run

**Problem.** Three provider batch paths exist with three different shapes. Both callers (`batch_extractor.main` + `_main_file_batch`, and `jobs.submit_batch` + `check_batch`) branch on provider and know each one's state filename, submit arguments, done-states and polling call; `jobs.py` builds Anthropic's state dict by hand and calls the private `_load_state`.

**New module `batch_run.py` — the seam:**

```python
@dataclass(frozen=True)
class BatchStatus:
    done: bool
    queued: bool = False                    # provider has not started (Gemini PENDING)
    pages_remaining: int | None = None      # Anthropic
    batches_done: int | None = None         # OpenAI
    batches_total: int | None = None
    detail: str = ""                        # raw provider state(s), for console lines

class ResumeMismatch(Exception):
    mismatches: list[str]

class BatchRun(Protocol):
    def submit(self, doc, pages, dpi, options, pdf_name, pdf_size) -> None
    def poll(self) -> BatchStatus
    def collect(self) -> list[PageOutcome]
    submitted_at: str | None                # None before first submit
    batch_ids: list[str]

def open_batch(provider, work_dir, client=None) -> BatchRun
def wait(run, poll_seconds=30, on_status=print) -> BatchStatus
```

Interface contract (every adapter; write these as one contract test class run against all three adapters with the existing fake clients):

- `open_batch` loads existing state from `work_dir` if present. `client=None` builds the real client (`Anthropic()`, `providers.gemini_client()`, `OpenAI()`), importing the SDK lazily.
- `submit` is safe to repeat: it sends only pages not yet submitted and persists state after each provider create call (invariant 4). If saved state was submitted with different pages, dpi, model, pdf name or pdf size it raises `ResumeMismatch` before any network call (today's `_check_resume_matches`, same five checks, same message texts in `mismatches`).
- `collect` is called after `poll().done`. It returns **exactly one outcome per requested page**, sorted by page: ok outcomes carry the raw Markdown (no figures attached), failures carry `errored` / `expired` / `TruncatedOutput` / `EmptyOutput`. A page the provider returned no line for is `errored`, or `expired` when the batch expired. Results are matched by custom id, never by position. Raw result files are cached in `work_dir` as today.
- Splitting limits, state files, custom ids, status vocabularies and result caches are implementation — no caller names them.

**Adapters.** `anthropic_batch.py` (moved out of `batch_extractor.py`: request grouping under 180 MB / 10 000 requests, `batch.json`, old-format upgrade), `gemini_batch.py`, `openai_batch.py`. Each exposes one class; module-level helpers become private.

**Callers.**

- `batch_extractor.py` becomes CLI only: parse args → `resolve_options` → `open_batch` → `submit` (catch `ResumeMismatch`: print the mismatches and the existing explanation to stderr, `sys.exit(1)`) → `--no-wait` exit or `batch_run.wait` → `collect` → `attach_figures` per ok outcome → `common.assemble_from_pages` → the existing failure report (`failed_pages.json` keys `errored` / `expired` / `truncated` / `empty` derived from the labels, same resubmit hint). `_main_file_batch` disappears.
- `jobs.submit_batch` / `check_batch`: one path. `check_batch` formats the Thai message from `BatchStatus` — the three current messages, chosen by which fields are set — then records each outcome via `PageStore.record(outcome, f"{provider}-batch", doc, fig_dir)` with `attempts=1` on ok outcomes, assembles, and sets the job status. Delete `_anthropic`, `_gemini`, `_openai`, `_file_batch`; replace with one `_batch_client(provider)` hook returning `None` by default, which tests patch to inject a fake client.

**Done when:** `grep -n "gemini_batch\|openai_batch\|anthropic_batch" *.py` matches only in `batch_run.py` and the adapter files themselves; `grep -n "batch.json\|DONE_STATES\|batches.retrieve" jobs.py batch_extractor.py` is empty; no provider-name `if` remains in `jobs.py` batch code or `batch_extractor.py`; contract tests plus per-adapter edge cases (multi-batch split, old `batch.json` upgrade, crash-resume without resubmit, expired batch keeps finished pages, out-of-order results) green. Commit.

## Step 4 — Live run

**Problem.** `extractor.run_parallel` and `jobs._run` are near-copies of one threading loop, and `extractor.main` has a third, sequential path for `--workers 1`.

**New module `live_run.py`:**

```python
def transcribe_with_retry(img_b64, provider, page_no, options) -> PageOutcome
    # today's vision_with_retry: 4 attempts, exponential backoff, no retry on
    # TruncatedOutput / EmptyOutput. Touches no shared state.

def run(doc, pages, dpi, provider, options, store, fig_dir, *,
        workers=1, should_stop=lambda: False, on_page=None) -> None
    # on_page(outcome, done_so_far, total)
```

`run` keeps the current rules, stated once: rendering, figure extraction and every store write happen on the calling thread; only API calls run in workers; at most `2 × workers` rendered pages are in memory; `should_stop` is checked before each new submission and in-flight pages finish and are recorded. `workers=1` uses the same loop.

**Callers.** `extractor.main` passes an `on_page` that prints the existing `[n/total] <page label>: ok|FAILED` line. `jobs._run` passes `should_stop=stop_ev.is_set` and keeps only job-status bookkeeping. `jobs.redo_page` uses `transcribe_with_retry` and keeps its rule: a failed re-read leaves the existing text untouched. Delete `extractor.run_parallel`, `extract_page_with_retry`, `vision_with_retry`.

**Done when:** `grep -n "ThreadPoolExecutor" *.py` matches only `live_run.py`; tests cover, through `live_run.run` with a stub backend and a real temp `PageStore`: all pages ok, a truncated page stays failed and pending, transient error retried then ok, stop mid-run leaves the rest pending and a second `run` finishes them. Commit.

## Step 5 — Cost estimate

**Problem.** `estimate_cost.main` and `jobs.estimate_thb` inline the same formula and already differ (sampling every n/8 vs n/6; pixmap size vs page-rect arithmetic).

**In `estimate_cost.py`:**

```python
def estimate_usd(doc, pages, dpi, model, price, *, batch_multiplier=1.0,
                 out_tokens=(750, 1100)) -> tuple[float, float]   # (low, high)
```

It owns sampling, image tokens, prompt tokens, `output_factor` and the discount. Use the page-rect size (`int(rect.width * dpi / 72)`) and every-n/8 sampling — no rendering needed. `main` prints its table from it (standard and discounted columns = two calls); `jobs.estimate_thb` becomes: look up the preset's price, call it, multiply by `thb_per_usd`, round to 2 places, return `None` when the model has no price or there are no pages.

This is the one step allowed to change numbers: web-app estimates may shift slightly because sampling changes from n/6 to n/8. Say so in the commit message and `CHANGELOG.md`.

**Done when:** the formula (`* pin`, `* pout`) appears once; a test pins `estimate_usd` for a synthetic 8-page PDF against hand-computed values; tests green. Commit.

## Step 6 — Documentation

Update `ARCHITECTURE.md` (module map and the batch / state sections) and add a `CHANGELOG.md` entry. Create `CONTEXT.md` at the repo root from the Vocabulary section above. `README.md`, `USER_MANUAL.md` and `STAFF_GUIDE_TH.md` change only where they name a moved function or file.

**Done when:** no doc names a function or file that no longer exists (`grep` each deleted name across `*.md`). Commit.

## Final check

- `python -m unittest discover -s tests`: 0 errors, 0 failures, and at least as many tests as the 58 you started with.
- `python extractor.py --help`, `python batch_extractor.py --help`, `python compare.py --help`, `python estimate_cost.py --help` print the same flags as the output captured at step 0.
- A test loads each step-0 fixture (`batch.json`, `gemini_batch.json`, `openai_batch.json`) into a work dir and shows the refactored `open_batch(...).collect()` reads it.
- Report: what changed per step, any assertion dropped and why, and anything in this plan you could not follow as written.

## Out of scope

Leave these alone, even where they look improvable: splitting `jobs.py` into settings / storage / runner files; giving the batch CLI a `state.db`; `compare.py`'s own retry loop; `common.resolve_pages` raising `SystemExit`; model names, prices and presets; the transcription prompt; `app.py` layout. Note anything you find in the final report instead of fixing it.
