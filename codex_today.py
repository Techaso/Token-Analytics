#!/usr/bin/env python3
"""Per-chat, per-model, and multi-day OpenAI Codex token usage reporter."""

import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from report_utils import (
    KEYS,
    REPORTS_DIR,
    add_totals,
    build_arg_parser,
    build_snapshot_stem,
    clip,
    empty_totals,
    filter_rows,
    format_chat_label,
    format_report_text,
    int_val,
    merge_subagents,
    parse_local_dt,
    pick_primary_model,
    render_output,
    resolve_date_range,
    resolve_pricing_for_cli,
    save_report_file,
)


def load_thread_names(codex_home):
    """Load human-readable thread names keyed by session ID from session_index.jsonl."""
    names = {}
    index_path = codex_home / "session_index.jsonl"
    if not index_path.exists():
        return names
    with index_path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            sid = item.get("id")
            tname = item.get("thread_name")
            if sid and tname:
                names[sid] = str(tname).strip()
    return names


@contextmanager
def _open_rollout_lines(path, zstd_bin):
    """Stream lines from a plain .jsonl or zstd-compressed .jsonl.zst rollout file."""
    if path.name.endswith(".jsonl"):
        with path.open(encoding="utf-8", errors="replace") as f:
            yield f
        return

    proc = subprocess.Popen(
        [zstd_bin, "-dc", "--", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        assert proc.stdout is not None
        yield proc.stdout
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
        proc.wait()


def collect_codex_usage(codex_home, start_date, end_date, local_tz):
    """Scan Codex session logs and aggregate per-day, per-chat, and per-model token deltas."""
    # 1-hour buffer so files written right at midnight aren't skipped
    range_start_ts = (
        datetime(start_date.year, start_date.month, start_date.day, tzinfo=local_tz).timestamp()
        - 3600
    )
    thread_names = load_thread_names(codex_home)
    zstd_bin = shutil.which("zstd")

    candidates = []
    skipped_zst = 0
    for folder_name in ("sessions", "archived_sessions"):
        folder = codex_home / folder_name
        if not folder.exists():
            continue
        for p in folder.rglob("rollout-*.jsonl*"):
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            if mtime < range_start_ts:
                continue
            if p.name.endswith(".jsonl.zst") or p.name.endswith(".zst"):
                if zstd_bin and p.name.endswith(".jsonl.zst"):
                    candidates.append((mtime, p))
                else:
                    skipped_zst += 1
            elif p.name.endswith(".jsonl"):
                candidates.append((mtime, p))

    # Deduplicate by session_id across sessions/ and archived_sessions/
    by_session = {}
    rate_limits = {}

    for mtime, path in candidates:
        session_id = path.stem[:-6] if path.name.endswith(".jsonl.zst") else path.stem
        cwd = ""
        parent_id = ""
        is_subagent = False
        current_model = "?"
        current_effort = ""
        prev = empty_totals()
        total_range_calls = 0
        day_buckets = {}

        try:
            with _open_rollout_lines(path, zstd_bin) as lines:
                for line in lines:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    rtype = row.get("type")
                    payload = row.get("payload") or {}

                    if rtype == "session_meta":
                        if payload.get("id"):
                            session_id = payload["id"]
                        if payload.get("cwd"):
                            cwd = payload["cwd"]
                        if payload.get("parent_thread_id"):
                            parent_id = payload["parent_thread_id"]
                        src = payload.get("source")
                        if isinstance(src, dict) and "subagent" in src:
                            is_subagent = True
                        continue

                    if rtype == "turn_context":
                        if payload.get("model"):
                            current_model = str(payload["model"])
                        if payload.get("effort"):
                            current_effort = str(payload["effort"])
                        continue

                    if rtype == "token_usage_record":
                        if current_model == "?" and payload.get("model"):
                            current_model = str(payload["model"])
                        continue

                    if rtype != "event_msg" or payload.get("type") != "token_count":
                        continue

                    ev_dt = parse_local_dt(row.get("timestamp"), local_tz=local_tz)
                    rl = payload.get("rate_limits")
                    if isinstance(rl, dict):
                        limit_id = str(rl.get("limit_id") or "codex")
                        prev_rl = rate_limits.get(limit_id)
                        rl_key = (ev_dt.timestamp() if ev_dt else mtime, mtime)
                        if prev_rl is None or rl_key >= prev_rl["sort_key"]:
                            rate_limits[limit_id] = {
                                "snapshot": rl,
                                "dt": ev_dt,
                                "sort_key": rl_key,
                            }

                    info = payload.get("info") or {}
                    total = info.get("total_token_usage")
                    if not total:
                        continue
                    last = info.get("last_token_usage") or {}

                    # Skip duplicate snapshots where cumulative counts didn't change
                    if all(int_val(total, k) == prev[k] for k in KEYS):
                        continue

                    # Compute per-call delta; handle compaction resets / rewound snapshots
                    rewound = any(int_val(total, k) < prev[k] for k in KEYS)
                    if rewound and any(int_val(last, k) for k in KEYS):
                        delta = {k: max(0, int_val(last, k)) for k in KEYS}
                    else:
                        delta = {
                            k: (
                                int_val(total, k) - prev[k]
                                if int_val(total, k) >= prev[k]
                                else max(0, int_val(total, k))
                            )
                            for k in KEYS
                        }

                    # Always advance prev (even on earlier days) so resumed chats
                    # don't count earlier days' tokens in the target range
                    prev = {k: int_val(total, k) for k in KEYS}

                    if not ev_dt:
                        continue
                    ev_date = ev_dt.date()
                    if ev_date < start_date or ev_date > end_date:
                        continue

                    total_range_calls += 1
                    bucket = day_buckets.get(ev_date)
                    if bucket is None:
                        bucket = {
                            "calls": 0,
                            "totals": empty_totals(),
                            "models": {},
                            "last_model": current_model,
                            "last_effort": current_effort,
                            "context_window": 0,
                            "peak_context_tokens": 0,
                            "first_dt": ev_dt,
                            "last_dt": ev_dt,
                        }
                        day_buckets[ev_date] = bucket

                    bucket["calls"] += 1
                    add_totals(bucket["totals"], delta)
                    if current_model != "?":
                        bucket["last_model"] = current_model
                    if current_effort:
                        bucket["last_effort"] = current_effort

                    mbucket = bucket["models"].get(current_model)
                    if mbucket is None:
                        mbucket = {**empty_totals(), "calls": 0}
                        bucket["models"][current_model] = mbucket
                    mbucket["calls"] += 1
                    add_totals(mbucket, delta)

                    ctx_win = int_val(info, "model_context_window")
                    if ctx_win > bucket["context_window"]:
                        bucket["context_window"] = ctx_win
                    turn_ctx = int_val(last, "input_tokens") or delta["input_tokens"]
                    if turn_ctx > bucket["peak_context_tokens"]:
                        bucket["peak_context_tokens"] = turn_ctx

                    if ev_dt < bucket["first_dt"]:
                        bucket["first_dt"] = ev_dt
                    if ev_dt > bucket["last_dt"]:
                        bucket["last_dt"] = ev_dt
        except OSError:
            continue

        if total_range_calls == 0:
            continue

        existing = by_session.get(session_id)
        if existing and (existing["range_calls"], existing["mtime"]) >= (total_range_calls, mtime):
            continue

        proj = Path(cwd).name if cwd else "?"
        title = thread_names.get(session_id) or session_id[-8:]
        tag = " [sub]" if is_subagent else ""
        label = format_chat_label(proj, title, suffix=tag)

        by_session[session_id] = {
            "range_calls": total_range_calls,
            "mtime": mtime,
            "session_id": session_id,
            "parent_id": parent_id,
            "is_subagent": is_subagent,
            "project": proj,
            "title": title,
            "label": label,
            "day_buckets": day_buckets,
        }

    rows = []
    for sess in by_session.values():
        for ev_date, bucket in sess["day_buckets"].items():
            rows.append({
                "source": "codex",
                "session_id": sess["session_id"],
                "parent_id": sess["parent_id"],
                "is_subagent": sess["is_subagent"],
                "project": sess["project"],
                "title": sess["title"],
                "label": sess["label"],
                "model": pick_primary_model(bucket["models"]),
                "effort": bucket["last_effort"],
                "calls": bucket["calls"],
                "totals": bucket["totals"],
                "models": bucket["models"],
                "context_window": bucket["context_window"],
                "peak_context_tokens": bucket["peak_context_tokens"],
                "first_dt": bucket["first_dt"],
                "last_dt": bucket["last_dt"],
                "date": ev_date,
                "mtime": sess["mtime"],
            })

    rows.sort(key=lambda r: (r["date"], r["first_dt"]))
    cleaned_rl = {
        k: {"snapshot": v["snapshot"], "dt": v["dt"]} for k, v in rate_limits.items()
    }
    return rows, skipped_zst, cleaned_rl


def collect_sessions(codex_home, target_date, local_tz):
    """Collect single-day Codex session rows (returns rows, skipped_zst)."""
    rows, skipped_zst, _ = collect_codex_usage(codex_home, target_date, target_date, local_tz)
    return rows, skipped_zst


def format_report(
    target_date,
    now_dt,
    codex_home,
    rows,
    skipped_zst=0,
    rate_limits=None,
    pricing=None,
):
    """Format a single-day Codex plain-text report."""
    normalized = []
    for r in rows:
        item = dict(r)
        item.setdefault("source", "codex")
        item.setdefault("date", target_date)
        item.setdefault("model", "?")
        normalized.append(item)
    return format_report_text(
        normalized,
        target_date,
        target_date,
        now_dt,
        str(codex_home),
        source_mode="codex",
        skipped_zst=skipped_zst,
        rate_limits=rate_limits,
        pricing=pricing,
    )


def save_report(report_text, target_date, now_dt, reports_dir=None):
    """Save a single-day Codex plain-text snapshot without overwriting earlier runs."""
    return save_report_file(
        report_text,
        target_date.isoformat(),
        now_dt,
        ext="txt",
        reports_dir=reports_dir,
    )


def main(argv=None, reports_dir=None, now_dt=None):
    parser = build_arg_parser(
        "OpenAI Codex token usage reporter (daily or multi-day).",
        include_codex_home=True,
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    now_dt = now_dt or datetime.now().astimezone()
    local_tz = now_dt.tzinfo
    start_date, end_date = resolve_date_range(
        date_arg=args.date,
        from_arg=args.from_date,
        to_arg=args.to_date,
        days=args.days,
        month_arg=args.month,
        today=now_dt.date(),
    )

    codex_home = Path(
        args.codex_home or os.environ.get("CODEX_HOME") or (Path.home() / ".codex")
    )
    pricing = resolve_pricing_for_cli(args, now_dt=now_dt)
    rows, skipped_zst, rate_limits = collect_codex_usage(
        codex_home, start_date, end_date, local_tz
    )
    if args.merge_subagents:
        rows = merge_subagents(rows)
    rows = filter_rows(rows, project=args.project, model=args.model)

    # Show current quota snapshot only when the report includes today
    rl_to_show = rate_limits if end_date == now_dt.date() else None

    output_text = render_output(
        args.output_format,
        rows,
        start_date,
        end_date,
        now_dt,
        str(codex_home),
        source_mode="codex",
        skipped_zst=skipped_zst,
        rate_limits=rl_to_show,
        pricing=pricing,
        detailed=args.detailed,
    )
    print(output_text)

    if not args.no_save:
        prefix = "" if (start_date == end_date and args.output_format == "txt") else "codex"
        stem = build_snapshot_stem(prefix, start_date, end_date)
        saved_path = save_report_file(
            output_text,
            stem,
            now_dt,
            ext=args.output_format,
            reports_dir=reports_dir,
        )
        print(f"\nSaved report to: {saved_path}")


if __name__ == "__main__":
    main()
