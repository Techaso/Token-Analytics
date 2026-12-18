#!/usr/bin/env python3
"""Offline unit tests for pricing_sync.py parsers, TTL caching, overrides, and fallback."""

import io
import json
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pricing_sync
import report_utils
import token_analytics

IST = timezone(timedelta(hours=5, minutes=30), name="IST")

SAMPLE_OPENAI_MD = """# Pricing

Standard

### Standard pricing data

| Model | Short context input | Short context output | Short context cached input | Short context 30m write | Short context 12h write | Long context input |
| --- | --- | --- | --- | --- | --- | --- |
| gpt-6.2-sol | $2.00 | $10.00 | $0.10 | $2.50 | $5.00 | $4.00 |
| gpt-5.5 (<272K context length) | $5.00 | $30.00 | $0.50 | - | - | $10.00 |

Fast

### Fast pricing data

| Model | Short context input | Short context output | Short context cached input |
| --- | --- | --- | --- |
| gpt-6.2-sol | $4.00 | $20.00 | $0.20 |

Standard

### Grouped Pricing Table data

| Category | Model | Input | Output | Cached input | 30m write | 12h write |
| --- | --- | --- | --- | --- | --- | --- |
| Cyber | gpt-6-cyber (short context) | $20.00 | $100.00 | $2.00 | - | - |
| Cyber | gpt-6-cyber (long context) | $40.00 | $150.00 | $4.00 | - | - |
| Codex | gpt-5.3-codex | $1.75 | $14.00 | $0.175 | - | - |
| Embedding | text-embedding-3-small | $0.02 | - | - | - | - |
"""

SAMPLE_GEMINI_MD = """# Gemini API Pricing

## Gemini 4 Hydrogen {#gemini-4-hydrogen}

*[`gemini-4-hydrogen`](/docs/models/gemini-4-hydrogen)*

Standard

<table>
<thead><tr><th>Feature</th><th>Free Tier</th><th>Paid Tier, per 1M tokens in USD</th></tr></thead>
<tbody>
<tr><th>Input price</th><th>Free of charge</th><th>$1.50</th></tr>
<tr><td>Output price (including thinking tokens)</td><td>Free of charge</td><td>$7.50</td></tr>
<tr><td>Context caching price</td><td>Free of charge</td><td>$0.075<br>Implicit caching only.</td></tr>
</tbody>
</table>

## Gemini 3.8 Flash {#gemini-3.8-flash}

*[`gemini-3.8-flash`](/docs/models/gemini-3.8-flash)*

Standard

<table>
<thead><tr><th>Feature</th><th>Free Tier</th><th>Paid Tier, per 1M tokens in USD</th></tr></thead>
<tbody>
<tr><td>Input price</td><td>Free</td><td>$0.75 through December 31, 2026.\n$1.50 starting January 1, 2027.</td></tr>
<tr><td>Output price</td><td>Free</td><td>$3.75 through December 31, 2026.\n$7.50 starting January 1, 2027.</td></tr>
<tr><td>Context caching price</td><td>Free</td><td>$0.075 through December 31, 2026.\n$0.15 starting January 1, 2027.\n$0.50 / 1,000,000 tokens per hour (storage price)</td></tr>
</tbody>
</table>

## Gemini 3.1 Pro Preview {#gemini-3.1-pro-preview}

*[`gemini-3.1-pro-preview`](/docs/models/gemini-3.1-pro-preview) and
[`gemini-3.1-pro-preview-customtools`](/docs/models/gemini-3.1-pro-preview#custom)*

Standard

<table>
<thead><tr><th>Feature</th><th>Free Tier</th><th>Paid Tier, per 1M tokens in USD</th></tr></thead>
<tbody>
<tr><td>Input price</td><td>N/A</td><td>$2.00, prompts <= 200k tokens\n$4.00, prompts > 200k tokens</td></tr>
<tr><td>Output price</td><td>N/A</td><td>$12.00, prompts <= 200k tokens\n$18.00, prompts > 200k</td></tr>
<tr><td>Context caching price</td><td>N/A</td><td>$0.20, prompts <= 200k tokens\n$0.40, prompts > 200k\n$4.50 / 1,000,000 tokens per hour (storage price)</td></tr>
</tbody>
</table>
"""

SAMPLE_ANTHROPIC_MD = """# Pricing

## Model pricing

| Model | Base input tokens | 5m cache writes | 1h cache writes | Cache hits and refreshes | Output tokens |
| :---- | :---- | :---- | :---- | :---- | :---- |
| Claude Opus 5.5 | $4 / MTok | $5 / MTok | $8 / MTok | $0.20 / MTok<sup>2</sup> | $20 / MTok |
| Claude Haiku 5.5 (for prompts up to 100,000 tokens) | $0.10 / MTok | $0.125 / MTok | $0.20 / MTok | $0.01 / MTok | $0.50 / MTok |
| Claude Haiku 5.5 (for prompts over 100,000 tokens) | $0.50 / MTok | $0.625 / MTok | $1 / MTok | $0.05 / MTok | $2.50 / MTok |
"""

SAMPLE_DEEPSEEK_MD = """# Models & Pricing

## Model Details

| MODEL | MODEL | MODEL | deepseek-flash(1) | deepseek-v4-pro |
| --- | --- | --- | --- | --- |
| PRICING(2) | 1M INPUT TOKENS / (CACHE HIT) | OFF-PEAK | $0.003 | $0.022 |
| PRICING(2) | 1M INPUT TOKENS / (CACHE HIT) | PEAK | $0.006 | $0.044 |
| PRICING(2) | 1M INPUT TOKENS / (CACHE MISS) | OFF-PEAK | $0.15 | $0.66 |
| PRICING(2) | 1M INPUT TOKENS / (CACHE MISS) | PEAK | $0.3 | $1.32 |
| PRICING(2) | 1M OUTPUT TOKENS | OFF-PEAK | $0.6 | $1.98 |
| PRICING(2) | 1M OUTPUT TOKENS | PEAK | $1.2 | $3.96 |

(1) Use `deepseek-flash` as the model name. Legacy names `deepseek-v4-flash` are billed at Flash price.
"""

SAMPLE_MODELS_DEV = json.dumps({
    "openai": {
        "models": {
            "gpt-6.2-sol": {"cost": {"input": 99.0, "output": 99.0, "cache_read": 99.0}},
        }
    },
    "groq": {
        "models": {
            "qwen/qwen3.8-27b": {"cost": {"input": 0.25, "output": 0.75, "cache_read": 0.05}},
        }
    },
})


class PricingSyncTests(unittest.TestCase):
    def test_parse_openai_standard_tier_only(self):
        rates = pricing_sync.parse_openai_pricing_md(SAMPLE_OPENAI_MD)
        self.assertEqual(
            rates["gpt-6.2-sol"],
            {"input_per_1m": 2.0, "cached_input_per_1m": 0.1, "cache_write_per_1m": 2.5, "output_per_1m": 10.0},
        )
        self.assertIn("gpt-5.5", rates)
        self.assertEqual(rates["gpt-5.3-codex"]["input_per_1m"], 1.75)
        self.assertEqual(rates["gpt-6-cyber"]["input_per_1m"], 20.0)
        self.assertNotIn("text-embedding-3-small", rates)

    def test_parse_gemini_date_scoped_and_multi_id(self):
        rates_2026 = pricing_sync.parse_gemini_pricing_md(SAMPLE_GEMINI_MD, today=date(2026, 12, 18))
        self.assertEqual(rates_2026["gemini-4-hydrogen"]["input_per_1m"], 1.5)
        self.assertEqual(rates_2026["gemini-3.8-flash"]["input_per_1m"], 0.75)
        self.assertEqual(rates_2026["gemini-3.1-pro-preview"]["input_per_1m"], 2.0)
        self.assertEqual(rates_2026["gemini-3.1-pro-preview-customtools"]["output_per_1m"], 12.0)

        rates_2027 = pricing_sync.parse_gemini_pricing_md(SAMPLE_GEMINI_MD, today=date(2027, 1, 5))
        self.assertEqual(rates_2027["gemini-3.8-flash"]["input_per_1m"], 1.5)
        self.assertEqual(rates_2027["gemini-3.8-flash"]["cached_input_per_1m"], 0.15)

    def test_parse_anthropic_and_deepseek(self):
        ant = pricing_sync.parse_anthropic_pricing_md(SAMPLE_ANTHROPIC_MD)
        self.assertEqual(ant["claude-opus-5.5"]["input_per_1m"], 4.0)
        self.assertEqual(ant["claude-opus-5-5"]["cache_write_per_1m"], 5.0)
        self.assertEqual(ant["claude-haiku-5-5"]["input_per_1m"], 0.1)

        ds = pricing_sync.parse_deepseek_pricing_md(SAMPLE_DEEPSEEK_MD)
        self.assertEqual(ds["deepseek-flash"]["input_per_1m"], 0.3)
        self.assertEqual(ds["deepseek-flash"]["cached_input_per_1m"], 0.006)
        self.assertEqual(ds["deepseek-v4-flash"]["output_per_1m"], 1.2)
        self.assertEqual(ds["deepseek-v4-pro"]["input_per_1m"], 1.32)

    def test_sync_ttl_precedence_and_overrides(self):
        def fake_fetch(url, timeout):
            mapping = {
                pricing_sync.OPENAI_PRICING_URL: SAMPLE_OPENAI_MD,
                pricing_sync.GEMINI_PRICING_URL: SAMPLE_GEMINI_MD,
                pricing_sync.ANTHROPIC_PRICING_URL: SAMPLE_ANTHROPIC_MD,
                pricing_sync.DEEPSEEK_PRICING_URL: SAMPLE_DEEPSEEK_MD,
                pricing_sync.MODELS_DEV_URL: SAMPLE_MODELS_DEV,
            }
            return mapping[url]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pricing_path = tmp_path / "pricing.json"
            overrides_path = tmp_path / "pricing.overrides.json"
            now_dt = datetime(2026, 12, 18, 15, 0, 0, tzinfo=IST)

            # First run: missing -> fetches and writes
            synced = pricing_sync.ensure_pricing_synced(
                pricing_path=pricing_path, now_dt=now_dt, fetcher=fake_fetch, quiet=True
            )
            self.assertTrue(synced)
            data = json.loads(pricing_path.read_text(encoding="utf-8"))
            # Official OpenAI rate ($2.00) must beat models.dev test value ($99.00)
            self.assertEqual(data["gpt-6.2-sol"]["input_per_1m"], 2.0)
            # Third-party fallback from models.dev is still included
            self.assertEqual(data["qwen/qwen3.8-27b"]["input_per_1m"], 0.25)

            # Within 24h TTL: skips network fetch
            synced_again = pricing_sync.ensure_pricing_synced(
                pricing_path=pricing_path,
                now_dt=now_dt + timedelta(hours=12),
                fetcher=lambda *_: (_ for _ in ()).throw(AssertionError("should not fetch")),
                quiet=True,
            )
            self.assertFalse(synced_again)

            # After 24h TTL: fetches again
            synced_stale = pricing_sync.ensure_pricing_synced(
                pricing_path=pricing_path,
                now_dt=now_dt + timedelta(hours=25),
                fetcher=fake_fetch,
                quiet=True,
            )
            self.assertTrue(synced_stale)

            # Overrides file takes precedence over synced pricing.json
            overrides_path.write_text(
                json.dumps({"gpt-6.2-sol": {"input_per_1m": 0.0, "output_per_1m": 0.0}}),
                encoding="utf-8",
            )
            loaded = report_utils.load_pricing(pricing_path=pricing_path, overrides_path=overrides_path)
            self.assertEqual(loaded["gpt-6.2-sol"]["input_per_1m"], 0.0)
            self.assertEqual(loaded["gemini-4-hydrogen"]["input_per_1m"], 1.5)

    def test_lookup_model_rate_boundary_and_provider_prefix(self):
        pricing = {
            "gpt-6": {"input_per_1m": 9.0, "cached_input_per_1m": 1.0, "cache_write_per_1m": 0.0, "output_per_1m": 9.0},
            "gemini-4-hydrogen": {"input_per_1m": 1.5, "cached_input_per_1m": 0.075, "cache_write_per_1m": 0.0, "output_per_1m": 7.5},
        }
        self.assertIsNotNone(report_utils.lookup_model_rate("gemini-4-hydrogen-xhigh", pricing))
        self.assertIsNotNone(report_utils.lookup_model_rate("google/gemini-4-hydrogen", pricing))
        self.assertIsNone(report_utils.lookup_model_rate("gpt-60-beta", pricing))

    def test_offline_cli_graceful_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            missing_pricing = tmp_path / "pricing.json"
            codex_home = tmp_path / ".codex"
            ag_home = tmp_path / ".ag"
            oc_db = tmp_path / "opencode.db"
            reports_dir = tmp_path / "reports"

            err_buf = io.StringIO()
            out_buf = io.StringIO()
            with mock.patch.object(report_utils, "DEFAULT_PRICING_PATH", missing_pricing), \
                 mock.patch.object(pricing_sync, "_fetch_text", side_effect=urllib.error.URLError("offline")), \
                 redirect_stderr(err_buf), \
                 redirect_stdout(out_buf):
                token_analytics.main(
                    argv=[
                        "2026-12-18",
                        "--codex-home", str(codex_home),
                        "--antigravity-home", str(ag_home),
                        "--opencode-db", str(oc_db),
                    ],
                    reports_dir=reports_dir,
                    now_dt=datetime(2026, 12, 18, 15, 0, 0, tzinfo=IST),
                )
            self.assertIn("pricing sync skipped", err_buf.getvalue().lower())
            self.assertIn("No model calls recorded on 2026-12-18.", out_buf.getvalue())
            self.assertFalse(missing_pricing.exists())


if __name__ == "__main__":
    unittest.main()
