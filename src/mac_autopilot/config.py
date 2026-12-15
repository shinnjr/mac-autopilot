"""Configuration and atomic JSON state helpers for mac-autopilot."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class AutopilotPaths:
    launch_agents_dir: Path
    config_path: Path
    pause_path: Path
    state_dir: Path

    @classmethod
    def from_env(
        cls,
        *,
        config_path: Path | None = None,
        pause_path: Path | None = None,
        state_dir: Path | None = None,
        launch_agents_dir: Path | None = None,
    ) -> AutopilotPaths:
        home = Path.home().resolve()
        cfg = config_path or Path(
            os.path.expanduser(
                os.environ.get("MAC_AUTOPILOT_CONFIG", str(home / ".config" / "mac-autopilot" / "autopilot.json"))
            )
        )
        pause = pause_path or Path(
            os.path.expanduser(
                os.environ.get("MAC_AUTOPILOT_PAUSE", str(home / ".config" / "mac-autopilot" / "intentional_pause.json"))
            )
        )
        st = state_dir or Path(
            os.path.expanduser(
                os.environ.get("MAC_AUTOPILOT_STATE_DIR", str(home / ".local" / "state" / "mac-autopilot"))
            )
        )
        la = launch_agents_dir or (home / "Library" / "LaunchAgents")
        return cls(launch_agents_dir=la, config_path=cfg, pause_path=pause, state_dir=st)

    @property
    def state_path(self) -> Path:
        return self.state_dir / "supervisor_state.json"

    @property
    def health_path(self) -> Path:
        return self.state_dir / "autopilot_health.json"


def load_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default
    return default


def save_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_paused_labels(pause_path: Path) -> set[str]:
    data = load_json(pause_path, {})
    if isinstance(data, dict):
        items = data.get("paused_labels") or data.get("paused") or []
        return {str(x) for x in items}
    if isinstance(data, list):
        return {str(x) for x in data}
    return set()
