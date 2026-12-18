#!/usr/bin/env python3
"""Shared parsing, aggregation, pricing, formatting, and export helpers."""

import argparse
import calendar
import csv
import io
import json
from datetime import date, datetime, timedelta
from pathlib import Path

KEYS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)
BASE_DIR = Path(__file__).resolve().parent
REPORTS_DIR = BASE_DIR / "reports"
DEFAULT_PRICING_PATH = BASE_DIR / "pricing.json"
DEFAULT_OVERRIDES_PATH = BASE_DIR / "pricing.overrides.json"


def int_val(mapping, key):
    """Safely coerce a dict field to int, defaulting missing/None values to 0."""
    return int(mapping.get(key) or 0)


def empty_totals():
    """Return a zeroed token counter dict."""
    return {k: 0 for k in KEYS}


def add_totals(dst, src):
    """Accumulate src token counts into dst in place."""
    for k in KEYS:
        dst[k] += int_val(src, k)


def pick_primary_model(models_map):
    """Return the single model used or the one with the largest input_tokens."""
    if not models_map:
        return "?"
    if len(models_map) == 1:
        return next(iter(models_map))
    return max(models_map.items(), key=lambda kv: kv[1].get("input_tokens", 0))[0]


def parse_local_dt(ts_str, local_tz=None):
    """Parse an ISO-8601 / RFC-3339 timestamp string into local_tz (or system local)."""
    if not ts_str or not isinstance(ts_str, str):
        return None
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        if dt.tzinfo:
            return dt.astimezone(local_tz) if local_tz else dt.astimezone()
        return dt.replace(tzinfo=local_tz) if local_tz else dt
    except ValueError:
        return None


def clip(text, width=32):
    """Normalize whitespace and truncate text to fit fixed-width columns."""
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: width - 1] + "…"


def format_chat_label(project, title, suffix="", width=32):
    """Build a 'project / title' label while always preserving any trailing suffix tag."""
    base = f"{' '.join(str(project).split())} / {' '.join(str(title).split())}"
    if not suffix:
        return clip(base, width)
    if len(base) + len(suffix) <= width:
        return base + suffix
    avail = max(1, width - len(suffix))
    return clip(base, avail) + suffix


def resolve_date_range(date_arg=None, from_arg=None, to_arg=None, days=None, month_arg=None, today=None):
    """Resolve CLI date flags into an inclusive (start_date, end_date) tuple."""
    today = today or datetime.now().astimezone().date()

    explicit_flags = sum(
        bool(x is not None) for x in (date_arg, days, month_arg)
    ) + (1 if (from_arg is not None or to_arg is not None) else 0)
    if explicit_flags > 1:
        raise ValueError("Specify only one of positional date, --days, --month, or --from/--to.")

    if date_arg is not None:
        d = date.fromisoformat(date_arg)
        return d, d

    if days is not None:
        if days < 1:
            raise ValueError("--days must be at least 1.")
        return today - timedelta(days=days - 1), today

    if month_arg is not None:
        parts = month_arg.split("-")
        if len(parts) != 2:
            raise ValueError("--month must be in YYYY-MM format.")
        year, month = int(parts[0]), int(parts[1])
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, 1), date(year, month, last_day)

    if from_arg is not None or to_arg is not None:
        start_d = date.fromisoformat(from_arg) if from_arg else date.fromisoformat(to_arg)
        end_d = date.fromisoformat(to_arg) if to_arg else today
        if start_d > end_d:
            raise ValueError(f"Start date {start_d.isoformat()} is after end date {end_d.isoformat()}.")
        return start_d, end_d

    return today, today


def add_common_cli_args(parser, include_source=False):
    """Register shared date-range, filter, export, and storage CLI options."""
    parser.add_argument(
        "date",
        nargs="?",
        help="Single local date to report (YYYY-MM-DD, defaults to today).",
    )
    parser.add_argument("--from", dest="from_date", help="Start date (YYYY-MM-DD) for range reports.")
    parser.add_argument("--to", dest="to_date", help="End date (YYYY-MM-DD) for range reports.")
    parser.add_argument("--days", type=int, help="Report the last N days ending today (inclusive).")
    parser.add_argument("--month", help="Report an entire month (YYYY-MM).")
    if include_source:
        parser.add_argument(
            "--source",
            choices=("all", "codex", "antigravity", "opencode"),
            default="all",
            help="Which tool logs to include (default: all).",
        )
    parser.add_argument("--project", help="Filter chats whose project name contains this text.")
    parser.add_argument("--model", help="Filter chats using a model containing this text.")
    parser.add_argument(
        "--merge-subagents",
        action="store_true",
        help="Roll subagent token usage into their parent conversation on the same day.",
    )
    parser.add_argument(
        "--detailed",
        action="store_true",
        help="Include per-chat rows in multi-day range reports.",
    )
    parser.add_argument(
        "--format",
        dest="output_format",
        choices=("txt", "md", "csv", "json"),
        default="txt",
        help="Output and saved snapshot format (default: txt).",
    )
    parser.add_argument(
        "--pricing",
        help="Optional path to JSON file mapping model names to USD rates per 1M tokens.",
    )
    parser.add_argument(
        "--sync-pricing",
        action="store_true",
        help="Fetch latest official pricing into pricing.json before running.",
    )
    parser.add_argument(
        "--no-pricing-sync",
        action="store_true",
        help="Skip automatic pricing.json fetch/refresh on startup.",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="Print the report without writing a snapshot file to reports/.",
    )


def build_arg_parser(
    description,
    include_source=False,
    include_codex_home=False,
    include_ag_home=False,
    include_opencode_db=False,
):
    """Create an ArgumentParser with shared analytics flags."""
    parser = argparse.ArgumentParser(description=description)
    add_common_cli_args(parser, include_source=include_source)
    if include_codex_home:
        parser.add_argument("--codex-home", help="Override CODEX_HOME directory (default: ~/.codex).")
    if include_ag_home:
        parser.add_argument(
            "--antigravity-home",
            help="Override ANTIGRAVITY_HOME directory (default: ~/.gemini/antigravity-cli).",
        )
    if include_opencode_db:
        parser.add_argument(
            "--opencode-db",
            help="Override OpenCode SQLite DB path (default: ~/.local/share/opencode/opencode.db).",
        )
    return parser


def _parse_pricing_dict(raw):
    rates = {}
    if not isinstance(raw, dict):
        return rates
    for model_name, cfg in raw.items():
        if str(model_name).startswith("_") or not isinstance(cfg, dict):
            continue
        in_rate = cfg.get("input_per_1m")
        out_rate = cfg.get("output_per_1m")
        if in_rate is None and out_rate is None:
            continue
        in_val = float(in_rate or 0.0)
        cached_val = float(cfg["cached_input_per_1m"]) if cfg.get("cached_input_per_1m") is not None else in_val
        write_val = float(cfg["cache_write_per_1m"]) if cfg.get("cache_write_per_1m") is not None else 0.0
        out_val = float(out_rate or 0.0)
        rates[str(model_name)] = {
            "input_per_1m": in_val,
            "cached_input_per_1m": cached_val,
            "cache_write_per_1m": write_val,
            "output_per_1m": out_val,
        }
    return rates


def _read_pricing_file(path):
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to read pricing config {path}: {exc}") from exc
    return _parse_pricing_dict(raw)


def load_pricing(pricing_path=None, overrides_path=None):
    """Load per-1M-token USD pricing from JSON and apply optional overrides."""
    path = Path(pricing_path) if pricing_path else DEFAULT_PRICING_PATH
    rates = _read_pricing_file(path)

    if overrides_path is not None:
        rates.update(_read_pricing_file(Path(overrides_path)))
    elif pricing_path is None:
        rates.update(_read_pricing_file(DEFAULT_OVERRIDES_PATH))
    return rates


def resolve_pricing_for_cli(args, now_dt=None):
    """Sync default pricing.json if missing/stale (unless disabled), then load pricing."""
    from pricing_sync import ensure_pricing_synced

    custom_path = getattr(args, "pricing", None)
    force_sync = bool(getattr(args, "sync_pricing", False))
    no_sync = bool(getattr(args, "no_pricing_sync", False))

    if custom_path:
        if force_sync and not no_sync:
            ensure_pricing_synced(pricing_path=custom_path, force=True, now_dt=now_dt)
        return load_pricing(custom_path)

    if not no_sync:
        ensure_pricing_synced(
            pricing_path=DEFAULT_PRICING_PATH,
            force=force_sync,
            now_dt=now_dt,
        )
    return load_pricing()


def lookup_model_rate(model_name, pricing):
    """Find exact, provider-stripped, or boundary-safe longest-prefix match."""
    if not pricing or not model_name or model_name == "?":
        return None
    candidates = [model_name]
    if "/" in model_name:
        candidates.append(model_name.split("/", 1)[1])

    for cand in candidates:
        if cand in pricing:
            return pricing[cand]

    for cand in candidates:
        matches = [
            k
            for k in pricing
            if cand.startswith(k)
            and (len(cand) == len(k) or cand[len(k)] in ("-", ".", ":", "@"))
        ]
        if matches:
            return pricing[max(matches, key=len)]
    return None


def compute_tokens_cost(totals, model_name, pricing):
    """Compute estimated USD cost for a single model's token totals, or None if unpriced."""
    rate = lookup_model_rate(model_name, pricing)
    if rate is None:
        return None
    fresh = max(0, int_val(totals, "input_tokens") - int_val(totals, "cached_input_tokens"))
    cached = int_val(totals, "cached_input_tokens")
    cache_write = int_val(totals, "cache_write_input_tokens")
    output = int_val(totals, "output_tokens")
    return (
        (fresh * rate["input_per_1m"])
        + (cached * rate["cached_input_per_1m"])
        + (cache_write * rate["cache_write_per_1m"])
        + (output * rate["output_per_1m"])
    ) / 1_000_000.0


def compute_row_cost(row, pricing):
    """Compute cost across a session's per-model buckets; falls back to reported_cost if > 0."""
    models_map = row.get("models")
    if not models_map:
        models_map = {row.get("model") or "?": row["totals"]}

    total_cost = 0.0
    priced_any = False
    unpriced = []
    for mname, mtotals in models_map.items():
        c = compute_tokens_cost(mtotals, mname, pricing) if pricing else None
        if c is not None:
            total_cost += c
            priced_any = True
        elif mtotals.get("reported_cost"):
            total_cost += float(mtotals["reported_cost"])
            priced_any = True
        elif pricing and mname and mname != "?":
            unpriced.append(mname)

    if not priced_any and row.get("reported_cost"):
        total_cost = float(row["reported_cost"])
        priced_any = True

    return (total_cost if priced_any else None), unpriced


def format_cost(cost_val):
    """Format USD cost compactly for tables."""
    if cost_val is None:
        return "-"
    if cost_val < 0.01 and cost_val > 0:
        return f"${cost_val:.4f}"
    return f"${cost_val:.2f}"


def merge_subagents(rows):
    """Roll subagent rows into matching parent conversation rows on the same date and source."""
    parents = {}
    ordered = []
    pending_children = []

    for row in rows:
        cloned = dict(row)
        cloned["totals"] = dict(row["totals"])
        cloned["models"] = {m: dict(v) for m, v in (row.get("models") or {}).items()}
        if cloned.get("is_subagent") and cloned.get("parent_id"):
            pending_children.append(cloned)
        else:
            key = (cloned["date"], cloned["source"], cloned["session_id"])
            parents[key] = cloned
            ordered.append(cloned)

    unmatched = []
    for child in pending_children:
        pkey = (child["date"], child["source"], child["parent_id"])
        parent = parents.get(pkey)
        if parent is None:
            unmatched.append(child)
            continue
        parent["calls"] += child["calls"]
        add_totals(parent["totals"], child["totals"])
        for mname, mtotals in child["models"].items():
            target = parent["models"].setdefault(mname, {**empty_totals(), "calls": 0})
            target["calls"] += mtotals.get("calls", 0)
            add_totals(target, mtotals)
            if mtotals.get("reported_cost"):
                target["reported_cost"] = target.get("reported_cost", 0.0) + float(mtotals["reported_cost"])
        if child.get("reported_cost"):
            parent["reported_cost"] = parent.get("reported_cost", 0.0) + float(child["reported_cost"])
        if child["first_dt"] < parent["first_dt"]:
            parent["first_dt"] = child["first_dt"]
        if child["last_dt"] > parent["last_dt"]:
            parent["last_dt"] = child["last_dt"]
        parent["peak_context_tokens"] = max(
            parent.get("peak_context_tokens", 0), child.get("peak_context_tokens", 0)
        )
        parent["context_window"] = max(
            parent.get("context_window", 0), child.get("context_window", 0)
        )
        parent["merged_subagents"] = parent.get("merged_subagents", 0) + 1

    for parent in ordered:
        n_sub = parent.get("merged_subagents", 0)
        if n_sub:
            parent["label"] = format_chat_label(
                parent["project"], parent["title"], suffix=f" (+{n_sub} sub)"
            )

    combined = ordered + unmatched
    return sorted(combined, key=lambda r: (r["date"], r["first_dt"]))


def filter_rows(rows, project=None, model=None):
    """Filter session rows by case-insensitive project and/or model substring."""
    out = rows
    if project:
        needle = project.lower()
        out = [r for r in out if needle in (r.get("project") or "").lower()]
    if model:
        needle = model.lower()
        out = [
            r
            for r in out
            if needle in (r.get("model") or "").lower()
            or any(needle in m.lower() for m in (r.get("models") or {}))
        ]
    return out


def compute_metrics(totals):
    """Derive fresh input, cache hit/miss percentages, and visible output tokens."""
    total_in = int_val(totals, "input_tokens")
    cached = int_val(totals, "cached_input_tokens")
    fresh = max(0, total_in - cached)
    hit_pct = (cached / total_in * 100.0) if total_in else 0.0
    miss_pct = (100.0 - hit_pct) if total_in else 0.0
    output = int_val(totals, "output_tokens")
    reasoning = int_val(totals, "reasoning_output_tokens")
    visible = max(0, output - reasoning)
    return {
        "total_in": total_in,
        "cached": cached,
        "fresh": fresh,
        "cache_write": int_val(totals, "cache_write_input_tokens"),
        "hit_pct": hit_pct,
        "miss_pct": miss_pct,
        "output": output,
        "reasoning": reasoning,
        "visible": visible,
    }


def _aggregate_groups(rows, key_fn, pricing=None):
    """Aggregate session rows into ordered group summaries using key_fn."""
    groups = {}
    for r in rows:
        gkey = key_fn(r)
        g = groups.get(gkey)
        if g is None:
            g = {
                "key": gkey,
                "chats": 0,
                "calls": 0,
                "totals": empty_totals(),
                "sources": set(),
                "peak_context_tokens": 0,
                "context_window": 0,
                "cost": 0.0,
                "has_cost": False,
            }
            groups[gkey] = g
        g["chats"] += 1
        g["calls"] += r["calls"]
        add_totals(g["totals"], r["totals"])
        g["sources"].add(r["source"])
        g["peak_context_tokens"] = max(g["peak_context_tokens"], r.get("peak_context_tokens", 0))
        g["context_window"] = max(g["context_window"], r.get("context_window", 0))
        rcost, _ = compute_row_cost(r, pricing)
        if rcost is not None:
            g["cost"] += rcost
            g["has_cost"] = True
    return list(groups.values())


def aggregate_by_model(rows, pricing=None):
    """Aggregate usage across per-model sub-buckets so multi-model chats attribute accurately."""
    groups = {}
    for r in rows:
        models_map = r.get("models") or {r.get("model") or "?": r["totals"]}
        for mname, mtotals in models_map.items():
            key = (r["source"], mname)
            g = groups.get(key)
            if g is None:
                g = {
                    "source": r["source"],
                    "model": mname,
                    "chats": 0,
                    "calls": 0,
                    "totals": empty_totals(),
                    "cost": None,
                }
                groups[key] = g
            g["chats"] += 1
            g["calls"] += mtotals.get("calls", r["calls"])
            add_totals(g["totals"], mtotals)
            c = compute_tokens_cost(mtotals, mname, pricing) if pricing else None
            if c is None and mtotals.get("reported_cost"):
                c = float(mtotals["reported_cost"])
            if c is not None:
                g["cost"] = (g["cost"] or 0.0) + c
    return sorted(groups.values(), key=lambda x: (-x["totals"]["input_tokens"], x["model"]))


def aggregate_by_project(rows, pricing=None):
    """Aggregate usage by project name."""
    groups = _aggregate_groups(rows, lambda r: r.get("project") or "?", pricing=pricing)
    return sorted(groups, key=lambda x: (-x["totals"]["input_tokens"], x["key"]))


def aggregate_by_source(rows, pricing=None):
    """Aggregate usage by tool source (codex / antigravity)."""
    groups = _aggregate_groups(rows, lambda r: r["source"], pricing=pricing)
    return sorted(groups, key=lambda x: (-x["totals"]["input_tokens"], x["key"]))


def aggregate_by_date(rows, pricing=None):
    """Aggregate usage by local date."""
    groups = _aggregate_groups(rows, lambda r: r["date"], pricing=pricing)
    return sorted(groups, key=lambda x: x["key"])


def _format_window(minutes):
    if not minutes:
        return "win"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def format_rate_limit_lines(rate_limits, local_tz):
    """Format latest Codex quota / rate-limit snapshots into human-readable lines."""
    if not rate_limits:
        return []
    lines = []
    for limit_id, entry in sorted(rate_limits.items()):
        rl = entry.get("snapshot") or {}
        ev_dt = entry.get("dt")
        plan = rl.get("plan_type")
        tag = f"{limit_id} / {plan}" if plan else str(limit_id)
        parts = []
        for bucket_key in ("primary", "secondary"):
            b = rl.get(bucket_key)
            if not isinstance(b, dict):
                continue
            wlabel = _format_window(b.get("window_minutes"))
            used = float(b.get("used_percent") or 0.0)
            resets_at = b.get("resets_at")
            reset_str = ""
            if resets_at:
                rdt = datetime.fromtimestamp(resets_at, tz=local_tz)
                reset_str = f" (resets {rdt.strftime('%Y-%m-%d %H:%M')})"
            parts.append(f"{wlabel}: {used:.1f}% used{reset_str}")

        credits_info = rl.get("credits")
        if isinstance(credits_info, dict):
            if credits_info.get("unlimited"):
                parts.append("credits: unlimited")
            elif credits_info.get("has_credits") and credits_info.get("balance") is not None:
                parts.append(f"credits: {credits_info['balance']}")
        if rl.get("spend_control_reached"):
            parts.append("SPEND CONTROL REACHED")
        if rl.get("rate_limit_reached_type"):
            parts.append(f"LIMIT REACHED ({rl['rate_limit_reached_type']})")

        if parts:
            as_of = f" (as of {ev_dt.strftime('%Y-%m-%d %H:%M')})" if ev_dt else ""
            lines.append(f"QUOTA  -> [{tag}] " + " | ".join(parts) + as_of)
    return lines


def _render_fixed_table(columns, data_rows, total_row=None):
    """Render an aligned ASCII pipe table from (label, width, align) column specs."""
    def fmt_cell(val, width, align):
        s = str(val)
        return f"{s:>{width}}" if align == ">" else f"{s:<{width}}"

    header = " | ".join(fmt_cell(label, width, align) for label, width, align in columns)
    sep = "-" * len(header)
    out = [header, sep]
    for row in data_rows:
        out.append(" | ".join(fmt_cell(val, width, align) for val, (_, width, align) in zip(row, columns)))
    if total_row is not None:
        out.append(sep)
        out.append(" | ".join(fmt_cell(val, width, align) for val, (_, width, align) in zip(total_row, columns)))
    return out


def _render_md_table(columns, data_rows, total_row=None):
    """Render a GitHub-Flavored Markdown table from the same column specs."""
    headers = "| " + " | ".join(label for label, _, _ in columns) + " |"
    aligns = "| " + " | ".join("---:" if align == ">" else ":---" for _, _, align in columns) + " |"
    out = [headers, aligns]
    for row in data_rows:
        out.append("| " + " | ".join(str(v).replace("|", "\\|") for v in row) + " |")
    if total_row is not None:
        out.append("| " + " | ".join(f"**{str(v).replace('|', chr(92) + '|')}**" if str(v) else "" for v in total_row) + " |")
    return out


def _source_tag(src):
    if src == "antigravity":
        return "agy"
    if src == "opencode":
        return "oc"
    return src


def _title_prefix(source_mode):
    if source_mode == "codex":
        return "Codex Token Report"
    if source_mode == "antigravity":
        return "Antigravity Token Report"
    if source_mode == "opencode":
        return "OpenCode Token Report"
    return "Codex + Antigravity + OpenCode Token Report"


def _summarize_unpriced(rows, pricing):
    if not pricing:
        return []
    missing = set()
    for r in rows:
        _, unpriced = compute_row_cost(r, pricing)
        missing.update(unpriced)
    return sorted(missing)


def format_report_text(
    rows,
    start_date,
    end_date,
    now_dt,
    sources_desc,
    source_mode="codex",
    skipped_zst=0,
    rate_limits=None,
    pricing=None,
    detailed=False,
    markdown=False,
):
    """Format single-day or multi-day report in plain text or Markdown."""
    tz_label = now_dt.tzname() or "local"
    local_tz = now_dt.tzinfo
    gen_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    is_single_day = start_date == end_date
    date_label = start_date.isoformat() if is_single_day else f"{start_date.isoformat()}..{end_date.isoformat()}"
    title_date = start_date.isoformat() if is_single_day else f"{start_date.isoformat()} to {end_date.isoformat()}"

    render_table = _render_md_table if markdown else _render_fixed_table
    lines = []
    if markdown:
        lines.append(f"# {_title_prefix(source_mode)} for {title_date} ({tz_label})")
        lines.append("")
        lines.append(f"- **Generated:** {gen_str} ({tz_label})")
        lines.append(f"- **Sources:** {sources_desc}")
        lines.append("")
    else:
        lines.append(f"{_title_prefix(source_mode)} for {title_date} ({tz_label})")
        lines.append(f"Generated: {gen_str} ({tz_label})")
        lines.append(f"Source: {sources_desc}")
        lines.append("")

    if not rows:
        if is_single_day:
            lines.append(f"No model calls recorded on {start_date.isoformat()}.")
        else:
            lines.append(f"No model calls recorded between {start_date.isoformat()} and {end_date.isoformat()}.")
        if skipped_zst:
            lines.append(f"(Note: skipped {skipped_zst} compressed .jsonl.zst file(s).)")
        for qline in format_rate_limit_lines(rate_limits, local_tz):
            lines.append(qline)
        return "\n".join(lines)

    pricing = pricing or {}
    row_costs = [compute_row_cost(r, pricing)[0] for r in rows]
    show_cost = any(c is not None for c in row_costs)
    show_src = source_mode == "all" or len({r["source"] for r in rows}) > 1

    grand = empty_totals()
    grand_calls = 0
    grand_cost = 0.0
    max_ctx_pct = 0.0
    for r, rc in zip(rows, row_costs):
        grand_calls += r["calls"]
        add_totals(grand, r["totals"])
        if rc is not None:
            grand_cost += rc
        if r.get("context_window") and r.get("peak_context_tokens"):
            max_ctx_pct = max(max_ctx_pct, r["peak_context_tokens"] / r["context_window"] * 100.0)

    gm = compute_metrics(grand)

    if is_single_day or detailed:
        cols = [("#", 2, ">")]
        if show_src:
            cols.append(("Src", 5, "<"))
        cols.extend([
            ("Date", 10, "<"),
            ("Time", 5, ">"),
            ("Project / Chat", 32, "<"),
            ("Model", 24, "<"),
            ("Calls", 5, ">"),
            ("Total In", 10, ">"),
            ("Cached(Hit)", 11, ">"),
            ("Fresh(Miss)", 11, ">"),
            ("Hit%", 6, ">"),
            ("Output", 8, ">"),
            ("Reason", 7, ">"),
        ])
        if show_cost:
            cols.append(("Cost", 8, ">"))

        table_rows = []
        for idx, (r, rc) in enumerate(zip(rows, row_costs), start=1):
            rm = compute_metrics(r["totals"])
            row_cells = [f"{idx}"]
            if show_src:
                row_cells.append(_source_tag(r["source"]))
            row_cells.extend([
                r["date"].isoformat(),
                r["first_dt"].strftime("%H:%M"),
                r["label"],
                clip(r.get("model") or "?", 24),
                f"{r['calls']:,}",
                f"{rm['total_in']:,}",
                f"{rm['cached']:,}",
                f"{rm['fresh']:,}",
                f"{rm['hit_pct']:.1f}%",
                f"{rm['output']:,}",
                f"{rm['reasoning']:,}",
            ])
            if show_cost:
                row_cells.append(format_cost(rc))
            table_rows.append(row_cells)

        total_label = f"TOTAL ({len(rows)} chat{'s' if len(rows) != 1 else ''})"
        total_cells = [""]
        if show_src:
            total_cells.append("")
        total_cells.extend([
            date_label if is_single_day else "TOTAL",
            "",
            total_label,
            "",
            f"{grand_calls:,}",
            f"{gm['total_in']:,}",
            f"{gm['cached']:,}",
            f"{gm['fresh']:,}",
            f"{gm['hit_pct']:.1f}%",
            f"{gm['output']:,}",
            f"{gm['reasoning']:,}",
        ])
        if show_cost:
            total_cells.append(format_cost(grand_cost))

        if markdown:
            lines.append("## Per-Chat Usage")
            lines.append("")
        lines.extend(render_table(cols, table_rows, total_cells))
    else:
        # Multi-day default: show daily trend table
        by_date = aggregate_by_date(rows, pricing=pricing)
        dcols = [
            ("Date", 10, "<"),
            ("Sources", 12, "<"),
            ("Chats", 5, ">"),
            ("Calls", 6, ">"),
            ("Total In", 12, ">"),
            ("Cached(Hit)", 12, ">"),
            ("Fresh(Miss)", 12, ">"),
            ("Hit%", 6, ">"),
            ("Output", 9, ">"),
            ("Reason", 8, ">"),
        ]
        if show_cost:
            dcols.append(("Cost", 8, ">"))

        drows = []
        for g in by_date:
            m = compute_metrics(g["totals"])
            srcs = "+".join(sorted(_source_tag(s) for s in g["sources"]))
            row_cells = [
                g["key"].isoformat(),
                srcs,
                f"{g['chats']:,}",
                f"{g['calls']:,}",
                f"{m['total_in']:,}",
                f"{m['cached']:,}",
                f"{m['fresh']:,}",
                f"{m['hit_pct']:.1f}%",
                f"{m['output']:,}",
                f"{m['reasoning']:,}",
            ]
            if show_cost:
                row_cells.append(format_cost(g["cost"] if g["has_cost"] else None))
            drows.append(row_cells)

        total_srcs = "+".join(sorted({_source_tag(r["source"]) for r in rows}))
        dtotal = [
            f"TOTAL({len(by_date)}d)",
            total_srcs,
            f"{len(rows):,}",
            f"{grand_calls:,}",
            f"{gm['total_in']:,}",
            f"{gm['cached']:,}",
            f"{gm['fresh']:,}",
            f"{gm['hit_pct']:.1f}%",
            f"{gm['output']:,}",
            f"{gm['reasoning']:,}",
        ]
        if show_cost:
            dtotal.append(format_cost(grand_cost))

        if markdown:
            lines.append("## Daily Breakdown")
            lines.append("")
        lines.extend(render_table(dcols, drows, dtotal))

    # Summary footer
    lines.append("")
    lines.append(
        f"INPUT  -> Total: {gm['total_in']:,} | "
        f"Cached (Hit): {gm['cached']:,} ({gm['hit_pct']:.1f}%) | "
        f"Fresh (Miss): {gm['fresh']:,} ({gm['miss_pct']:.1f}%)"
    )
    if gm["cache_write"]:
        lines.append(f"CACHE  -> Cache Write Input: {gm['cache_write']:,}")
    lines.append(
        f"OUTPUT -> Total: {gm['output']:,} | "
        f"Reasoning: {gm['reasoning']:,} | "
        f"Visible: {gm['visible']:,}"
    )
    if show_cost:
        lines.append(f"COST   -> Estimated Total: {format_cost(grand_cost)}")
    if max_ctx_pct > 0:
        lines.append(f"CTX    -> Peak Single-Turn Fill: {max_ctx_pct:.1f}%")

    # By-Source summary (when combined)
    by_source = aggregate_by_source(rows, pricing=pricing)
    if len(by_source) > 1 or source_mode == "all":
        scols = [
            ("Date", len(date_label), "<"),
            ("Source", 11, "<"),
            ("Chats", 5, ">"),
            ("Calls", 6, ">"),
            ("Total In", 12, ">"),
            ("Hit%", 6, ">"),
            ("Output", 9, ">"),
            ("Share", 6, ">"),
        ]
        if show_cost:
            scols.append(("Cost", 8, ">"))
        srows = []
        for g in by_source:
            m = compute_metrics(g["totals"])
            share = (m["total_in"] / gm["total_in"] * 100.0) if gm["total_in"] else 0.0
            cells = [
                date_label,
                g["key"],
                f"{g['chats']:,}",
                f"{g['calls']:,}",
                f"{m['total_in']:,}",
                f"{m['hit_pct']:.1f}%",
                f"{m['output']:,}",
                f"{share:.1f}%",
            ]
            if show_cost:
                cells.append(format_cost(g["cost"] if g["has_cost"] else None))
            srows.append(cells)
        lines.append("")
        lines.append("## By Source" if markdown else "By Source:")
        if markdown:
            lines.append("")
        lines.extend(render_table(scols, srows))

    # By-Model summary (always show when >1 model, or for multi-day / unified reports)
    by_model = aggregate_by_model(rows, pricing=pricing)
    if len(by_model) > 1 or not is_single_day or source_mode == "all":
        mcols = [
            ("Date", len(date_label), "<"),
            ("Source", 11, "<"),
            ("Model", 24, "<"),
            ("Calls", 6, ">"),
            ("Total In", 12, ">"),
            ("Hit%", 6, ">"),
            ("Output", 9, ">"),
        ]
        if show_cost:
            mcols.append(("Cost", 8, ">"))
        mrows = []
        for g in by_model:
            m = compute_metrics(g["totals"])
            cells = [
                date_label,
                g["source"],
                clip(g["model"], 24),
                f"{g['calls']:,}",
                f"{m['total_in']:,}",
                f"{m['hit_pct']:.1f}%",
                f"{m['output']:,}",
            ]
            if show_cost:
                cells.append(format_cost(g["cost"]))
            mrows.append(cells)
        lines.append("")
        lines.append("## By Model" if markdown else "By Model:")
        if markdown:
            lines.append("")
        lines.extend(render_table(mcols, mrows))

    # By-Project summary (show when >1 project or multi-day)
    by_project = aggregate_by_project(rows, pricing=pricing)
    if len(by_project) > 1 or not is_single_day:
        pcols = [
            ("Date", len(date_label), "<"),
            ("Project", 28, "<"),
            ("Chats", 5, ">"),
            ("Calls", 6, ">"),
            ("Total In", 12, ">"),
            ("Hit%", 6, ">"),
            ("Output", 9, ">"),
        ]
        if show_cost:
            pcols.append(("Cost", 8, ">"))
        prows = []
        for g in by_project:
            m = compute_metrics(g["totals"])
            cells = [
                date_label,
                clip(g["key"], 28),
                f"{g['chats']:,}",
                f"{g['calls']:,}",
                f"{m['total_in']:,}",
                f"{m['hit_pct']:.1f}%",
                f"{m['output']:,}",
            ]
            if show_cost:
                cells.append(format_cost(g["cost"] if g["has_cost"] else None))
            prows.append(cells)
        lines.append("")
        lines.append("## By Project" if markdown else "By Project:")
        if markdown:
            lines.append("")
        lines.extend(render_table(pcols, prows))

    footer_notes = format_rate_limit_lines(rate_limits, local_tz)
    unpriced_models = _summarize_unpriced(rows, pricing)
    if unpriced_models:
        footer_notes.append(f"(Note: no pricing configured for: {', '.join(unpriced_models)})")
    if skipped_zst:
        footer_notes.append(f"(Note: skipped {skipped_zst} compressed .jsonl.zst file(s).)")
    if footer_notes:
        lines.append("")
        lines.extend(footer_notes)

    return "\n".join(lines)


def format_report_csv(rows, pricing=None):
    """Serialize session rows as CSV."""
    pricing = pricing or {}
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "date",
        "source",
        "time",
        "session_id",
        "project",
        "title",
        "is_subagent",
        "model",
        "effort",
        "calls",
        "total_input_tokens",
        "cached_input_tokens",
        "fresh_input_tokens",
        "cache_write_input_tokens",
        "hit_pct",
        "output_tokens",
        "reasoning_output_tokens",
        "visible_output_tokens",
        "peak_context_tokens",
        "context_window",
        "estimated_cost_usd",
    ])
    for r in rows:
        m = compute_metrics(r["totals"])
        rcost, _ = compute_row_cost(r, pricing)
        writer.writerow([
            r["date"].isoformat(),
            r["source"],
            r["first_dt"].strftime("%H:%M:%S"),
            r["session_id"],
            r.get("project") or "?",
            r.get("title") or "",
            bool(r.get("is_subagent")),
            r.get("model") or "?",
            r.get("effort") or "",
            r["calls"],
            m["total_in"],
            m["cached"],
            m["fresh"],
            m["cache_write"],
            round(m["hit_pct"], 2),
            m["output"],
            m["reasoning"],
            m["visible"],
            r.get("peak_context_tokens", 0),
            r.get("context_window", 0),
            round(rcost, 6) if rcost is not None else "",
        ])
    return buf.getvalue().rstrip("\n")


def format_report_json(rows, start_date, end_date, now_dt, sources_desc, skipped_zst=0, rate_limits=None, pricing=None):
    """Serialize full analytics payload as indented JSON."""
    pricing = pricing or {}
    grand = empty_totals()
    grand_calls = 0
    grand_cost = 0.0
    has_cost = False
    serialized_sessions = []

    for r in rows:
        m = compute_metrics(r["totals"])
        rcost, _ = compute_row_cost(r, pricing)
        grand_calls += r["calls"]
        add_totals(grand, r["totals"])
        if rcost is not None:
            grand_cost += rcost
            has_cost = True
        serialized_sessions.append({
            "date": r["date"].isoformat(),
            "source": r["source"],
            "session_id": r["session_id"],
            "parent_id": r.get("parent_id") or "",
            "is_subagent": bool(r.get("is_subagent")),
            "project": r.get("project") or "?",
            "title": r.get("title") or "",
            "model": r.get("model") or "?",
            "effort": r.get("effort") or "",
            "calls": r["calls"],
            "first_timestamp": r["first_dt"].isoformat(),
            "last_timestamp": r["last_dt"].isoformat(),
            "tokens": {
                "total_input": m["total_in"],
                "cached_input": m["cached"],
                "fresh_input": m["fresh"],
                "cache_write_input": m["cache_write"],
                "hit_pct": round(m["hit_pct"], 2),
                "output": m["output"],
                "reasoning_output": m["reasoning"],
                "visible_output": m["visible"],
            },
            "peak_context_tokens": r.get("peak_context_tokens", 0),
            "context_window": r.get("context_window", 0),
            "estimated_cost_usd": round(rcost, 6) if rcost is not None else None,
        })

    gm = compute_metrics(grand)
    serialized_rl = {}
    for lid, entry in (rate_limits or {}).items():
        serialized_rl[lid] = {
            "as_of": entry["dt"].isoformat() if entry.get("dt") else None,
            "snapshot": entry.get("snapshot"),
        }

    payload = {
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "generated_at": now_dt.isoformat(),
        "timezone": now_dt.tzname() or "local",
        "sources": sources_desc,
        "skipped_zst": skipped_zst,
        "totals": {
            "chats": len(rows),
            "calls": grand_calls,
            "total_input": gm["total_in"],
            "cached_input": gm["cached"],
            "fresh_input": gm["fresh"],
            "cache_write_input": gm["cache_write"],
            "hit_pct": round(gm["hit_pct"], 2),
            "output": gm["output"],
            "reasoning_output": gm["reasoning"],
            "visible_output": gm["visible"],
            "estimated_cost_usd": round(grand_cost, 6) if has_cost else None,
        },
        "by_date": [
            {
                "date": g["key"].isoformat(),
                "chats": g["chats"],
                "calls": g["calls"],
                **g["totals"],
                "estimated_cost_usd": round(g["cost"], 6) if g["has_cost"] else None,
            }
            for g in aggregate_by_date(rows, pricing=pricing)
        ],
        "by_model": [
            {
                "source": g["source"],
                "model": g["model"],
                "chats": g["chats"],
                "calls": g["calls"],
                **g["totals"],
                "estimated_cost_usd": round(g["cost"], 6) if g["cost"] is not None else None,
            }
            for g in aggregate_by_model(rows, pricing=pricing)
        ],
        "by_project": [
            {
                "project": g["key"],
                "chats": g["chats"],
                "calls": g["calls"],
                **g["totals"],
                "estimated_cost_usd": round(g["cost"], 6) if g["has_cost"] else None,
            }
            for g in aggregate_by_project(rows, pricing=pricing)
        ],
        "rate_limits": serialized_rl,
        "sessions": serialized_sessions,
    }
    return json.dumps(payload, indent=2)


def render_output(
    output_format,
    rows,
    start_date,
    end_date,
    now_dt,
    sources_desc,
    source_mode="codex",
    skipped_zst=0,
    rate_limits=None,
    pricing=None,
    detailed=False,
):
    """Render report content in txt, md, csv, or json format."""
    if output_format == "csv":
        return format_report_csv(rows, pricing=pricing)
    if output_format == "json":
        return format_report_json(
            rows,
            start_date,
            end_date,
            now_dt,
            sources_desc,
            skipped_zst=skipped_zst,
            rate_limits=rate_limits,
            pricing=pricing,
        )
    return format_report_text(
        rows,
        start_date,
        end_date,
        now_dt,
        sources_desc,
        source_mode=source_mode,
        skipped_zst=skipped_zst,
        rate_limits=rate_limits,
        pricing=pricing,
        detailed=detailed,
        markdown=(output_format == "md"),
    )


def save_report_file(content, stem_base, now_dt, ext="txt", reports_dir=None):
    """Atomically save a timestamped snapshot without overwriting earlier runs."""
    out_dir = Path(reports_dir) if reports_dir is not None else REPORTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{stem_base}_{now_dt.strftime('%H-%M-%S')}"
    normalized = content.rstrip("\n") + "\n"
    suffix = 0
    while True:
        filename = f"{stem}.{ext}" if suffix == 0 else f"{stem}_{suffix}.{ext}"
        out_path = out_dir / filename
        try:
            with out_path.open("x", encoding="utf-8") as f:
                f.write(normalized)
            return out_path
        except FileExistsError:
            suffix += 1


def build_snapshot_stem(prefix, start_date, end_date):
    """Build filename stem prefix while preserving YYYY-MM-DD for codex single-day reports."""
    date_part = (
        start_date.isoformat()
        if start_date == end_date
        else f"{start_date.isoformat()}_to_{end_date.isoformat()}"
    )
    return f"{prefix}_{date_part}" if prefix else date_part
