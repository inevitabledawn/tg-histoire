# Copyright (C) 2026 inevitabledawn
# SPDX-License-Identifier: AGPL-3.0-only

#!/usr/bin/env python3
"""Host-side health observation; Cloud Monitoring detects missing host heartbeats."""

import json
import subprocess
import time
import tomllib
import urllib.request
from datetime import UTC, datetime
from pathlib import Path


def main() -> None:
    root = Path("/opt/histoire")
    request = urllib.request.Request(
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        token = json.load(response)["access_token"]
    project = json.loads((root / "monitor.json").read_text())["project"]
    config_path = root / "config.toml"
    multi = config_path.is_file() and "owner_ids" in tomllib.loads(config_path.read_text())
    try:
        result = subprocess.run(
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "histoire",
                "histoire",
                "status-multi" if multi else "status",
                "--config",
                "/config/config.toml",
            ],
            cwd=root,
            capture_output=True,
            timeout=15,
        )
        healthy = result.returncode == 0
    except subprocess.TimeoutExpired:
        healthy = False
    stamp = root / "backup-success"
    backup_ok = stamp.is_file() and time.time() - stamp.stat().st_mtime < 30 * 3600
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    series = [
        {
            "metric": {"type": "custom.googleapis.com/histoire/" + name},
            "resource": {"type": "global", "labels": {"project_id": project}},
            "points": [{"interval": {"endTime": now}, "value": {"doubleValue": float(value)}}],
        }
        for name, value in [("healthy", healthy), ("backup_healthy", backup_ok)]
    ]
    request = urllib.request.Request(
        f"https://monitoring.googleapis.com/v3/projects/{project}/timeSeries",
        data=json.dumps({"timeSeries": series}).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        response.read()
    print("health_metrics_sent")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("health_observation_failed") from None
