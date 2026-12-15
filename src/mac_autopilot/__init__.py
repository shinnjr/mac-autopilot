"""Self-healing supervisor for headless macOS hosts."""

from .alerts import filter_due_alerts, send_exception_alert
from .config import AutopilotPaths, load_json, load_paused_labels, save_json_atomic
from .supervisor import (
    check_sqlite_throughput,
    detect_and_restore_drift,
    run_cycle,
    sweep_stale_part_files,
)

__all__ = [
    "AutopilotPaths",
    "check_sqlite_throughput",
    "detect_and_restore_drift",
    "filter_due_alerts",
    "load_json",
    "load_paused_labels",
    "run_cycle",
    "save_json_atomic",
    "send_exception_alert",
    "sweep_stale_part_files",
]
