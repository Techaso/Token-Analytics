#!/usr/bin/env python3
"""Per-session, per-model, and multi-day OpenCode token usage reporter."""

import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from report_utils import (
    add_totals,
    build_arg_parser,
    build_snapshot_stem,
    empty_totals,
    filter_rows,
    format_chat_label,
    int_val,
    merge_subagents,
    pick_primary_model,
    render_output,
    resolve_date_range,
    resolve_pricing_for_cli,
    save_report_file,
)


def _resolve_opencode_db(path_arg=None):
    raw = path_arg or os.environ.get("OPENCODE_DB") or (
        Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    )
    p = Path(raw)
    if p.is_dir():
        return p / "opencode.db"
    return p


def _load_opencode_sessions(con, tables):
    """Load session metadata (title, project, parent_id) across session_v2 and legacy session."""
    has_project = "project" in tables
    sessions = {}

    for tbl in ("session_v2", "session"):
        if tbl not in tables:
            continue
        if has_project:
            query = f"""
                SELECT s.id, s.title, s.directory, s.parent_id, p.name, p.worktree
                FROM {tbl} s
                LEFT JOIN project p ON s.project_id = p.id
            """
        else:
            query = f"SELECT id, title, directory, parent_id, NULL, NULL FROM {tbl}"

        for sid, title, directory, parent_id, proj_name, worktree in con.execute(query).fetchall():
            if not sid or sid in sessions:
                continue
            path_fallback = directory or worktree or ""
            proj = str(proj_name or "").strip() or (
                Path(path_fallback).name if path_fallback else "?"
            )
            clean_title = " ".join(str(title or "").split())
            sessions[str(sid)] = {
                "project": proj,
                "title": clean_title or str(sid)[:12],
                "parent_id": str(parent_id or ""),
                "is_subagent": bool(parent_id),
            }
    return sessions


def _iter_opencode_messages(con, tables, start_ms, end_ms):
    """Yield (msg_id, session_id, time_created_ms, data_json) without v1/v2 duplicates."""
    seen_ids = set()

    if "session_message" in tables:
        rows = con.execute(
            """
            SELECT id, session_id, time_created, data
            FROM session_message
            WHERE type = 'assistant' AND time_created BETWEEN ? AND ?
            """,
            (start_ms, end_ms),
        ).fetchall()
        for mid, sid, tc, data_s in rows:
            seen_ids.add(mid)
            yield sid, tc, data_s, True

    if "message" in tables:
        rows = con.execute(
            """
            SELECT id, session_id, time_created, data
            FROM message
            WHERE time_created BETWEEN ? AND ?
            """,
            (start_ms, end_ms),
        ).fetchall()
        for mid, sid, tc, data_s in rows:
            if mid in seen_ids:
                continue
            yield sid, tc, data_s, False


def _extract_model_and_effort(payload):
    model_val = payload.get("model")
    if isinstance(model_val, dict):
        mname = str(model_val.get("id") or "?")
        effort = str(model_val.get("variant") or "")
        return mname, effort
    mname = str(payload.get("modelID") or model_val or "?")
    effort = str(payload.get("variant") or "")
    return mname, effort


def collect_opencode_usage(opencode_db, start_date, end_date, local_tz):
    """Query OpenCode's SQLite database and aggregate per-day, per-session token usage."""
    db_path = _resolve_opencode_db(opencode_db)
    if not db_path.exists():
        return []

    con = None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        tables = {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "session_message" not in tables and "message" not in tables:
            return []

        session_meta = _load_opencode_sessions(con, tables)

        # 1-hour buffer around UTC/local midnight boundaries, then exact local date check
        start_dt = datetime(start_date.year, start_date.month, start_date.day, tzinfo=local_tz)
        end_dt = datetime(end_date.year, end_date.month, end_date.day, 23, 59, 59, tzinfo=local_tz)
        start_ms = int((start_dt.timestamp() - 3600) * 1000)
        end_ms = int((end_dt.timestamp() + 3600) * 1000)

        by_session_day = {}
        for sid, row_tc, data_s, is_v2 in _iter_opencode_messages(con, tables, start_ms, end_ms):
            try:
                payload = json.loads(data_s)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            if not is_v2 and payload.get("role") != "assistant":
                continue

            tokens = payload.get("tokens")
            if not isinstance(tokens, dict):
                continue
            cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}

            # In OpenCode: tokens.input is uncached input, cache.read is cached input,
            # tokens.output is visible output, and tokens.reasoning is reasoning output.
            fresh = max(0, int_val(tokens, "input"))
            cached = max(0, int_val(cache, "read"))
            cache_write = max(0, int_val(cache, "write"))
            total_in = fresh + cached
            visible_out = max(0, int_val(tokens, "output"))
            reasoning = max(0, int_val(tokens, "reasoning"))
            total_out = visible_out + reasoning
            if total_in + total_out + cache_write == 0:
                continue

            time_info = payload.get("time") if isinstance(payload.get("time"), dict) else {}
            ts_ms = time_info.get("created") or row_tc
            if not ts_ms:
                continue
            ev_dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=local_tz)
            ev_date = ev_dt.date()
            if ev_date < start_date or ev_date > end_date:
                continue

            model_name, effort = _extract_model_and_effort(payload)
            msg_cost = float(payload.get("cost") or 0.0)
            delta = {
                "input_tokens": total_in,
                "cached_input_tokens": cached,
                "cache_write_input_tokens": cache_write,
                "output_tokens": total_out,
                "reasoning_output_tokens": reasoning,
            }

            key = (ev_date, str(sid))
            bucket = by_session_day.get(key)
            if bucket is None:
                bucket = {
                    "calls": 0,
                    "totals": empty_totals(),
                    "models": {},
                    "last_effort": effort,
                    "peak_context_tokens": 0,
                    "reported_cost": 0.0,
                    "first_dt": ev_dt,
                    "last_dt": ev_dt,
                }
                by_session_day[key] = bucket

            bucket["calls"] += 1
            add_totals(bucket["totals"], delta)
            if effort:
                bucket["last_effort"] = effort
            if total_in > bucket["peak_context_tokens"]:
                bucket["peak_context_tokens"] = total_in
            if msg_cost > 0:
                bucket["reported_cost"] += msg_cost

            mbucket = bucket["models"].get(model_name)
            if mbucket is None:
                mbucket = {**empty_totals(), "calls": 0, "reported_cost": 0.0}
                bucket["models"][model_name] = mbucket
            mbucket["calls"] += 1
            add_totals(mbucket, delta)
            if msg_cost > 0:
                mbucket["reported_cost"] += msg_cost

            if ev_dt < bucket["first_dt"]:
                bucket["first_dt"] = ev_dt
            if ev_dt > bucket["last_dt"]:
                bucket["last_dt"] = ev_dt
    except sqlite3.Error:
        return []
    finally:
        if con is not None:
            con.close()

    rows = []
    for (ev_date, sid), bucket in by_session_day.items():
        meta = session_meta.get(sid, {})
        proj = meta.get("project") or "?"
        title = meta.get("title") or sid[:12]
        parent_id = meta.get("parent_id") or ""
        is_subagent = bool(meta.get("is_subagent"))
        tag = " [sub]" if is_subagent else ""
        label = format_chat_label(proj, title, suffix=tag)

        rows.append({
            "source": "opencode",
            "session_id": sid,
            "parent_id": parent_id,
            "is_subagent": is_subagent,
            "project": proj,
            "title": title,
            "label": label,
            "model": pick_primary_model(bucket["models"]),
            "effort": bucket["last_effort"],
            "calls": bucket["calls"],
            "totals": bucket["totals"],
            "models": bucket["models"],
            "context_window": 0,
            "peak_context_tokens": bucket["peak_context_tokens"],
            "reported_cost": bucket["reported_cost"],
            "first_dt": bucket["first_dt"],
            "last_dt": bucket["last_dt"],
            "date": ev_date,
            "mtime": bucket["last_dt"].timestamp(),
        })

    rows.sort(key=lambda r: (r["date"], r["first_dt"]))
    return rows


def main(argv=None, reports_dir=None, now_dt=None):
    parser = build_arg_parser(
        "OpenCode token usage reporter (daily or multi-day).",
        include_opencode_db=True,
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

    opencode_db = _resolve_opencode_db(args.opencode_db)
    pricing = resolve_pricing_for_cli(args, now_dt=now_dt)
    rows = collect_opencode_usage(opencode_db, start_date, end_date, local_tz)
    if args.merge_subagents:
        rows = merge_subagents(rows)
    rows = filter_rows(rows, project=args.project, model=args.model)

    output_text = render_output(
        args.output_format,
        rows,
        start_date,
        end_date,
        now_dt,
        str(opencode_db),
        source_mode="opencode",
        pricing=pricing,
        detailed=args.detailed,
    )
    print(output_text)

    if not args.no_save:
        stem = build_snapshot_stem("opencode", start_date, end_date)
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
