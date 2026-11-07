"""Synthetic checks for the host observer and offline backup failure path."""

import importlib.util
import io
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


@pytest.mark.parametrize(
    ("result", "backup_age", "expected"),
    [
        (0, 0, (1.0, 1.0)),
        (1, 31 * 3600, (0.0, 0.0)),
        ("timeout", 0, (0.0, 1.0)),
    ],
)
def test_host_observer_reports_bot_and_backup_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: int | str, backup_age: int,
    expected: tuple[float, float],
) -> None:
    spec = importlib.util.spec_from_file_location("histoire_host_health", DEPLOY / "health.py")
    assert spec and spec.loader
    health = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(health)
    (tmp_path / "monitor.json").write_text('{"project":"test-project"}')
    stamp = tmp_path / "backup-success"
    stamp.touch()
    os.utime(stamp, (100000 - backup_age, 100000 - backup_age))
    monkeypatch.setattr(health, "Path", lambda unused: tmp_path)
    monkeypatch.setattr(health.time, "time", lambda: 100000)

    def fake_run(*args: object, **kwargs: object) -> SimpleNamespace:
        assert kwargs["timeout"] == 15
        if result == "timeout":
            raise subprocess.TimeoutExpired("docker compose", 15)
        return SimpleNamespace(returncode=result)

    monkeypatch.setattr(health.subprocess, "run", fake_run)
    sent = []

    def fake_urlopen(request: object, timeout: int) -> io.BytesIO:
        assert timeout in (10, 15)
        sent.append(request)
        return io.BytesIO(b'{"access_token":"synthetic"}' if len(sent) == 1 else b"{}")

    monkeypatch.setattr(health.urllib.request, "urlopen", fake_urlopen)
    health.main()
    assert len(sent) == 2
    payload = json.loads(sent[1].data)
    assert tuple(
        series["points"][0]["value"]["doubleValue"] for series in payload["timeSeries"]
    ) == expected


def test_offline_backup_restarts_bot_when_snapshot_fails(tmp_path: Path) -> None:
    source = (DEPLOY / "backup.sh").read_text()
    script = tmp_path / "backup.sh"
    script.write_text(
        source.replace("cd /opt/histoire", 'cd "$HISTOIRE_TEST_ROOT"').replace(
            "/run/lock/histoire-operations.lock", '"$HISTOIRE_TEST_ROOT/operations.lock"'
        )
    )
    (tmp_path / "operations.env").write_text("BACKUP_RECIPIENT=age1synthetic\nBACKUP_BUCKET=test\n")
    (tmp_path / ".env").write_text("HISTOIRE_IMAGE=synthetic\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        '#!/bin/bash\nprintf "%s %s\\n" "$1" "$2" >> "$HISTOIRE_TEST_TRACE"\n'
        'if [ "$1" = run ]; then exit 42; fi\n'
    )
    docker.chmod(0o700)
    flock = bin_dir / "flock"
    flock.write_text("#!/bin/bash\nexit 0\n")
    flock.chmod(0o700)
    trace = tmp_path / "trace"
    result = subprocess.run(
        ["/bin/bash", str(script)],
        env={
            **os.environ,
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "HISTOIRE_TEST_ROOT": str(tmp_path),
            "HISTOIRE_TEST_TRACE": str(trace),
        },
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 42
    assert trace.read_text().splitlines() == ["compose stop", "run --rm", "compose up"]
