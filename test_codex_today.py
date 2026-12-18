#!/usr/bin/env python3
"""Unit tests for codex_today.py formatting, parsing, .zst support, and snapshot saving."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import codex_today

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


class CodexTodayTests(unittest.TestCase):
    def test_reports_dir_is_inside_project(self):
        project_dir = Path(codex_today.__file__).resolve().parent
        self.assertEqual(codex_today.REPORTS_DIR, project_dir / "reports")

    def test_format_report_includes_date_and_model_columns(self):
        target_date = date(2026, 12, 17)
        now_dt = datetime(2026, 12, 18, 10, 50, 36, tzinfo=IST)
        rows = [
            {
                "label": "my-app / Fix login",
                "model": "gpt-6.2-sol",
                "calls": 2,
                "totals": {
                    "input_tokens": 1000,
                    "cached_input_tokens": 400,
                    "cache_write_input_tokens": 50,
                    "output_tokens": 200,
                    "reasoning_output_tokens": 50,
                },
                "context_window": 200000,
                "peak_context_tokens": 600,
                "first_dt": datetime(2026, 12, 17, 9, 15, tzinfo=IST),
                "last_dt": datetime(2026, 12, 17, 9, 30, tzinfo=IST),
                "mtime": 1.0,
            }
        ]

        report = codex_today.format_report(target_date, now_dt, Path("/tmp/.codex"), rows)
        lines = report.splitlines()

        self.assertIn("Codex Token Report for 2026-12-17 (IST)", lines[0])
        self.assertIn("Generated: 2026-12-18 10:50:36 (IST)", lines[1])

        header_line = next(line for line in lines if line.startswith(" # |"))
        self.assertIn("| Date       |  Time |", header_line)
        self.assertIn("| Model                    |", header_line)

        sep_lines = [line for line in lines if set(line) == {"-"}]
        self.assertEqual(len(sep_lines), 2)
        for sep in sep_lines:
            self.assertEqual(len(sep), len(header_line))

        data_row = next(line for line in lines if "my-app / Fix login" in line)
        self.assertIn("| 2026-12-17 | 09:15 |", data_row)
        self.assertIn("gpt-6.2-sol", data_row)

        total_row = next(line for line in lines if "TOTAL (1 chat)" in line)
        self.assertIn("| 2026-12-17 |       | TOTAL (1 chat)", total_row)
        self.assertIn("Cache Write Input: 50", report)
        self.assertIn("Peak Single-Turn Fill: 0.3%", report)

    def test_format_report_empty_day(self):
        target_date = date(2026, 12, 18)
        now_dt = datetime(2026, 12, 18, 10, 50, 36, tzinfo=IST)

        report = codex_today.format_report(
            target_date, now_dt, Path("/tmp/.codex"), [], skipped_zst=2
        )

        self.assertIn("Codex Token Report for 2026-12-18 (IST)", report)
        self.assertIn("Generated: 2026-12-18 10:50:36 (IST)", report)
        self.assertIn("No model calls recorded on 2026-12-18.", report)
        self.assertIn("skipped 2 compressed .jsonl.zst file(s).", report)

    def test_save_report_creates_timestamped_snapshots_without_overwriting(self):
        target_date = date(2026, 12, 17)
        now_dt = datetime(2026, 12, 18, 10, 50, 36, tzinfo=IST)

        with tempfile.TemporaryDirectory() as tmp:
            reports_dir = Path(tmp) / "reports"
            p1 = codex_today.save_report("first run", target_date, now_dt, reports_dir=reports_dir)
            p2 = codex_today.save_report("second run", target_date, now_dt, reports_dir=reports_dir)
            p3 = codex_today.save_report("third run", target_date, now_dt, reports_dir=reports_dir)

            self.assertEqual(p1.name, "2026-12-17_10-50-36.txt")
            self.assertEqual(p2.name, "2026-12-17_10-50-36_1.txt")
            self.assertEqual(p3.name, "2026-12-17_10-50-36_2.txt")
            self.assertEqual(p1.read_text(encoding="utf-8"), "first run\n")
            self.assertEqual(p2.read_text(encoding="utf-8"), "second run\n")
            self.assertEqual(p3.read_text(encoding="utf-8"), "third run\n")

    def test_main_end_to_end_tracks_model_rate_limits_and_saves_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            codex_home = tmp_path / ".codex"
            sessions_dir = codex_home / "sessions" / "2026" / "12" / "18"
            sessions_dir.mkdir(parents=True)
            reports_dir = tmp_path / "reports"

            (codex_home / "session_index.jsonl").write_text(
                json.dumps({"id": "sess-12345678", "thread_name": "Save report feature"}) + "\n",
                encoding="utf-8",
            )

            events = [
                {
                    "type": "session_meta",
                    "payload": {"id": "sess-12345678", "cwd": "/work/analytics"},
                },
                {
                    "type": "turn_context",
                    "payload": {"model": "gpt-6.2-sol", "effort": "high"},
                },
                {
                    "type": "event_msg",
                    "timestamp": "2026-12-17T18:00:00+05:30",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {
                                "input_tokens": 500,
                                "cached_input_tokens": 100,
                                "output_tokens": 50,
                                "reasoning_output_tokens": 10,
                            }
                        },
                    },
                },
                {
                    "type": "event_msg",
                    "timestamp": "2026-12-18T09:30:00+05:30",
                    "payload": {
                        "type": "token_count",
                        "rate_limits": {
                            "limit_id": "codex",
                            "plan_type": "team",
                            "primary": {"used_percent": 42.0, "window_minutes": 300},
                            "secondary": {"used_percent": 15.0, "window_minutes": 10080},
                        },
                        "info": {
                            "model_context_window": 200000,
                            "last_token_usage": {
                                "input_tokens": 1000,
                                "cached_input_tokens": 600,
                                "output_tokens": 200,
                                "reasoning_output_tokens": 50,
                            },
                            "total_token_usage": {
                                "input_tokens": 1500,
                                "cached_input_tokens": 700,
                                "cache_write_input_tokens": 25,
                                "output_tokens": 250,
                                "reasoning_output_tokens": 60,
                            },
                        },
                    },
                },
            ]
            rollout = sessions_dir / "rollout-1.jsonl"
            rollout.write_text(
                "\n".join(json.dumps(ev) for ev in events) + "\n",
                encoding="utf-8",
            )

            now_dt = datetime(2026, 12, 18, 10, 50, 36, tzinfo=IST)
            buf = io.StringIO()
            old_codex_home = os.environ.get("CODEX_HOME")
            os.environ["CODEX_HOME"] = str(codex_home)
            try:
                with redirect_stdout(buf):
                    codex_today.main(
                        argv=["2026-12-18", "--no-pricing-sync", "--pricing", str(tmp_path / "none.json")],
                        reports_dir=reports_dir,
                        now_dt=now_dt,
                    )
            finally:
                if old_codex_home is None:
                    os.environ.pop("CODEX_HOME", None)
                else:
                    os.environ["CODEX_HOME"] = old_codex_home

            stdout_text = buf.getvalue()
            saved_file = reports_dir / "2026-12-18_10-50-36.txt"
            self.assertTrue(saved_file.exists())

            saved_text = saved_file.read_text(encoding="utf-8")
            self.assertIn("analytics / Save report feature", saved_text)
            self.assertIn("gpt-6.2-sol", saved_text)
            self.assertIn("| 2026-12-18 | 09:30 |", saved_text)
            self.assertIn("| 2026-12-18 |       | TOTAL (1 chat)", saved_text)
            self.assertIn("1,000", saved_text)
            self.assertIn("600", saved_text)
            self.assertIn("Cache Write Input: 25", saved_text)
            self.assertIn("QUOTA  -> [codex / team] 5h: 42.0% used | 7d: 15.0% used", saved_text)
            self.assertIn(f"Saved report to: {saved_file}", stdout_text)
            self.assertTrue(stdout_text.startswith(saved_text.rstrip("\n")))

    @unittest.skipUnless(shutil.which("zstd"), "zstd CLI not installed")
    def test_collect_codex_usage_reads_zst_archived_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            codex_home = Path(tmp) / ".codex"
            arch_dir = codex_home / "archived_sessions"
            arch_dir.mkdir(parents=True)
            jsonl_path = arch_dir / "rollout-zst-test.jsonl"
            events = [
                {"type": "session_meta", "payload": {"id": "sess-zst-1", "cwd": "/work/zproj"}},
                {"type": "turn_context", "payload": {"model": "gpt-6.2-sol"}},
                {
                    "type": "event_msg",
                    "timestamp": "2026-12-18T08:00:00+05:30",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {
                                "input_tokens": 300,
                                "cached_input_tokens": 150,
                                "output_tokens": 40,
                                "reasoning_output_tokens": 5,
                            }
                        },
                    },
                },
            ]
            jsonl_path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
            subprocess.run(["zstd", "-q", "--rm", str(jsonl_path)], check=True)

            rows, skipped_zst, _ = codex_today.collect_codex_usage(
                codex_home, date(2026, 12, 18), date(2026, 12, 18), IST
            )
            self.assertEqual(skipped_zst, 0)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["project"], "zproj")
            self.assertEqual(rows[0]["totals"]["input_tokens"], 300)


if __name__ == "__main__":
    unittest.main()
