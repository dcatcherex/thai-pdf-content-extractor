"""
The one place to change which models the tool uses, and their prices.

To change a model:
    1. Edit DEFAULT_MODELS (command line) and/or PRESETS (web app) below.
    2. If the model isn't in PRICING yet, add its price.
    3. Run  python sync_manual.py  to refresh the tables in USER_MANUAL.md.
    4. Check quality on Thai tables with compare.py before a full run.
"""
from __future__ import annotations

# Command-line default for each --provider (override per run with --model).
DEFAULT_MODELS = {
    # Reads images at high resolution (up to 2576 px long edge), which matters
    # for small Thai vowel/tone marks.
    "anthropic": "claude-sonnet-5-6",
    # UNVERIFIED on Thai tables: run compare.py before a full run.
    "openai": "gpt-6.2-sol",
    # UNVERIFIED on Thai tables: run compare.py before a full run.
    "gemini": "gemini-3.8-flash",
}

# Quality presets shown to staff in the web app. The model name is added to
# the label automatically. Keep the keys: saved jobs refer to them.
PRESETS = {
    "economy":  {"label": "ประหยัด", "provider": "gemini",
                 "model": "gemini-3.8-flash", "batch_ok": True,
                 "desc": "ถูกที่สุด เหมาะกับเอกสารข้อความล้วน ตารางน้อย"},
    "standard": {"label": "มาตรฐาน (แนะนำ)", "provider": "anthropic",
                 "model": "claude-sonnet-5-6", "batch_ok": True,
                 "desc": "สมดุลระหว่างคุณภาพและราคา อ่านตารางภาษาไทยได้ดี"},
    "best":     {"label": "ละเอียดสูงสุด", "provider": "anthropic",
                 "model": "claude-opus-5-6", "batch_ok": True,
                 "desc": "แพงกว่า ใช้กับเอกสารตารางซับซ้อน หรือหน้าที่อ่านผิด"},
}
for _p in PRESETS.values():
    _p["label"] += f" ({_p['model'].removeprefix('claude-')})"

# Standard per-MTok prices: (input, output), keyed by model ID. Used by
# estimate_cost.py. Snapshot of the providers' pricing pages on 2026-12-22 —
# they change, so verify before a large run.
PRICING = {
    "anthropic": {
        "claude-opus-5-6":   (4.00, 20.00),   # needs 30-day data retention
        "claude-opus-5-5":   (4.00, 20.00),
        "claude-sonnet-5-6": (2.00, 10.00),
        "claude-sonnet-5":   (2.00, 10.00),
        "claude-sonnet-4-6": (3.00, 15.00),
        "claude-haiku-5-5":  (0.10,  0.50),   # prompts up to 100k tokens
        "claude-haiku-4-5":  (1.00,  5.00),
    },
    "openai": {
        "gpt-6.2-sol":   (2.00, 10.00),
        "gpt-6-sol":     (2.00, 10.00),
        "gpt-6.1-terra": (1.00,  5.00),
        "gpt-6-luna":    (0.10,  0.50),
        "gpt-5.6-terra": (2.00, 12.00),
        "gpt-5.4-mini":  (0.75,  4.50),
    },
    "gemini": {
        "gemini-3.8-flash":      (0.75, 3.75),  # promo; $1.50/$7.50 from 2027-01-01
        "gemini-3.5-flash-lite": (0.30, 2.50),
        "gemini-3.1-flash-lite": (0.25, 1.50),
        "gemini-2.5-flash-lite": (0.10, 0.40),
    },
}
