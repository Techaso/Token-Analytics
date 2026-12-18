#!/usr/bin/env python3
"""Unified Codex + Antigravity + OpenCode token analytics reporter."""

import os
import sys
from datetime import datetime
from pathlib import Path

from antigravity_today import collect_antigravity_usage
from codex_today import collect_codex_usage
from opencode_today import _resolve_opencode_db, collect_opencode_usage
from report_utils import (
    build_arg_parser,
    build_snapshot_stem,
    filter_rows,
    merge_subagents,
    render_output,
    resolve_date_range,
    resolve_pricing_for_cli,
    save_report_file,
)


def main(argv=None, reports_dir=None, now_dt=None):
    parser = build_arg_parser(
        "Unified Codex, Antigravity & OpenCode token analytics reporter.",
        include_source=True,
        include_codex_home=True,
        include_ag_home=True,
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

    codex_home = Path(
        args.codex_home or os.environ.get("CODEX_HOME") or (Path.home() / ".codex")
    )
    ag_home = Path(
        args.antigravity_home
        or os.environ.get("ANTIGRAVITY_HOME")
        or (Path.home() / ".gemini" / "antigravity-cli")
    )
    opencode_db = _resolve_opencode_db(args.opencode_db)
    pricing = resolve_pricing_for_cli(args, now_dt=now_dt)

    rows = []
    sources_used = []
    skipped_zst = 0
    rate_limits = None

    if args.source in ("all", "codex"):
        cx_rows, skipped_zst, rl = collect_codex_usage(
            codex_home, start_date, end_date, local_tz
        )
        rows.extend(cx_rows)
        sources_used.append(f"codex={codex_home}")
        if end_date == now_dt.date():
            rate_limits = rl

    if args.source in ("all", "antigravity"):
        ag_rows = collect_antigravity_usage(ag_home, start_date, end_date, local_tz)
        rows.extend(ag_rows)
        sources_used.append(f"antigravity={ag_home}")

    if args.source in ("all", "opencode"):
        oc_rows = collect_opencode_usage(opencode_db, start_date, end_date, local_tz)
        rows.extend(oc_rows)
        sources_used.append(f"opencode={opencode_db}")

    rows.sort(key=lambda r: (r["date"], r["first_dt"]))
    if args.merge_subagents:
        rows = merge_subagents(rows)
    rows = filter_rows(rows, project=args.project, model=args.model)

    output_text = render_output(
        args.output_format,
        rows,
        start_date,
        end_date,
        now_dt,
        " | ".join(sources_used),
        source_mode=args.source,
        skipped_zst=skipped_zst,
        rate_limits=rate_limits,
        pricing=pricing,
        detailed=args.detailed,
    )
    print(output_text)

    if not args.no_save:
        stem = build_snapshot_stem(args.source, start_date, end_date)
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
