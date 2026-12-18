#!/usr/bin/env python3
"""Fetch and cache model token pricing (USD per 1M tokens) from official docs."""

import argparse
import concurrent.futures
import html
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_PRICING_PATH = BASE_DIR / "pricing.json"
DEFAULT_TTL_HOURS = 24
DEFAULT_TIMEOUT_SECS = 8

OPENAI_PRICING_URL = "https://developers.openai.com/api/docs/pricing.md"
GEMINI_PRICING_URL = "https://ai.google.dev/gemini-api/docs/pricing.md.txt"
ANTHROPIC_PRICING_URL = "https://docs.anthropic.com/en/docs/about-claude/pricing.md"
DEEPSEEK_PRICING_URL = "https://api-docs.deepseek.com/quick_start/pricing.md"
MODELS_DEV_URL = "https://models.dev/api.json"

USER_AGENT = "codex-token-analytics/1.0"


def _fetch_text(url, timeout=DEFAULT_TIMEOUT_SECS):
    """Fetch UTF-8 text from an HTTPS endpoint."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _parse_usd(cell_text):
    """Extract first USD float from a cell like '$2.00 / MTok', or None for '-'/'N/A'."""
    if not cell_text:
        return None
    cleaned = html.unescape(re.sub(r"<[^>]+>", " ", str(cell_text))).strip()
    if cleaned.lower() in ("-", "—", "n/a", "not available", "none", ""):
        return None
    if cleaned.lower().startswith("free"):
        return 0.0
    m = re.search(r"\$\s*([0-9]+(?:\.[0-9]+)?)", cleaned)
    return float(m.group(1)) if m else None


def _strip_md_markup(text):
    """Remove HTML tags, anchors, Markdown links, and footnote markers from table text."""
    text = re.sub(r"<a\b[^>]*>.*?</a>", "", text)
    text = re.sub(r"<sup\b[^>]*>.*?</sup>", "", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = html.unescape(text)
    return " ".join(text.split())


def _split_md_row(line):
    """Split a Markdown pipe-table row into trimmed cell strings."""
    stripped = line.strip()
    if not stripped.startswith("|"):
        return None
    if stripped.endswith("|"):
        stripped = stripped[1:-1]
    else:
        stripped = stripped[1:]
    return [c.strip() for c in stripped.split("|")]


def _is_md_separator(cells):
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c != "")


def _make_rate(in_val, out_val, cached_val=None, write_val=None):
    if in_val is None or out_val is None:
        return None
    return {
        "input_per_1m": round(float(in_val), 6),
        "cached_input_per_1m": round(float(in_val if cached_val is None else cached_val), 6),
        "cache_write_per_1m": round(float(0.0 if write_val is None else write_val), 6),
        "output_per_1m": round(float(out_val), 6),
    }


def parse_openai_pricing_md(text):
    """Parse OpenAI Standard-tier text token rates from developers.openai.com pricing.md."""
    rates = {}
    lines = text.splitlines()
    tier = None
    i = 0

    tier_names = {"standard", "fast", "ultrafast", "batch", "flex", "priority"}
    skip_categories = {"embedding", "moderation"}

    while i < len(lines):
        stripped = lines[i].strip()
        heading_clean = stripped.lstrip("#").strip().lower()
        if heading_clean in tier_names:
            tier = heading_clean
            i += 1
            continue

        cells = _split_md_row(stripped)
        if tier == "standard" and cells and i + 1 < len(lines):
            sep_cells = _split_md_row(lines[i + 1])
            if _is_md_separator(sep_cells):
                headers = [_strip_md_markup(h).lower() for h in cells]
                i += 2
                col_idx = {h: idx for idx, h in enumerate(headers)}
                has_model = "model" in col_idx
                is_finetune = "training" in col_idx
                is_modality = "modality" in col_idx or "use case" in col_idx

                while i < len(lines):
                    rcells = _split_md_row(lines[i])
                    if not rcells:
                        break
                    i += 1
                    if not (has_model and not is_finetune and not is_modality):
                        continue
                    if len(rcells) < len(headers):
                        continue

                    if "category" in col_idx:
                        cat = _strip_md_markup(rcells[col_idx["category"]]).lower()
                        if any(sk in cat for sk in skip_categories):
                            continue

                    raw_model = _strip_md_markup(rcells[col_idx["model"]])
                    low_model = raw_model.lower()
                    if "(long context)" in low_model:
                        continue
                    clean_model = re.sub(
                        r"\s*\((?:short context|<\s*\d+k context length)\)\s*$",
                        "",
                        raw_model,
                        flags=re.IGNORECASE,
                    ).strip()
                    if not clean_model or " " in clean_model:
                        continue

                    in_col = col_idx.get("short context input", col_idx.get("input"))
                    out_col = col_idx.get("short context output", col_idx.get("output"))
                    cached_col = col_idx.get("short context cached input", col_idx.get("cached input"))
                    write_col = col_idx.get("short context 30m write", col_idx.get("30m write"))
                    if in_col is None or out_col is None:
                        continue

                    in_val = _parse_usd(rcells[in_col])
                    out_val = _parse_usd(rcells[out_col])
                    cached_val = _parse_usd(rcells[cached_col]) if cached_col is not None else None
                    write_val = _parse_usd(rcells[write_col]) if write_col is not None else None
                    rate = _make_rate(in_val, out_val, cached_val=cached_val, write_val=write_val)
                    if rate is not None and clean_model not in rates:
                        rates[clean_model] = rate
                continue

        i += 1
    return rates


class _HTMLTableParser(HTMLParser):
    """Lightweight stdlib HTML table extractor returning tables -> rows -> cells."""

    def __init__(self):
        super().__init__()
        self.tables = []
        self._cur_table = None
        self._cur_row = None
        self._cur_cell = None

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t == "table":
            self._cur_table = []
        elif t == "tr" and self._cur_table is not None:
            self._cur_row = []
        elif t in ("th", "td") and self._cur_row is not None:
            self._cur_cell = []

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("th", "td") and self._cur_cell is not None:
            raw = "".join(self._cur_cell)
            lines = [" ".join(ln.split()) for ln in raw.splitlines()]
            self._cur_row.append("\n".join(ln for ln in lines if ln))
            self._cur_cell = None
        elif t == "tr" and self._cur_row is not None:
            if self._cur_row:
                self._cur_table.append(self._cur_row)
            self._cur_row = None
        elif t == "table" and self._cur_table is not None:
            self.tables.append(self._cur_table)
            self._cur_table = None

    def handle_data(self, data):
        if self._cur_cell is not None:
            self._cur_cell.append(data)


def _parse_human_date(text):
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _pick_gemini_cell_price(cell_text, today):
    """Pick the active standard text/<=200k USD rate from a Gemini pricing table cell."""
    if not cell_text:
        return None
    raw_lines = [ln.strip() for ln in cell_text.splitlines() if ln.strip()]
    candidates = []
    for ln in raw_lines:
        low = ln.lower()
        if any(skip in low for skip in ("storage price", "per hour", "/ hour", "prompts >", "(audio", "(video", "(image")):
            continue
        usd = _parse_usd(ln)
        if usd is None:
            continue

        active = True
        m_through = re.search(r"\bthrough\s+([A-Za-z]+\s+\d{1,2},\s*\d{4})", ln, re.I)
        if m_through:
            dt = _parse_human_date(m_through.group(1))
            if dt and today > dt:
                active = False
        m_start = re.search(r"\bstarting\s+([A-Za-z]+\s+\d{1,2},\s*\d{4})", ln, re.I)
        if m_start:
            dt = _parse_human_date(m_start.group(1))
            if dt and today < dt:
                active = False

        score = 0
        if active:
            score += 10
        if "<= 200k" in low or "text" in low:
            score += 3
        candidates.append((score, usd))

    if not candidates:
        return None
    candidates.sort(key=lambda x: -x[0])
    return candidates[0][1]


def parse_gemini_pricing_md(text, today=None):
    """Parse Google Gemini Standard Paid-Tier pricing from ai.google.dev pricing.md.txt."""
    today = today or date.today()
    rates = {}
    sections = re.split(r"(?m)^##\s+", text)

    for sec in sections[1:]:
        first_line, _, rest = sec.partition("\n")
        if first_line.strip().lower().startswith(("pricing for", "notes")):
            continue

        std_match = re.search(r"(?m)^Standard\s*$", rest)
        if not std_match:
            continue

        intro = rest[: std_match.start()]
        model_ids = re.findall(r"`([a-z0-9][a-z0-9._-]+)`", intro)
        if not model_ids:
            continue

        after_std = rest[std_match.end() :]
        tbl_match = re.search(r"<table>.*?</table>", after_std, flags=re.DOTALL | re.IGNORECASE)
        if not tbl_match:
            continue

        parser = _HTMLTableParser()
        parser.feed(tbl_match.group(0))
        if not parser.tables or not parser.tables[0]:
            continue

        table = parser.tables[0]
        headers = [h.lower() for h in table[0]]
        paid_idx = next((idx for idx, h in enumerate(headers) if "paid tier" in h), None)
        if paid_idx is None:
            continue

        in_val = None
        out_val = None
        cached_val = None
        for row in table[1:]:
            if len(row) <= paid_idx:
                continue
            feat = row[0].lower()
            val_cell = row[paid_idx]
            if feat.startswith("input price") and in_val is None:
                in_val = _pick_gemini_cell_price(val_cell, today)
            elif feat.startswith("output price") and out_val is None:
                out_val = _pick_gemini_cell_price(val_cell, today)
            elif feat.startswith("context caching price") and cached_val is None:
                cached_val = _pick_gemini_cell_price(val_cell, today)

        rate = _make_rate(in_val, out_val, cached_val=cached_val)
        if rate is not None:
            for mid in model_ids:
                rates.setdefault(mid, rate)
    return rates


def _anthropic_model_aliases(display_name):
    """Normalize 'Claude Opus 5.5' -> ['claude-opus-5.5', 'claude-opus-5-5']."""
    cleaned = _strip_md_markup(display_name)
    cleaned = re.sub(r"\s*\([^)]*\)\s*", " ", cleaned).strip()
    slug_dot = re.sub(r"[^a-z0-9.]+", "-", cleaned.lower()).strip("-")
    if not slug_dot:
        return []
    aliases = [slug_dot]
    slug_dash = slug_dot.replace(".", "-")
    if slug_dash != slug_dot:
        aliases.append(slug_dash)
    return aliases


def parse_anthropic_pricing_md(text):
    """Parse Anthropic Claude model rates from docs.anthropic.com pricing.md."""
    rates = {}
    lines = text.splitlines()
    in_section = False
    i = 0

    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("## "):
            in_section = stripped.lower().startswith("## model pricing")
            i += 1
            continue

        cells = _split_md_row(stripped)
        if in_section and cells and i + 1 < len(lines):
            sep_cells = _split_md_row(lines[i + 1])
            if _is_md_separator(sep_cells):
                headers = [_strip_md_markup(h).lower() for h in cells]
                col_idx = {h: idx for idx, h in enumerate(headers)}
                i += 2
                if "model" in col_idx and "base input tokens" in col_idx and "output tokens" in col_idx:
                    while i < len(lines):
                        rcells = _split_md_row(lines[i])
                        if not rcells:
                            break
                        i += 1
                        if len(rcells) < len(headers):
                            continue
                        raw_model = _strip_md_markup(rcells[col_idx["model"]])
                        if "for prompts over" in raw_model.lower():
                            continue
                        in_val = _parse_usd(rcells[col_idx["base input tokens"]])
                        out_val = _parse_usd(rcells[col_idx["output tokens"]])
                        w5_col = col_idx.get("5m cache writes")
                        hit_col = col_idx.get("cache hits and refreshes")
                        write_val = _parse_usd(rcells[w5_col]) if w5_col is not None else None
                        cached_val = _parse_usd(rcells[hit_col]) if hit_col is not None else None
                        rate = _make_rate(in_val, out_val, cached_val=cached_val, write_val=write_val)
                        if rate is not None:
                            for alias in _anthropic_model_aliases(raw_model):
                                rates.setdefault(alias, rate)
                    break
        i += 1
    return rates


def parse_deepseek_pricing_md(text):
    """Parse DeepSeek standard PEAK model rates and footnote aliases from pricing.md."""
    rates = {}
    lines = text.splitlines()
    in_details = False
    model_names = []
    cols_data = {}

    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("## "):
            in_details = "model details" in stripped.lower()
            i += 1
            continue

        cells = _split_md_row(stripped)
        if in_details and cells and i + 1 < len(lines):
            sep_cells = _split_md_row(lines[i + 1])
            if _is_md_separator(sep_cells) and len(cells) >= 4:
                model_names = [
                    re.sub(r"\(\d+\)$", "", _strip_md_markup(c)).strip() for c in cells[3:]
                ]
                for mn in model_names:
                    cols_data[mn] = {}
                i += 2
                while i < len(lines):
                    rcells = _split_md_row(lines[i])
                    if not rcells or len(rcells) < 3 + len(model_names):
                        break
                    i += 1
                    metric = _strip_md_markup(rcells[1]).upper()
                    sub = _strip_md_markup(rcells[2]).upper()
                    if "CACHE HIT" in metric and sub == "PEAK":
                        for idx, mn in enumerate(model_names):
                            cols_data[mn]["cached"] = _parse_usd(rcells[3 + idx])
                    elif "CACHE MISS" in metric and sub == "PEAK":
                        for idx, mn in enumerate(model_names):
                            cols_data[mn]["input"] = _parse_usd(rcells[3 + idx])
                    elif "OUTPUT TOKENS" in metric and sub == "PEAK":
                        for idx, mn in enumerate(model_names):
                            cols_data[mn]["output"] = _parse_usd(rcells[3 + idx])
                break
        i += 1

    for mn, vals in cols_data.items():
        rate = _make_rate(vals.get("input"), vals.get("output"), cached_val=vals.get("cached"))
        if rate is not None and mn:
            rates[mn] = rate

    # Extract legacy model aliases referenced in footnote (1) (e.g. deepseek-v4-flash)
    if "deepseek-flash" in rates:
        m_fn = re.search(r"(?m)^\(1\)\s*(.+)$", text)
        if m_fn:
            for alias in re.findall(r"`([a-z0-9._-]+)`", m_fn.group(1)):
                rates.setdefault(alias, rates["deepseek-flash"])
    return rates


def parse_models_dev_json(raw_text, existing_models):
    """Extract fallback rates from models.dev/api.json without overwriting official docs."""
    rates = {}
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return rates
    if not isinstance(data, dict):
        return rates

    for prov in data.values():
        if not isinstance(prov, dict):
            continue
        models = prov.get("models")
        if not isinstance(models, dict):
            continue
        for mid, info in models.items():
            if not isinstance(info, dict) or mid in existing_models or mid in rates:
                continue
            cost = info.get("cost")
            if not isinstance(cost, dict):
                continue
            rate = _make_rate(
                cost.get("input"),
                cost.get("output"),
                cached_val=cost.get("cache_read"),
                write_val=cost.get("cache_write"),
            )
            if rate is not None:
                rates[str(mid)] = rate
    return rates


def is_pricing_stale(pricing_path=None, ttl_hours=DEFAULT_TTL_HOURS, now_dt=None):
    """Return True if pricing_path does not exist or is older than ttl_hours."""
    path = Path(pricing_path) if pricing_path else DEFAULT_PRICING_PATH
    if not path.exists():
        return True
    now_dt = now_dt or datetime.now().astimezone()
    ttl_delta = timedelta(hours=ttl_hours)

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        meta = data.get("_meta") if isinstance(data, dict) else None
        fetched_at = meta.get("fetched_at") if isinstance(meta, dict) else None
        if isinstance(fetched_at, str) and fetched_at:
            dt = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=now_dt.tzinfo)
            return (now_dt - dt.astimezone(now_dt.tzinfo)) >= ttl_delta
    except (OSError, json.JSONDecodeError, ValueError):
        return True

    try:
        mtime_dt = datetime.fromtimestamp(path.stat().st_mtime, tz=now_dt.tzinfo)
        return (now_dt - mtime_dt) >= ttl_delta
    except OSError:
        return True


def _write_json_atomic(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".pricing_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def sync_pricing(
    pricing_path=None,
    timeout=DEFAULT_TIMEOUT_SECS,
    include_models_dev=True,
    ttl_hours=DEFAULT_TTL_HOURS,
    now_dt=None,
    fetcher=None,
):
    """Fetch latest official pricing (+ optional models.dev fallback) and write pricing.json."""
    path = Path(pricing_path) if pricing_path else DEFAULT_PRICING_PATH
    now_dt = now_dt or datetime.now().astimezone()
    fetch_fn = fetcher or _fetch_text

    targets = [
        ("openai", OPENAI_PRICING_URL, parse_openai_pricing_md),
        ("gemini", GEMINI_PRICING_URL, lambda txt: parse_gemini_pricing_md(txt, today=now_dt.date())),
        ("anthropic", ANTHROPIC_PRICING_URL, parse_anthropic_pricing_md),
        ("deepseek", DEEPSEEK_PRICING_URL, parse_deepseek_pricing_md),
    ]
    if include_models_dev:
        targets.append(("models_dev", MODELS_DEV_URL, None))

    raw_results = {}
    errors = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(targets)) as pool:
        future_map = {
            pool.submit(fetch_fn, url, timeout): (name, url, parser_fn)
            for name, url, parser_fn in targets
        }
        for fut in concurrent.futures.as_completed(future_map):
            name, url, _ = future_map[fut]
            try:
                raw_results[name] = fut.result()
            except Exception as exc:
                errors[name] = str(exc)

    official_rates = {}
    succeeded = []
    for name, _, parser_fn in targets:
        if parser_fn is None or name not in raw_results:
            continue
        parsed = parser_fn(raw_results[name])
        if parsed:
            official_rates.update(parsed)
            succeeded.append(name)
        else:
            errors[name] = "parsed 0 model entries"

    merged_rates = dict(official_rates)
    if include_models_dev and "models_dev" in raw_results:
        fallback = parse_models_dev_json(raw_results["models_dev"], merged_rates)
        if fallback:
            merged_rates.update(fallback)
            succeeded.append("models_dev")

    if not merged_rates:
        raise RuntimeError(
            "Unable to fetch pricing from any source: "
            + "; ".join(f"{k}={v}" for k, v in sorted(errors.items()))
        )

    payload = {
        "_meta": {
            "fetched_at": now_dt.isoformat(),
            "ttl_hours": ttl_hours,
            "sources": succeeded,
            "failed_sources": errors,
            "model_count": len(merged_rates),
        }
    }
    for model_name in sorted(merged_rates):
        payload[model_name] = merged_rates[model_name]

    _write_json_atomic(path, payload)
    return payload["_meta"]


def ensure_pricing_synced(
    pricing_path=None,
    force=False,
    ttl_hours=DEFAULT_TTL_HOURS,
    timeout=DEFAULT_TIMEOUT_SECS,
    include_models_dev=True,
    now_dt=None,
    fetcher=None,
    quiet=False,
):
    """Ensure pricing.json exists and is fresh; returns True if synced now, False otherwise."""
    path = Path(pricing_path) if pricing_path else DEFAULT_PRICING_PATH
    now_dt = now_dt or datetime.now().astimezone()
    if not force and not is_pricing_stale(path, ttl_hours=ttl_hours, now_dt=now_dt):
        return False

    try:
        meta = sync_pricing(
            pricing_path=path,
            timeout=timeout,
            include_models_dev=include_models_dev,
            ttl_hours=ttl_hours,
            now_dt=now_dt,
            fetcher=fetcher,
        )
        if not quiet:
            print(
                f"Synced pricing for {meta['model_count']} models -> {path}",
                file=sys.stderr,
            )
        return True
    except Exception as exc:
        if force:
            raise
        if not quiet:
            print(
                f"Warning: pricing sync skipped ({exc}); continuing with local cache.",
                file=sys.stderr,
            )
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Fetch latest model pricing from official docs into pricing.json."
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_PRICING_PATH),
        help="Destination JSON path (default: pricing.json in project root).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force refresh even if pricing.json is fresher than --ttl-hours.",
    )
    parser.add_argument(
        "--ttl-hours",
        type=float,
        default=DEFAULT_TTL_HOURS,
        help="Cache freshness TTL in hours (default: 24).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECS,
        help="Per-source HTTP timeout in seconds (default: 8).",
    )
    parser.add_argument(
        "--no-models-dev",
        action="store_true",
        help="Use only the four official vendor docs (skip models.dev fallback).",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    out_path = Path(args.output)
    if not args.force and not is_pricing_stale(out_path, ttl_hours=args.ttl_hours):
        print(f"Pricing cache {out_path} is up to date (< {args.ttl_hours}h old). Use --force to refresh.")
        return

    meta = sync_pricing(
        pricing_path=out_path,
        timeout=args.timeout,
        include_models_dev=not args.no_models_dev,
        ttl_hours=args.ttl_hours,
    )
    print(f"Synced {meta['model_count']} models into {out_path} from: {', '.join(meta['sources'])}")
    if meta["failed_sources"]:
        print("Partial failures:", meta["failed_sources"], file=sys.stderr)


if __name__ == "__main__":
    main()
