"""Unit and hygiene tests for mac-autopilot."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mac_autopilot import (
    AutopilotPaths,
    check_sqlite_throughput,
    filter_due_alerts,
    run_cycle,
    sweep_stale_part_files,
)


class TestMacAutopilot(unittest.TestCase):
    def test_drift_detection_pause_bypass_and_retry_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            la = tmp / "LaunchAgents"
            la.mkdir()
            (la / "com.demo.worker.plist.disabled").write_text("<plist/>", encoding="utf-8")
            (la / "com.demo.paused.plist.disabled").write_text("<plist/>", encoding="utf-8")
            (la / "com.demo.cron.plist").write_text("<plist/>", encoding="utf-8")

            cfg = tmp / "autopilot.json"
            cfg.write_text(
                json.dumps(
                    {
                        "protected_keepalive": ["com.demo.worker", "com.demo.paused"],
                        "protected_scheduled": ["com.demo.cron"],
                        "thresholds": {"retry_cooldown_seconds": 3600, "alert_cooldown_seconds": 86400},
                    }
                ),
                encoding="utf-8",
            )
            pause = tmp / "pause.json"
            pause.write_text(json.dumps({"paused_labels": ["com.demo.paused"]}), encoding="utf-8")

            paths = AutopilotPaths(
                launch_agents_dir=la,
                config_path=cfg,
                pause_path=pause,
                state_dir=tmp / "state",
            )

            report = run_cycle(
                paths,
                dry_run=True,
                now_ts=1000.0,
                lmap_override={"com.demo.cron": (None, 1)},
            )
            heals = " ".join(report["heals_this_run"])
            self.assertIn("restored:com.demo.worker", heals)
            self.assertNotIn("com.demo.paused", heals)
            self.assertIn("retried_failed_job:com.demo.cron", heals)

    def test_sqlite_throughput_stall_and_alert_dedupe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = tmp / "jobs.sqlite"
            con = sqlite3.connect(str(db))
            con.execute("CREATE TABLE items (id INT, status TEXT)")
            con.execute("INSERT INTO items VALUES (1, 'DONE')")
            con.commit()
            con.close()

            state: dict = {}
            checks = [
                {
                    "name": "jobs-db",
                    "sqlite_path": str(db),
                    "query": "SELECT COUNT(*) FROM items WHERE status = 'DONE'",
                    "stall_minutes": 30,
                    "restart_label": "com.demo.worker",
                }
            ]
            rep1, heals1, _ = check_sqlite_throughput(checks=checks, state=state, now_ts=1000.0, dry_run=True)
            self.assertFalse(rep1[0]["stalled"])
            self.assertEqual(heals1, [])

            rep2, heals2, _ = check_sqlite_throughput(checks=checks, state=state, now_ts=4000.0, dry_run=True)
            self.assertTrue(rep2[0]["stalled"])
            self.assertEqual(heals2, ["restarted_stalled:com.demo.worker(value=1)"])

            due1 = filter_due_alerts(
                [{"key": "job-a", "rc": 1}],
                last_alert_ts={"job-a": 100.0},
                now_ts=500.0,
                cooldown_sec=86400,
            )
            self.assertEqual(due1, [])

            part = tmp / "old.part"
            part.write_text("partial", encoding="utf-8")
            os.utime(part, (10.0, 10.0))
            cleaned = sweep_stale_part_files(cleanup_dirs=[str(tmp)], now_ts=5000.0, stale_age_sec=1800, dry_run=False)
            self.assertEqual(cleaned, 1)
            self.assertFalse(part.exists())

    def test_repo_hygiene(self) -> None:
        secret_patterns = (
            re.compile(r"\x2fUsers\x2f[A-Za-z0-9._-]+"),
            re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+\b"),
            re.compile(r"\b(?:sk_live|sk_test|gho_|ghp_|xoxb-|AKIA)[A-Za-z0-9_-]{8,}\b"),
        )
        for path in ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn("\u2014", text, f"Em-dash found in {path}")
            self.assertNotIn("\u2013", text, f"En-dash found in {path}")
            for pat in secret_patterns:
                m = pat.search(text)
                if m is not None:
                    self.fail(f"Disallowed literal {m.group(0)!r} found in {path}")


if __name__ == "__main__":
    unittest.main()
