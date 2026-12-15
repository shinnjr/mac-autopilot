"""CLI entrypoint for mac-autopilot."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .config import AutopilotPaths
from .supervisor import run_cycle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Self-healing macOS LaunchAgent and SQLite throughput supervisor")
    parser.add_argument("--config", type=Path, default=None, help="Path to autopilot JSON config")
    parser.add_argument("--pause-file", type=Path, default=None, help="Path to intentional pause JSON file")
    parser.add_argument("--state-dir", type=Path, default=None, help="Directory for state & health reports")
    parser.add_argument("--dry-run", action="store_true", help="Inspect only; take no mutating actions")
    parser.add_argument("--json", action="store_true", help="Emit JSON health report")
    args = parser.parse_args(argv)

    paths = AutopilotPaths.from_env(
        config_path=args.config,
        pause_path=args.pause_file,
        state_dir=args.state_dir,
    )
    report = run_cycle(paths, dry_run=args.dry_run)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"[{report['ts_utc']}] status={report['status']} free={report['free_disk_gb']}GB "
            f"heals={len(report['heals_this_run'])} failing={len(report['failing_jobs'])} warnings={len(report['warnings'])}"
        )
        for h in report["heals_this_run"]:
            print(f"  [HEAL] {h}")
        for w in report["warnings"]:
            print(f"  [WARN] {w}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
