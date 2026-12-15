"""Core supervisor loop for headless macOS LaunchAgents, SQLite throughput, disk, and health."""

from __future__ import annotations

import os
import plistlib
import shutil
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .alerts import filter_due_alerts, send_exception_alert
from .config import AutopilotPaths, load_json, load_paused_labels, save_json_atomic

UID = os.getuid()


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_cmd(args: list[str], timeout: int = 20) -> tuple[int, str, str]:
    try:
        p = subprocess.run(args, check=False, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", str(exc)


def get_launchctl_map() -> dict[str, tuple[int | None, int | None]]:
    rc, out, _ = run_cmd(["launchctl", "list"], timeout=10)
    res: dict[str, tuple[int | None, int | None]] = {}
    if rc != 0:
        return res
    for line in out.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        pid_s, exit_s, label = parts
        pid = int(pid_s) if pid_s.isdigit() else None
        try:
            exit_code = int(exit_s)
        except ValueError:
            exit_code = None
        res[label] = (pid, exit_code)
    return res


def reenable_and_load(la_dir: Path, label: str, *, dry_run: bool = False) -> str:
    active = la_dir / f"{label}.plist"
    disabled = la_dir / f"{label}.plist.disabled"
    actions: list[str] = []
    if disabled.is_file() and not active.is_file():
        if not dry_run:
            disabled.rename(active)
        actions.append("renamed_from_disabled")
        if dry_run:
            return "+".join([*actions, "would_bootstrap"])
    if not active.is_file():
        return "missing_plist"
    if not dry_run:
        run_cmd(["launchctl", "enable", f"gui/{UID}/{label}"], timeout=10)
        rc, _, err = run_cmd(["launchctl", "bootstrap", f"gui/{UID}", str(active)], timeout=15)
        if rc != 0 and "already" not in err.lower() and "37:" not in err:
            run_cmd(["launchctl", "load", "-w", str(active)], timeout=15)
    actions.append("bootstrapped")
    return "+".join(actions)


def kickstart_label(label: str, *, dry_run: bool = False, kill_first: bool = False) -> bool:
    if dry_run:
        return True
    cmd = ["launchctl", "kickstart"]
    if kill_first:
        cmd.append("-k")
    cmd.append(f"gui/{UID}/{label}")
    rc, _, _ = run_cmd(cmd, timeout=15)
    return rc == 0


def detect_and_restore_drift(
    *,
    la_dir: Path,
    labels: list[str],
    paused: set[str],
    lmap: dict[str, tuple[int | None, int | None]],
    dry_run: bool = False,
) -> list[str]:
    heals: list[str] = []
    for label in labels:
        if label in paused:
            continue
        active = la_dir / f"{label}.plist"
        disabled = la_dir / f"{label}.plist.disabled"
        in_launchctl = label in lmap
        if (disabled.is_file() and not active.is_file()) or (active.is_file() and not in_launchctl):
            action = reenable_and_load(la_dir, label, dry_run=dry_run)
            heals.append(f"restored:{label}({action})")
    return heals


def read_plist_err_log(la_dir: Path, label: str) -> str:
    plist = la_dir / f"{label}.plist"
    if not plist.is_file():
        return ""
    try:
        with open(plist, "rb") as fh:
            d = plistlib.load(fh)
        return str(d.get("StandardErrorPath") or "") if isinstance(d, dict) else ""
    except (OSError, plistlib.InvalidFileException, ValueError):
        return ""


def tail_file(path_str: str, max_lines: int = 8) -> str:
    if not path_str:
        return ""
    p = Path(path_str)
    if not p.is_file():
        return ""
    try:
        data = p.read_bytes()
        if len(data) > 16384:
            data = data[-16384:]
        lines = data.decode("utf-8", errors="replace").strip().splitlines()
        return "\n".join(lines[-max_lines:])
    except OSError:
        return ""


def check_sqlite_throughput(
    *,
    checks: list[dict[str, Any]],
    state: dict[str, Any],
    now_ts: float,
    dry_run: bool = False,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    reports: list[dict[str, Any]] = []
    heals: list[str] = []
    warnings: list[str] = []
    watermark = state.setdefault("throughput_watermark", {})
    retry_ts = state.setdefault("last_retry_ts", {})

    for spec in checks:
        name = str(spec.get("name") or "db-check")
        db_path = Path(os.path.expanduser(str(spec.get("sqlite_path") or "")))
        query = str(spec.get("query") or "")
        stall_min = float(spec.get("stall_minutes") or 60)
        restart_label = str(spec.get("restart_label") or "").strip()
        if not db_path.is_file() or not query:
            reports.append({"name": name, "present": False})
            continue
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
            row = con.execute(query).fetchone()
            con.close()
            val = int(row[0]) if row and row[0] is not None else 0
        except (sqlite3.Error, ValueError, TypeError) as exc:
            reports.append({"name": name, "present": True, "error": str(exc)})
            continue

        prev = watermark.get(name) or {}
        prev_val = prev.get("value")
        if prev_val is None or val > int(prev_val):
            watermark[name] = {"value": val, "ts": now_ts}
            reports.append({"name": name, "present": True, "value": val, "stalled": False})
            continue

        stalled_for = now_ts - float(prev.get("ts") or now_ts)
        is_stalled = stalled_for > stall_min * 60
        reports.append(
            {
                "name": name,
                "present": True,
                "value": val,
                "stalled": is_stalled,
                "stalled_minutes": round(stalled_for / 60.0, 1),
            }
        )
        if is_stalled and restart_label:
            last_k = float(retry_ts.get(f"stall:{name}", 0))
            if now_ts - last_k >= 3600:
                kickstart_label(restart_label, dry_run=dry_run, kill_first=True)
                retry_ts[f"stall:{name}"] = now_ts
                heals.append(f"restarted_stalled:{restart_label}(value={val})")
            else:
                warnings.append(f"stalled:{name}(value={val})")
    return reports, heals, warnings


def sweep_stale_part_files(
    *,
    cleanup_dirs: list[str],
    now_ts: float,
    stale_age_sec: int = 1800,
    dry_run: bool = False,
) -> int:
    cleaned = 0
    for raw_dir in cleanup_dirs:
        root = Path(os.path.expanduser(str(raw_dir)))
        if not root.is_dir():
            continue
        for p in root.rglob("*.part"):
            try:
                if now_ts - p.stat().st_mtime > stale_age_sec:
                    if not dry_run:
                        p.unlink(missing_ok=True)
                    cleaned += 1
            except OSError:
                continue
    return cleaned


def http_status(url: str, timeout: float = 4.0) -> int:
    req = urllib.request.Request(url, headers={"User-Agent": "mac-autopilot/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (OSError, urllib.error.URLError):
        return 0


def run_cycle(
    paths: AutopilotPaths,
    *,
    dry_run: bool = False,
    now_ts: float | None = None,
    lmap_override: dict[str, tuple[int | None, int | None]] | None = None,
) -> dict[str, Any]:
    now = time.time() if now_ts is None else now_ts
    manifest = load_json(paths.config_path, {})
    state = load_json(
        paths.state_path,
        {
            "last_retry_ts": {},
            "last_alert_ts": {},
            "consecutive_failures": {},
            "last_origin_check_ts": 0,
            "last_origin_status": {},
        },
    )
    paused = load_paused_labels(paths.pause_path)
    thresholds = manifest.get("thresholds", {})
    retry_cd = int(thresholds.get("retry_cooldown_seconds", 7200))
    alert_cd = int(thresholds.get("alert_cooldown_seconds", 86400))
    min_free_gb = float(thresholds.get("min_free_disk_gb", 20.0))
    stale_age = int(thresholds.get("stale_part_age_seconds", 1800))

    heals: list[str] = []
    warnings: list[str] = []
    recurring_bugs: list[dict[str, Any]] = []

    lmap = lmap_override if lmap_override is not None else get_launchctl_map()
    keepalive_labels: list[str] = [str(x) for x in manifest.get("protected_keepalive", [])]
    scheduled_labels: list[str] = [str(x) for x in manifest.get("protected_scheduled", [])]

    drift_heals = detect_and_restore_drift(
        la_dir=paths.launch_agents_dir,
        labels=keepalive_labels + scheduled_labels,
        paused=paused,
        lmap=lmap,
        dry_run=dry_run,
    )
    heals.extend(drift_heals)

    if lmap_override is None and not dry_run and drift_heals:
        lmap = get_launchctl_map()

    for label in keepalive_labels:
        if label in paused:
            continue
        pid, rc = lmap.get(label, (None, None))
        if pid is None:
            ok = kickstart_label(label, dry_run=dry_run, kill_first=False)
            heals.append(f"restarted_keepalive:{label}(ok={ok},prev_rc={rc})")

    tp_reports, tp_heals, tp_warnings = check_sqlite_throughput(
        checks=list(manifest.get("throughput_checks") or []),
        state=state,
        now_ts=now,
        dry_run=dry_run,
    )
    heals.extend(tp_heals)
    warnings.extend(tp_warnings)

    failing_jobs: list[dict[str, Any]] = []
    for label in scheduled_labels:
        if label in paused:
            continue
        pid, rc = lmap.get(label, (None, None))
        if rc is None or rc == 0 or pid is not None:
            if rc == 0:
                state.setdefault("consecutive_failures", {}).pop(label, None)
            continue
        err_tail = tail_file(read_plist_err_log(paths.launch_agents_dir, label), max_lines=5)
        fail_count = int(state.setdefault("consecutive_failures", {}).get(label, 0)) + 1
        state["consecutive_failures"][label] = fail_count
        failing_jobs.append({"label": label, "rc": rc, "consecutive": fail_count, "err_tail": err_tail[-300:]})

        last_retry = float(state.setdefault("last_retry_ts", {}).get(label, 0))
        if last_retry <= 0 or (now - last_retry >= retry_cd):
            ok = kickstart_label(label, dry_run=dry_run, kill_first=False)
            state["last_retry_ts"][label] = now
            heals.append(f"retried_failed_job:{label}(rc={rc},ok={ok})")
        elif fail_count >= 2:
            recurring_bugs.append({"key": label, "label": label, "rc": rc, "err_tail": err_tail[-400:]})

    disk = shutil.disk_usage(Path.home())
    free_gb = round(disk.free / (1024 ** 3), 1)
    if free_gb < min_free_gb:
        warnings.append(f"low_disk({free_gb}GB<{min_free_gb}GB)")
        cleaned = sweep_stale_part_files(
            cleanup_dirs=[str(x) for x in manifest.get("cleanup_dirs", [])],
            now_ts=now,
            stale_age_sec=stale_age,
            dry_run=dry_run,
        )
        if cleaned:
            heals.append(f"cleaned_stale_part_files({cleaned})")

    origin_status = state.get("last_origin_status") or {}
    if now - float(state.get("last_origin_check_ts", 0)) >= 900:
        origin_status = {}
        for url in manifest.get("public_health_urls", []):
            code = http_status(str(url), timeout=6.0)
            origin_status[str(url)] = code
            if code != 200:
                warnings.append(f"origin_unhealthy:{url}(http={code})")
        state["last_origin_status"] = origin_status
        state["last_origin_check_ts"] = now

    alerts_sent: list[str] = []
    due_bugs = filter_due_alerts(
        recurring_bugs,
        last_alert_ts=state.setdefault("last_alert_ts", {}),
        now_ts=now,
        cooldown_sec=alert_cd,
    )
    if due_bugs:
        lines = [f"mac-autopilot detected {len(due_bugs)} recurring failure(s):\n"]
        for b in due_bugs:
            tail_line = b["err_tail"].splitlines()[-1] if b.get("err_tail") else "no stderr"
            lines.append(f"- {b['label']} (exit {b['rc']}): {tail_line}")
        if send_exception_alert(
            subject=f"[mac-autopilot] {len(due_bugs)} recurring failure(s)",
            body="\n".join(lines),
            dry_run=dry_run,
        ):
            for b in due_bugs:
                state["last_alert_ts"][b["key"]] = now
                alerts_sent.append(b["label"])

    report = {
        "ts_utc": utc_now(),
        "dry_run": dry_run,
        "status": "healthy" if not warnings and not recurring_bugs else "degraded",
        "free_disk_gb": free_gb,
        "throughput_checks": tp_reports,
        "protected_keepalive_total": len(keepalive_labels),
        "protected_scheduled_total": len(scheduled_labels),
        "paused_labels": sorted(paused),
        "heals_this_run": heals,
        "failing_jobs": failing_jobs,
        "recurring_bugs": recurring_bugs,
        "warnings": warnings,
        "alerts_sent": alerts_sent,
        "public_origins": origin_status,
    }

    if not dry_run:
        save_json_atomic(paths.state_path, state)
        save_json_atomic(paths.health_path, report)

    return report
