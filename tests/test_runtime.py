import json
import sys
from pathlib import Path

import pytest

from linux_health_checker import cli, metrics

PROFILE = Path(__file__).resolve().parents[1] / "deploy/container.toml"


def test_external_proc_report(tmp_path, monkeypatch, capsys):
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "uptime").write_text("123.45 30")
    (proc / "loadavg").write_text("1.2 2.3 3.4 1/100 500")
    (proc / "meminfo").write_text(
        "MemTotal: 100 kB\nMemAvailable: 70 kB\nSwapTotal: 100 kB\nSwapFree: 90 kB\n"
    )
    (proc / "stat").write_text("cpu 10 0 0 90")
    monkeypatch.setattr(metrics.time, "sleep", lambda _: (proc / "stat").write_text("cpu 30 0 0 170"))
    monkeypatch.setenv("LINUX_HEALTH_CHECKER_PROC_ROOT", str(proc))
    monkeypatch.setenv("LINUX_HEALTH_CHECKER_STATE_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("LINUX_HEALTH_CHECKER_STATE_FILE", raising=False)
    monkeypatch.setattr(sys, "argv", ["lhc", "--config", str(PROFILE), "--format", "json", "--track-status"])
    with pytest.raises(SystemExit):
        cli.cli()
    report = json.loads(capsys.readouterr().out)
    assert report["uptime_seconds"] == 123
    assert report["load_average"] == [1.2, 2.3, 3.4]
    assert report["cpu"]["usage_percent"] == 20
    assert report["ram"]["usage_percent"] == 30
    assert report["swap"]["usage_percent"] == 10
    assert report["services"] == report["http"] == {}
    assert json.loads((tmp_path / "data/status.json").read_text())["cpu"] == "OK"


def test_missing_external_metrics_do_not_fall_back(tmp_path):
    for read in (metrics.get_cpu_usage, metrics.get_memory_usage, metrics.get_swap_usage,
                 metrics.get_uptime, metrics.get_load_average):
        assert read(tmp_path) is None


@pytest.mark.parametrize("variable", ["LINUX_HEALTH_CHECKER_PROC_ROOT", "LINUX_HEALTH_CHECKER_STATE_DIR"])
def test_relative_directory_rejected(monkeypatch, variable, capsys):
    monkeypatch.delenv("LINUX_HEALTH_CHECKER_STATE_FILE", raising=False)
    monkeypatch.setenv(variable, "relative")
    monkeypatch.setattr(sys, "argv", ["lhc", "--track-status"])
    with pytest.raises(SystemExit) as exc:
        cli.parse_args()
    assert exc.value.code == 2
    assert variable in capsys.readouterr().err


def test_explicit_state_file_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("LINUX_HEALTH_CHECKER_STATE_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LINUX_HEALTH_CHECKER_STATE_FILE", str(tmp_path / "smoke.json"))
    monkeypatch.setattr(sys, "argv", ["lhc", "--track-status"])
    assert cli.parse_args().state_file == tmp_path / "smoke.json"
