# Codex, Antigravity & OpenCode Token Analytics

A zero-dependency Python 3 toolkit for tracking local AI coding agent token usage, prompt cache efficiency, and estimated USD spend across **OpenAI Codex**, **Google Antigravity (`agy`)**, and **OpenCode**—all from your terminal with a single command.

It reads the local session logs and SQLite databases already written on your machine (`~/.codex/`, `~/.gemini/antigravity-cli/`, and `~/.local/share/opencode/opencode.db`), normalizes token accounting across all three harnesses, automatically fetches official model pricing when online, prints dated per-chat/model/project breakdowns, and archives timestamped report snapshots into `reports/`.

---

## Quick Start

Requires **Python 3.7+** (stdlib only—no `pip install`, no virtual environment, and no separate pricing setup needed; `.jsonl.zst` Codex archives use the `zstd` CLI if installed).

```bash
git clone https://github.com/Techaso/Token-Analytics.git
cd Token-Analytics
python3 token_analytics.py
```

Running that **single command** automatically:
1. **Syncs official pricing** into `pricing.json` on first run (and refreshes every 24 hours when online; falls back gracefully if offline).
2. **Collects usage** across **Codex**, **Antigravity (`agy`)**, and **OpenCode** for today in your local timezone.
3. **Prints & saves** the unified report (with calculation dates and estimated USD costs in every table) and saves a timestamped `.txt` snapshot in `reports/`.

Common one-liners:

```bash
python3 token_analytics.py --days 7          # Last 7 days trend across all three tools
python3 token_analytics.py 2026-12-17        # Specific past date (YYYY-MM-DD)
python3 token_analytics.py --source codex    # Only Codex (or antigravity / opencode)
python3 token_analytics.py --format md       # Output & save as Markdown (also: csv, json)
```

---

## Scripts Included

| Script | Purpose | Default Data Source |
| :--- | :--- | :--- |
| **`token_analytics.py`** *(recommended)* | Unified single-command report combining Codex + Antigravity + OpenCode | All three (`--source all\|codex\|antigravity\|opencode`) |
| **`codex_today.py`** | Standalone report for OpenAI Codex chats | `~/.codex/` (`CODEX_HOME`) |
| **`antigravity_today.py`** | Standalone report for Antigravity (`agy`) conversations | `~/.gemini/antigravity-cli/` (`ANTIGRAVITY_HOME`) |
| **`opencode_today.py`** | Standalone report for OpenCode sessions | `~/.local/share/opencode/opencode.db` (`OPENCODE_DB`) |
| **`pricing_sync.py`** | Official pricing fetcher (runs automatically, or call directly with `--force`) | Official vendor Markdown docs + `models.dev` fallback |
| **`report_utils.py`** | Shared date-range, aggregation, pricing, export, and snapshot helpers | — |

---

## Features

- **Unified multi-harness coverage:** Tracks Codex `rollout-*.jsonl` (plus `.jsonl.zst` via `zstd`), Antigravity `transcript.jsonl` + `conversation_summaries.db`, and OpenCode `opencode.db` (`session_v2`/`session_message` plus legacy `session`/`message` rows).
- **Exact cache & reasoning normalization:** Accurately aligns all three log formats—Codex `input_tokens` (total input) and `output_tokens` (includes reasoning); Antigravity `input_tokens` (fresh input, plus `cache_read_tokens`); and OpenCode `tokens.input` (fresh input, plus `cache.read`) and `tokens.output` (visible output, plus `tokens.reasoning`)—plus `cache_write_input_tokens` when present.
- **Calculation date in every table:** Displays the target date or date range in the report header and inside every table (`Date` column across chat rows, `TOTAL` rows, and breakdown tables).
- **Saved timestamped snapshots:** Automatically saves every report inside `reports/` (for example `reports/all_2026-12-18_10-50-36.txt`) without overwriting earlier runs.
- **Model, project, source & quota visibility:** Shows `Model`, **By Source**, **By Model**, and **By Project** tables, peak single-turn context fill %, and Codex's latest `rate_limits` quota snapshot (`5h` / `7d` usage & reset times) when reporting today.
- **Automatic official pricing sync:** Auto-fetches USD rates per 1M tokens from official OpenAI, Google Gemini, Anthropic, and DeepSeek Markdown docs (plus `models.dev` fallback for third-party OpenCode providers) every 24 hours when online, while preserving custom overrides in `pricing.overrides.json`.
- **Multi-day ranges & exports:** Supports `--days`, `--month`, `--from`/`--to`, `--merge-subagents`, `--project`/`--model` filters, and `--format txt|md|csv|json`.

---

## Example Output (`python3 token_analytics.py`)

```text
Codex + Antigravity + OpenCode Token Report for 2026-12-18 (IST)
Generated: 2026-12-18 10:50:36 (IST)
Source: codex=/Users/you/.codex | antigravity=/Users/you/.gemini/antigravity-cli | opencode=/Users/you/.local/share/opencode/opencode.db

 # | Src   | Date       |  Time | Project / Chat                   | Model                    | Calls |   Total In | Cached(Hit) | Fresh(Miss) |   Hit% |   Output |  Reason |     Cost
---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------
 1 | codex | 2026-12-18 | 09:12 | my-app / Fix login validation    | gpt-6.2-sol              |     4 |     68,400 |      48,000 |      20,400 |  70.2% |    2,150 |     640 |    $0.07
 2 | agy   | 2026-12-18 | 10:05 | my-app / Add dark mode toggle    | gemini-4-hydrogen-xhigh  |     3 |     37,200 |      21,000 |      16,200 |  56.5% |    1,480 |       0 |    $0.04
 3 | oc    | 2026-12-18 | 10:22 | api-srv / Refactor auth middlew… | deepseek-flash           |     2 |     24,000 |      18,000 |       6,000 |  75.0% |      900 |     200 |  $0.0030
---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------
   |       | 2026-12-18 |       | TOTAL (3 chats)                  |                          |     9 |    129,600 |      87,000 |      42,600 |  67.1% |    4,530 |     840 |    $0.11

INPUT  -> Total: 129,600 | Cached (Hit): 87,000 (67.1%) | Fresh (Miss): 42,600 (32.9%)
OUTPUT -> Total: 4,530 | Reasoning: 840 | Visible: 3,690
COST   -> Estimated Total: $0.11

By Source:
Date       | Source      | Chats |  Calls |     Total In |   Hit% |    Output |  Share |     Cost
-------------------------------------------------------------------------------------------------
2026-12-18 | codex       |     1 |      4 |       68,400 |  70.2% |     2,150 |  52.8% |    $0.07
2026-12-18 | antigravity |     1 |      3 |       37,200 |  56.5% |     1,480 |  28.7% |    $0.04
2026-12-18 | opencode    |     1 |      2 |       24,000 |  75.0% |       900 |  18.5% |  $0.0030

By Model:
Date       | Source      | Model                    |  Calls |     Total In |   Hit% |    Output |     Cost
-----------------------------------------------------------------------------------------------------------
2026-12-18 | codex       | gpt-6.2-sol              |      4 |       68,400 |  70.2% |     2,150 |    $0.07
2026-12-18 | antigravity | gemini-4-hydrogen-xhigh  |      3 |       37,200 |  56.5% |     1,480 |    $0.04
2026-12-18 | opencode    | deepseek-flash           |      2 |       24,000 |  75.0% |       900 |  $0.0030

By Project:
Date       | Project                      | Chats |  Calls |     Total In |   Hit% |    Output |     Cost
---------------------------------------------------------------------------------------------------------
2026-12-18 | my-app                       |     2 |      7 |      105,600 |  65.3% |     3,630 |    $0.10
2026-12-18 | api-srv                      |     1 |      2 |       24,000 |  75.0% |       900 |  $0.0030

Saved report to: /Users/you/Token-Analytics/reports/all_2026-12-18_10-50-36.txt
```

---

## More Usage Examples

```bash
# Multi-day range with per-chat rows, merged subagents, and CSV/JSON export
python3 token_analytics.py --from 2026-12-01 --to 2026-12-18 --detailed --format csv
python3 token_analytics.py --month 2026-12 --project my-app --merge-subagents --format json

# Single-tool standalone scripts (support all the same flags)
python3 codex_today.py
python3 antigravity_today.py
python3 opencode_today.py --days 7

# Print without saving a snapshot file, or skip network pricing check
python3 token_analytics.py --no-save --no-pricing-sync

# Force-refresh official pricing cache immediately
python3 pricing_sync.py --force
```

### Common CLI Options

- `date`: Optional single local date (`YYYY-MM-DD`, defaults to today).
- `--from YYYY-MM-DD` / `--to YYYY-MM-DD`: Inclusive date range for multi-day trend reports.
- `--days N`: Last `N` days ending today (inclusive).
- `--month YYYY-MM`: Full calendar month report.
- `--source all|codex|antigravity|opencode` *(on `token_analytics.py`)*: Filter which tool logs to read.
- `--codex-home PATH` / `--antigravity-home PATH` / `--opencode-db PATH`: Override default data locations.
- `--project TEXT` / `--model TEXT`: Case-insensitive substring filters.
- `--merge-subagents`: Roll `[sub]` child threads/conversations into their parent conversation on the same day.
- `--detailed`: Include per-chat rows in multi-day range reports.
- `--format txt|md|csv|json`: Choose output and saved snapshot format (default: `txt`).
- `--pricing PATH`: Path to a custom JSON rate table (defaults to auto-synced `pricing.json` + `pricing.overrides.json`).
- `--sync-pricing`: Force-fetch latest official pricing before running the report.
- `--no-pricing-sync`: Skip automatic online pricing sync on startup (offline mode).
- `--no-save`: Skip writing a snapshot file to `reports/`.

---

## Automatic Cost Estimation (`pricing.json` & `pricing.overrides.json`)

When your device has internet access, running `python3 token_analytics.py` (or any standalone script) automatically fetches USD rates per **1,000,000 tokens** into `pricing.json` whenever `pricing.json` is missing or older than **24 hours**:

1. **Official vendor docs (primary):**
   - OpenAI (`developers.openai.com/api/docs/pricing.md` — `Standard` tier)
   - Google Gemini / Antigravity (`ai.google.dev/gemini-api/docs/pricing.md.txt` — `Standard` Paid Tier)
   - Anthropic (`docs.anthropic.com/en/docs/about-claude/pricing.md`)
   - DeepSeek (`api-docs.deepseek.com/quick_start/pricing.md` — standard `PEAK` list rate)
2. **Supplemental fallback:** `models.dev/api.json` fills in third-party OpenCode providers without overwriting official vendor entries.
3. **Offline resilience:** If offline, the scripts warn on `stderr` and continue cleanly with any cached `pricing.json` or unpriced mode.

To keep custom rates or `$0.00` subscription overrides across auto-refreshes, copy [pricing.overrides.example.json](pricing.overrides.example.json) to `pricing.overrides.json` (both `pricing.json` and `pricing.overrides.json` are gitignored; [pricing.example.json](pricing.example.json) and [pricing.overrides.example.json](pricing.overrides.example.json) serve as reference templates).

---

## Understanding the Metrics

| Column / Metric | Meaning | Source / Formula |
| :--- | :--- | :--- |
| **Src** *(unified)* | Tool that produced the session (`codex`, `agy`, or `oc`) | Session log source |
| **Date** | Local date for which usage was calculated | Target date (`YYYY-MM-DD`) |
| **Time** | Local time of the chat's first call on that date | Converted from UTC / epoch-ms timestamp |
| **Project / Chat** | Project folder + thread title (or short ID), `[sub]` for subagents | Codex `cwd` + `session_index.jsonl`; Antigravity `conversation_summaries.db`; OpenCode `session_v2`/`project` |
| **Model** | Primary model used in the chat on that date | Codex `turn_context.model`; Antigravity `PLANNER_RESPONSE.model`; OpenCode `model.id`/`modelID` |
| **Calls** | Number of distinct model calls on that date | Codex `token_count` deltas; Antigravity `PLANNER_RESPONSE` steps; OpenCode assistant messages |
| **Total In** | Total input tokens sent (cached + fresh) | Codex `input_tokens`; Antigravity `input_tokens + cache_read_tokens`; OpenCode `tokens.input + cache.read` |
| **Cached(Hit)** | Input tokens reused from prompt cache | Codex `cached_input_tokens`; Antigravity `cache_read_tokens`; OpenCode `cache.read` |
| **Fresh(Miss)** | Uncached input tokens processed fresh | Codex `input_tokens - cached_input_tokens`; Antigravity `input_tokens`; OpenCode `tokens.input` |
| **Hit%** | Percentage of input tokens served from cache | `(Cached / Total In) × 100` |
| **Output** | Total generated output tokens (visible + reasoning) | Codex/Antigravity `output_tokens`; OpenCode `tokens.output + tokens.reasoning` |
| **Reason** | Hidden reasoning tokens (subset of Output) | Codex `reasoning_output_tokens`; OpenCode `tokens.reasoning` (`0` for Antigravity, which logs text only) |
| **Visible** | Non-reasoning output tokens (summary footer) | `Output - Reason` |

---

## Running Tests

```bash
python3 -m unittest -v test_codex_today.py test_token_analytics.py test_pricing_sync.py
```
