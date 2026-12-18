#!/usr/bin/env python3
"""Tests for Antigravity reporter, unified analytics CLI, ranges, pricing, and exports."""

import csv
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import antigravity_today
import opencode_today
import report_utils
import token_analytics

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


def _build_antigravity_fixture(ag_home):
    db_path = ag_home / "conversation_summaries.db"
    con = sqlite3.connect(str(db_path))
    con.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT "",
            workspace_uris TEXT NOT NULL DEFAULT "",
            parent_conversation_id TEXT NOT NULL DEFAULT "",
            nesting_depth INTEGER NOT NULL DEFAULT 0,
            agent_name TEXT NOT NULL DEFAULT ""
        )
        """
    )
    con.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?)",
        (
            "conv-main-1",
            "Build analytics CLI",
            '["file:///work/Codex%20Tokens%20Analytics"]',
            "",
            0,
            "",
        ),
    )
    con.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?)",
        (
            "conv-sub-1",
            "Research subagent",
            '["file:///work/Codex%20Tokens%20Analytics"]',
            "conv-main-1",
            1,
            "research",
        ),
    )
    con.commit()
    con.close()

    main_logs = ag_home / "brain" / "conv-main-1" / ".system_generated" / "logs"
    main_logs.mkdir(parents=True)
    main_entries = [
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "created_at": "2026-12-17T06:00:00Z",  # 2026-12-17 11:30 IST
            "model": "gemini-4-hydrogen-xhigh",
            "input_tokens": 1000,
            "cache_read_tokens": 0,
            "output_tokens": 100,
        },
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 2,
            "created_at": "2026-12-18T05:00:00Z",  # 2026-12-18 10:30 IST
            "model": "gemini-4-hydrogen-xhigh",
            "input_tokens": 500,
            "cache_read_tokens": 1500,
            "output_tokens": 250,
        },
    ]
    (main_logs / "transcript.jsonl").write_text(
        "\n".join(json.dumps(e) for e in main_entries) + "\n",
        encoding="utf-8",
    )

    sub_logs = ag_home / "brain" / "conv-sub-1" / ".system_generated" / "logs"
    sub_logs.mkdir(parents=True)
    sub_entries = [
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "created_at": "2026-12-18T05:15:00Z",  # 2026-12-18 10:45 IST
            "model": "gemini-4-flash",
            "input_tokens": 200,
            "cache_read_tokens": 300,
            "output_tokens": 50,
        }
    ]
    (sub_logs / "transcript.jsonl").write_text(
        "\n".join(json.dumps(e) for e in sub_entries) + "\n",
        encoding="utf-8",
    )


def _build_codex_fixture(codex_home):
    sess_dir = codex_home / "sessions" / "2026" / "12" / "18"
    sess_dir.mkdir(parents=True)
    (codex_home / "session_index.jsonl").write_text(
        json.dumps({"id": "cx-1", "thread_name": "Codex main thread"}) + "\n",
        encoding="utf-8",
    )
    events = [
        {"type": "session_meta", "payload": {"id": "cx-1", "cwd": "/work/Codex Tokens Analytics"}},
        {"type": "turn_context", "payload": {"model": "gpt-6.2-sol", "effort": "high"}},
        {
            "type": "event_msg",
            "timestamp": "2026-12-18T09:00:00+05:30",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": 4000,
                        "cached_input_tokens": 3000,
                        "output_tokens": 400,
                        "reasoning_output_tokens": 100,
                    }
                },
            },
        },
    ]
    (sess_dir / "rollout-cx-1.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n",
        encoding="utf-8",
    )


def _build_opencode_fixture(db_path):
    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE project (id TEXT PRIMARY KEY, worktree TEXT NOT NULL, name TEXT)")
    con.execute(
        "CREATE TABLE session_v2 (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT, directory TEXT NOT NULL, title TEXT NOT NULL)"
    )
    con.execute(
        "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, type TEXT NOT NULL, time_created INTEGER NOT NULL, data TEXT NOT NULL)"
    )
    con.execute(
        "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, time_created INTEGER NOT NULL, data TEXT NOT NULL)"
    )

    con.execute("INSERT INTO project VALUES (?, ?, ?)", ("proj-1", "/work/Codex Tokens Analytics", None))
    con.execute(
        "INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?)",
        ("ses-oc-main", "proj-1", None, "/work/Codex Tokens Analytics", "OpenCode refactor"),
    )
    con.execute(
        "INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?)",
        ("ses-oc-sub", "proj-1", "ses-oc-main", "/work/Codex Tokens Analytics", "OpenCode helper"),
    )

    ts_18_a = int(datetime(2026, 12, 18, 9, 45, tzinfo=IST).timestamp() * 1000)
    ts_18_b = int(datetime(2026, 12, 18, 9, 50, tzinfo=IST).timestamp() * 1000)
    ts_18_sub = int(datetime(2026, 12, 18, 9, 55, tzinfo=IST).timestamp() * 1000)

    # Overlapping message present in both session_message and legacy message (must not double-count)
    msg_a = {
        "model": {"id": "deepseek-flash", "providerID": "deepseek", "variant": "high"},
        "tokens": {"input": 300, "output": 100, "reasoning": 50, "cache": {"read": 700, "write": 20}},
        "cost": 0.0042,
        "time": {"created": ts_18_a},
    }
    con.execute(
        "INSERT INTO session_message VALUES (?, ?, ?, ?, ?)",
        ("msg-1", "ses-oc-main", "assistant", ts_18_a, json.dumps(msg_a)),
    )
    con.execute(
        "INSERT INTO message VALUES (?, ?, ?, ?)",
        ("msg-1", "ses-oc-main", ts_18_a, json.dumps({**msg_a, "role": "assistant"})),
    )

    # Legacy-only assistant message (not migrated to session_message)
    msg_legacy = {
        "role": "assistant",
        "modelID": "deepseek-flash",
        "tokens": {"input": 100, "output": 40, "reasoning": 10, "cache": {"read": 100, "write": 0}},
        "cost": 0.001,
        "time": {"created": ts_18_b},
    }
    con.execute(
        "INSERT INTO message VALUES (?, ?, ?, ?)",
        ("msg-legacy", "ses-oc-main", ts_18_b, json.dumps(msg_legacy)),
    )

    # Subagent message
    msg_sub = {
        "model": {"id": "gpt-6.1-terra-fast", "providerID": "openai", "variant": "low"},
        "tokens": {"input": 200, "output": 30, "reasoning": 20, "cache": {"read": 300, "write": 0}},
        "cost": 0,
        "time": {"created": ts_18_sub},
    }
    con.execute(
        "INSERT INTO session_message VALUES (?, ?, ?, ?, ?)",
        ("msg-sub", "ses-oc-sub", "assistant", ts_18_sub, json.dumps(msg_sub)),
    )
    con.commit()
    con.close()


class AntigravityAndUnifiedTests(unittest.TestCase):
    def test_resolve_date_range_variants(self):
        today = date(2026, 12, 18)
        self.assertEqual(report_utils.resolve_date_range(days=7, today=today), (date(2026, 12, 12), date(2026, 12, 18)))
        self.assertEqual(report_utils.resolve_date_range(month_arg="2026-02", today=today), (date(2026, 2, 1), date(2026, 2, 28)))
        self.assertEqual(
            report_utils.resolve_date_range(from_arg="2026-12-10", to_arg="2026-12-15", today=today),
            (date(2026, 12, 10), date(2026, 12, 15)),
        )
        with self.assertRaises(ValueError):
            report_utils.resolve_date_range(from_arg="2026-12-19", to_arg="2026-12-18", today=today)

    def test_antigravity_fresh_plus_cached_math_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            ag_home = Path(tmp) / ".gemini" / "antigravity-cli"
            ag_home.mkdir(parents=True)
            _build_antigravity_fixture(ag_home)

            rows = antigravity_today.collect_antigravity_usage(
                ag_home, date(2026, 12, 18), date(2026, 12, 18), IST
            )
            self.assertEqual(len(rows), 2)

            main_row = next(r for r in rows if r["session_id"] == "conv-main-1")
            self.assertEqual(main_row["project"], "Codex Tokens Analytics")
            self.assertFalse(main_row["is_subagent"])
            # fresh=500 + cached=1500 => total_in=2000 (cached=1500 => 75.0% hit)
            self.assertEqual(main_row["totals"]["input_tokens"], 2000)
            self.assertEqual(main_row["totals"]["cached_input_tokens"], 1500)
            self.assertEqual(main_row["totals"]["output_tokens"], 250)

            sub_row = next(r for r in rows if r["session_id"] == "conv-sub-1")
            self.assertTrue(sub_row["is_subagent"])
            self.assertEqual(sub_row["parent_id"], "conv-main-1")
            self.assertIn("[sub]", sub_row["label"])
            self.assertEqual(sub_row["totals"]["input_tokens"], 500)

            merged = report_utils.merge_subagents(rows)
            self.assertEqual(len(merged), 1)
            self.assertEqual(merged[0]["calls"], 2)
            self.assertEqual(merged[0]["totals"]["input_tokens"], 2500)
            self.assertEqual(merged[0]["totals"]["cached_input_tokens"], 1800)
            self.assertIn("(+1 sub)", merged[0]["label"])

    def test_unified_token_analytics_daily_range_pricing_and_exports(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            codex_home = tmp_path / ".codex"
            ag_home = tmp_path / ".gemini" / "antigravity-cli"
            ag_home.mkdir(parents=True)
            reports_dir = tmp_path / "reports"
            pricing_path = tmp_path / "pricing.json"

            _build_codex_fixture(codex_home)
            _build_antigravity_fixture(ag_home)
            pricing_path.write_text(
                json.dumps({
                    "gpt-6.2-sol": {"input_per_1m": 2.0, "cached_input_per_1m": 0.5, "output_per_1m": 8.0},
                    "gemini-4-hydrogen-xhigh": {"input_per_1m": 1.0, "cached_input_per_1m": 0.1, "output_per_1m": 4.0},
                }),
                encoding="utf-8",
            )

            now_dt = datetime(2026, 12, 18, 11, 0, 0, tzinfo=IST)

            # 1. Unified multi-day JSON report
            buf_json = io.StringIO()
            with redirect_stdout(buf_json):
                token_analytics.main(
                    argv=[
                        "--from", "2026-12-17",
                        "--to", "2026-12-18",
                        "--codex-home", str(codex_home),
                        "--antigravity-home", str(ag_home),
                        "--pricing", str(pricing_path),
                        "--format", "json",
                    ],
                    reports_dir=reports_dir,
                    now_dt=now_dt,
                )
            json_file = reports_dir / "all_2026-12-17_to_2026-12-18_11-00-00.json"
            self.assertTrue(json_file.exists())
            data = json.loads(json_file.read_text(encoding="utf-8"))
            self.assertEqual(data["totals"]["chats"], 4)
            # 1000 (Dec 17 AG) + 4000 (Dec 18 Codex) + 2000 (Dec 18 AG main) + 500 (Dec 18 AG sub) = 7500
            self.assertEqual(data["totals"]["total_input"], 7500)
            self.assertIsNotNone(data["totals"]["estimated_cost_usd"])
            self.assertEqual(len(data["by_date"]), 2)

            # 2. Unified single-day CSV export with --merge-subagents
            buf_csv = io.StringIO()
            with redirect_stdout(buf_csv):
                token_analytics.main(
                    argv=[
                        "2026-12-18",
                        "--codex-home", str(codex_home),
                        "--antigravity-home", str(ag_home),
                        "--merge-subagents",
                        "--no-pricing-sync",
                        "--format", "csv",
                    ],
                    reports_dir=reports_dir,
                    now_dt=now_dt,
                )
            csv_file = reports_dir / "all_2026-12-18_11-00-00.csv"
            self.assertTrue(csv_file.exists())
            with csv_file.open(encoding="utf-8") as f:
                csv_rows = list(csv.DictReader(f))
            self.assertEqual(len(csv_rows), 2)
            self.assertEqual({r["source"] for r in csv_rows}, {"codex", "antigravity"})

            # 3. Markdown single-day report via antigravity_today
            buf_md = io.StringIO()
            with redirect_stdout(buf_md):
                antigravity_today.main(
                    argv=[
                        "2026-12-18",
                        "--antigravity-home", str(ag_home),
                        "--no-pricing-sync",
                        "--format", "md",
                    ],
                    reports_dir=reports_dir,
                    now_dt=now_dt,
                )
            md_file = reports_dir / "antigravity_2026-12-18_11-00-00.md"
            self.assertTrue(md_file.exists())
            md_text = md_file.read_text(encoding="utf-8")
            self.assertIn("# Antigravity Token Report for 2026-12-18", md_text)
            self.assertIn("| 2026-12-18 |", md_text)

    def test_opencode_v1_v2_union_normalization_and_3source_unified(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            codex_home = tmp_path / ".codex"
            ag_home = tmp_path / ".gemini" / "antigravity-cli"
            ag_home.mkdir(parents=True)
            oc_db = tmp_path / "opencode.db"
            reports_dir = tmp_path / "reports"

            _build_codex_fixture(codex_home)
            _build_antigravity_fixture(ag_home)
            _build_opencode_fixture(oc_db)

            oc_rows = opencode_today.collect_opencode_usage(
                oc_db, date(2026, 12, 18), date(2026, 12, 18), IST
            )
            self.assertEqual(len(oc_rows), 2)

            oc_main = next(r for r in oc_rows if r["session_id"] == "ses-oc-main")
            self.assertEqual(oc_main["calls"], 2)  # msg-1 (deduped) + msg-legacy
            # input: (300+700) + (100+100) = 1200; cached: 700+100 = 800; cache_write: 20
            self.assertEqual(oc_main["totals"]["input_tokens"], 1200)
            self.assertEqual(oc_main["totals"]["cached_input_tokens"], 800)
            self.assertEqual(oc_main["totals"]["cache_write_input_tokens"], 20)
            # output: (100+50) + (40+10) = 200; reasoning: 50+10 = 60 => visible 140
            self.assertEqual(oc_main["totals"]["output_tokens"], 200)
            self.assertEqual(oc_main["totals"]["reasoning_output_tokens"], 60)
            self.assertAlmostEqual(oc_main["reported_cost"], 0.0052)

            now_dt = datetime(2026, 12, 18, 15, 0, 0, tzinfo=IST)
            buf = io.StringIO()
            with redirect_stdout(buf):
                token_analytics.main(
                    argv=[
                        "2026-12-18",
                        "--codex-home", str(codex_home),
                        "--antigravity-home", str(ag_home),
                        "--opencode-db", str(oc_db),
                        "--pricing", str(tmp_path / "no-pricing.json"),
                        "--no-pricing-sync",
                        "--merge-subagents",
                    ],
                    reports_dir=reports_dir,
                    now_dt=now_dt,
                )
            out_file = reports_dir / "all_2026-12-18_15-00-00.txt"
            self.assertTrue(out_file.exists())
            text = out_file.read_text(encoding="utf-8")
            self.assertIn("Codex + Antigravity + OpenCode Token Report for 2026-12-18", text)
            self.assertIn("| oc    |", text)
            self.assertIn("| agy   |", text)
            self.assertIn("| codex |", text)
            self.assertIn("COST   -> Estimated Total: $0.0052", text)


if __name__ == "__main__":
    unittest.main()
