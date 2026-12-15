# mac-autopilot

Self-healing LaunchAgent, SQLite throughput, disk guardrail, and 24-hour deduped alerting supervisor for headless Macs and home servers.

Zero external dependencies (Python 3.11+ stdlib).

## Why this exists

Process-only watchdogs miss the silent failures that break headless Mac automation: a disabled plist, a hung worker whose PID is still alive while SQLite output stops moving, or a crash loop firing 200 duplicate alert emails overnight.

`mac-autopilot` runs on a 5-minute `launchd` timer and handles recovery automatically:

```mermaid
flowchart TD
  TICK["Every 5 Min (launchd)"] --> DRIFT["1. Restore Disabled/Unloaded Plists<br/>(respects intentional_pause.json)"]
  DRIFT --> TP["2. Probe Real SQLite Throughput<br/>(detects hung live PIDs)"]
  TP --> RETRY["3. Bounded 1-Shot Crash Retry<br/>(per-job cooldown)"]
  RETRY --> DISK["4. Low-Disk Stale .part Sweeper<br/>& HTTP Origin Probes"]
  DISK --> ALERT["5. 24h-Deduped Exception Alert<br/>(Webhook or Resend)"]
```

## Quickstart

```bash
git clone https://github.com/shinnjr/mac-autopilot.git
cd mac-autopilot
pip install -e .
```

Copy `examples/autopilot.example.json` to `~/.config/mac-autopilot/autopilot.json`, then run a safe read-only pass:

```bash
mac-autopilot --dry-run --json
```

Environment variables for optional exception alerts (at most 1 alert per recurring bug every 24h):

- `AUTOPILOT_WEBHOOK_URL`: JSON webhook (`{"subject", "text"}`)
- Or Resend email delivery: `RESEND_API_KEY`, `RESEND_FROM_EMAIL`, `AUTOPILOT_ALERT_EMAIL`

## Verification

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

All Rights Reserved (Source-Available, View-Only). See [LICENSE](LICENSE).
