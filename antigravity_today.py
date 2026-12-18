#!/usr/bin/env python3
"""Per-conversation, per-model, and multi-day Antigravity token usage reporter."""

import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from report_utils import (
    add_totals,
    build_arg_parser,
    build_snapshot_stem,
    empty_totals,
    filter_rows,
    format_chat_label,
    int_val,
    merge_subagents,
    parse_local_dt,
    pick_primary_model,
    render_output,
    resolve_date_range,
    resolve_pricing_for_cli,
    save_report_file,
)


def _project_from_uris(workspace_uris):
    """Extract the first workspace folder name from a JSON array of file:// URIs."""
    if not workspace_uris:
        return "?"
    try:
        items = json.loads(workspace_uris) if isinstance(workspace_uris, str) else workspace_uris
    except json.JSONDecodeError:
        items = [workspace_uris]
    if not isinstance(items, list) or not items:
        return "?"
    first = str(items[0])
    parsed = urlparse(first)
    path_str = unquote(parsed.path if parsed.scheme == "file" else first)
    name = Path(path_str).name
    return name or "?"


def load_antigravity_metadata(ag_home):
    """Load conversation titles, workspace names, and parent/subagent info from SQLite."""
    db_path = ag_home / "conversation_summaries.db"
    if not db_path.exists():
        return {}

    metadata = {}
    con = None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        rows = con.execute(
            """
            SELECT
                conversation_id,
                title,
                workspace_uris,
                parent_conversation_id,
                nesting_depth,
                agent_name
            FROM conversation_summaries
            """
        ).fetchall()
        for cid, title, workspace_uris, parent_id, nesting_depth, agent_name in rows:
            if not cid:
                continue
            clean_title = " ".join(str(title or "").split())
            is_sub = bool(parent_id) or int(nesting_depth or 0) > 0
            metadata[str(cid)] = {
                "title": clean_title,
                "project": _project_from_uris(workspace_uris),
                "parent_id": str(parent_id or ""),
                "is_subagent": is_sub,
                "agent_name": str(agent_name or ""),
            }
    except sqlite3.Error:
        return {}
    finally:
        if con is not None:
            con.close()
    return metadata


def collect_antigravity_usage(ag_home, start_date, end_date, local_tz):
    """Scan Antigravity transcript.jsonl files and aggregate per-day, per-chat token usage."""
    brain_dir = ag_home / "brain"
    if not brain_dir.exists():
        return []

    range_start_ts = (
        datetime(start_date.year, start_date.month, start_date.day, tzinfo=local_tz).timestamp()
        - 3600
    )
    metadata = load_antigravity_metadata(ag_home)
    rows = []

    for conv_dir in brain_dir.iterdir():
        if not conv_dir.is_dir():
            continue
        tx_path = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            mtime = tx_path.stat().st_mtime
        except OSError:
            continue
        if mtime < range_start_ts:
            continue

        conv_id = conv_dir.name
        day_buckets = {}
        seen_steps = set()

        try:
            f = tx_path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue

        with f:
            for line in f:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if entry.get("type") != "PLANNER_RESPONSE":
                    continue

                ev_dt = parse_local_dt(entry.get("created_at"), local_tz=local_tz)
                if not ev_dt:
                    continue
                ev_date = ev_dt.date()
                if ev_date < start_date or ev_date > end_date:
                    continue

                # In Antigravity transcripts, input_tokens is uncached (fresh) input
                # and cache_read_tokens is cached input read from prefix cache.
                fresh = max(0, int_val(entry, "input_tokens"))
                cached = max(0, int_val(entry, "cache_read_tokens"))
                total_in = fresh + cached
                output = max(0, int_val(entry, "output_tokens"))
                step_idx = entry.get("step_index")
                if step_idx is not None:
                    dedup_key = (step_idx, entry.get("created_at"), fresh, cached, output)
                    if dedup_key in seen_steps:
                        continue
                    seen_steps.add(dedup_key)

                model_name = str(entry.get("model") or "?")
                delta = {
                    "input_tokens": total_in,
                    "cached_input_tokens": cached,
                    "cache_write_input_tokens": 0,
                    "output_tokens": output,
                    "reasoning_output_tokens": 0,
                }

                bucket = day_buckets.get(ev_date)
                if bucket is None:
                    bucket = {
                        "calls": 0,
                        "totals": empty_totals(),
                        "models": {},
                        "peak_context_tokens": 0,
                        "first_dt": ev_dt,
                        "last_dt": ev_dt,
                    }
                    day_buckets[ev_date] = bucket

                bucket["calls"] += 1
                add_totals(bucket["totals"], delta)
                if total_in > bucket["peak_context_tokens"]:
                    bucket["peak_context_tokens"] = total_in

                mbucket = bucket["models"].get(model_name)
                if mbucket is None:
                    mbucket = {**empty_totals(), "calls": 0}
                    bucket["models"][model_name] = mbucket
                mbucket["calls"] += 1
                add_totals(mbucket, delta)

                if ev_dt < bucket["first_dt"]:
                    bucket["first_dt"] = ev_dt
                if ev_dt > bucket["last_dt"]:
                    bucket["last_dt"] = ev_dt

        if not day_buckets:
            continue

        meta = metadata.get(conv_id, {})
        proj = meta.get("project") or "?"
        title = meta.get("title") or conv_id[:8]
        parent_id = meta.get("parent_id") or ""
        is_subagent = bool(meta.get("is_subagent"))
        tag = " [sub]" if is_subagent else ""
        label = format_chat_label(proj, title, suffix=tag)

        for ev_date, bucket in day_buckets.items():
            rows.append({
                "source": "antigravity",
                "session_id": conv_id,
                "parent_id": parent_id,
                "is_subagent": is_subagent,
                "project": proj,
                "title": title,
                "label": label,
                "model": pick_primary_model(bucket["models"]),
                "effort": "",
                "calls": bucket["calls"],
                "totals": bucket["totals"],
                "models": bucket["models"],
                "context_window": 0,
                "peak_context_tokens": bucket["peak_context_tokens"],
                "first_dt": bucket["first_dt"],
                "last_dt": bucket["last_dt"],
                "date": ev_date,
                "mtime": mtime,
            })

    rows.sort(key=lambda r: (r["date"], r["first_dt"]))
    return rows


def main(argv=None, reports_dir=None, now_dt=None):
    parser = build_arg_parser(
        "Antigravity (agy) token usage reporter (daily or multi-day).",
        include_ag_home=True,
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

    ag_home = Path(
        args.antigravity_home
        or os.environ.get("ANTIGRAVITY_HOME")
        or (Path.home() / ".gemini" / "antigravity-cli")
    )
    pricing = resolve_pricing_for_cli(args, now_dt=now_dt)
    rows = collect_antigravity_usage(ag_home, start_date, end_date, local_tz)
    if args.merge_subagents:
        rows = merge_subagents(rows)
    rows = filter_rows(rows, project=args.project, model=args.model)

    output_text = render_output(
        args.output_format,
        rows,
        start_date,
        end_date,
        now_dt,
        str(ag_home),
        source_mode="antigravity",
        pricing=pricing,
        detailed=args.detailed,
    )
    print(output_text)

    if not args.no_save:
        stem = build_snapshot_stem("antigravity", start_date, end_date)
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
