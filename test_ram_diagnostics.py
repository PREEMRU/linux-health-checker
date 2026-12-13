import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

import health
from checker.checks import memory
from checker.reporting import render_ram_diagnostic


def write_process(proc, pid, status):
    directory = proc / str(pid)
    directory.mkdir()
    (directory / "status").write_text(status)


@pytest.fixture
def proc(tmp_path):
    (tmp_path / "meminfo").write_text(
        "MemTotal: 10000 kB\nMemAvailable: 1000 kB\nSwapTotal: 2500 kB\nSwapFree: 2000 kB\n"
    )
    write_process(tmp_path, 105, "Name: worker\nVmRSS: 1234 kB\n")
    write_process(tmp_path, 112, "Name: api\nVmRSS: 2800 kB\n")
    write_process(tmp_path, 101, "Name: helper\nVmRSS: 1234 kB\n")
    write_process(tmp_path, 9, "Name: kworker\n")
    (tmp_path / "116").mkdir()
    return tmp_path


def test_ram_summary_and_process_ranking(proc):
    diagnostic = memory.diagnose_ram(proc)
    assert diagnostic["ram"]["usage_percent"] == 90
    assert diagnostic["ram"]["available_bytes"] == 1000 * 1024
    assert diagnostic["swap"]["usage_percent"] == 20
    assert diagnostic["processes"]["complete"]
    assert diagnostic["processes"]["missing_rss"] == 1
    assert diagnostic["processes"]["disappeared"] == 1
    assert diagnostic["processes"]["top"] == [
        {"pid": 112, "name": "api", "rss_bytes": 2800 * 1024},
        {"pid": 101, "name": "helper", "rss_bytes": 1234 * 1024},
        {"pid": 105, "name": "worker", "rss_bytes": 1234 * 1024},
    ]
    assert [item["pid"] for item in memory.scan_processes(proc, top=2)["top"]] == [112, 101]


def test_ram_without_swap(proc):
    (proc / "meminfo").write_text(
        "MemTotal: 10 kB\nMemAvailable: 4 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"
    )
    assert memory.diagnose_ram(proc)["swap"]["usage_percent"] == 0


@pytest.mark.parametrize("meminfo, message", [
    ("MemTotal: 10 kB\n", "Missing field in meminfo"),
    ("MemTotal: 10 MB\nMemAvailable: 4 kB\n", "Invalid value for MemTotal"),
    ("MemTotal: 10 kB\nMemAvailable: 11 kB\n", "MemAvailable exceeds MemTotal"),
])
def test_bad_meminfo(tmp_path, meminfo, message):
    (tmp_path / "meminfo").write_text(meminfo)
    with pytest.raises(ValueError, match=message):
        memory.diagnose_ram(tmp_path)


def test_partial_process_scan(proc, monkeypatch):
    original = memory.read_process_rss

    def read_rss(path):
        if path.parent.name == "112":
            raise PermissionError("restricted")
        return original(path)

    monkeypatch.setattr(memory, "read_process_rss", read_rss)
    diagnostic = memory.diagnose_ram(proc)
    assert not diagnostic["processes"]["complete"]
    assert diagnostic["processes"]["unreadable"] == 1
    assert memory.scan_processes(proc, timeout=0)["timed_out"]
    diagnostic["processes"]["timed_out"] = True
    for target in ("ram", "swap"):
        diagnostic[target]["status"] = "OK"

    output = render_ram_diagnostic(diagnostic, "pretty", color=True)
    assert "Scan partial" in output
    assert "time limit" in output
    assert "Unreadable process entries: 1" in output
    assert "\x1b[32mOK\x1b[0m" in output


@pytest.mark.parametrize("mode", [("--diagnose", "ram"), ("--diagnose-ram",)])
def test_ram_cli(proc, monkeypatch, capsys, mode):
    entry = Path(health.__file__)
    config = proc / "config.toml"
    config.write_text('[ram]\nwarning = 80\ncritical = 90\n')
    state = proc / "status.json"
    diagnose_fixture = memory.diagnose_ram
    monkeypatch.setattr(memory, "diagnose_ram", lambda: diagnose_fixture(proc))
    monkeypatch.setattr(
        sys, "argv",
        [str(entry), "--config", str(config), "--state-file", str(state), "--format", "json", *mode],
    )
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(entry), run_name="__main__")
    assert exc.value.code == 2
    diagnostic = json.loads(capsys.readouterr().out)
    assert diagnostic["ram"]["status"] == "CRITICAL"
    assert diagnostic["swap"]["status"] == "OK"
    assert not state.exists()


def test_real_cli_diagnostic(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("")
    entry = Path(health.__file__)
    result = subprocess.run(
        [sys.executable, str(entry), "--config", str(config), "--diagnose-ram", "--format", "pretty"],
        check=False, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode in range(4)
    assert "RAM diagnostics" in result.stdout
    assert "Top processes by resident memory" in result.stdout
    assert "\x1b" not in result.stdout
