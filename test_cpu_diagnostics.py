import json
import runpy
import sys
from pathlib import Path

import pytest

import health
from checker.checks import cpu
from checker.checks.cpu import ProcessSample
from checker.reporting import render_cpu_diagnostic


def write_process(proc, pid, name, *, user, system, start):
    directory = proc / str(pid)
    directory.mkdir(exist_ok=True)
    fields = ["R", *(["0"] * 19)]
    fields[11], fields[12], fields[19] = map(str, (user, system, start))
    (directory / "stat").write_text(f"{pid} ({name}) {' '.join(fields)}\n")


def test_cpu_snapshot_and_process_ranking(tmp_path, monkeypatch):
    (tmp_path / "stat").write_text("cpu  10 0 0 90 0 0 0 0\n")
    write_process(tmp_path, 11, "worker ) pool", user=10, system=5, start=1)
    write_process(tmp_path, 12, "old", user=15, system=3, start=2)
    write_process(tmp_path, 13, "idle", user=5, system=0, start=3)
    start_time = 100.0

    def advance(_):
        nonlocal start_time
        start_time += 1
        (tmp_path / "stat").write_text("cpu  60 0 0 140 0 0 0 0\n")
        write_process(tmp_path, 11, "worker ) pool", user=160, system=55, start=1)
        write_process(tmp_path, 12, "reused", user=500, system=5, start=20)
        write_process(tmp_path, 14, "new", user=500, system=5, start=21)

    monkeypatch.setattr(cpu.time, "monotonic", lambda: start_time)
    monkeypatch.setattr(cpu.time, "sleep", advance)
    monkeypatch.setattr(cpu.os, "sysconf", lambda _: 100)
    result = cpu.diagnose_cpu(tmp_path)

    assert result["cpu"]["usage_percent"] == 50
    assert result["sample_seconds"] == 1
    assert result["processes"]["complete"]
    assert result["processes"]["compared"] == 2
    assert result["processes"]["top"] == [
        {"pid": 11, "name": "worker ) pool", "cpu_percent": 200.0},
    ]


def test_bad_stat_and_timed_out_scan(tmp_path):
    (tmp_path / "1").mkdir()  # A PID that disappeared before its stat could be read.
    broken = tmp_path / "2"
    broken.mkdir()
    (broken / "stat").write_text("2 (worker) R")
    malformed = tmp_path / "3"
    malformed.mkdir()
    (malformed / "stat").write_text("3 worker R")
    assert cpu.scan_cpu_processes(tmp_path) == ({}, 2, False)
    assert cpu.scan_cpu_processes(tmp_path, timeout=0) == ({}, 0, True)


def test_deltas_use_elapsed_per_process():
    first = {
        11: ProcessSample("same", 35, 100, 1),
        12: ProcessSample("invalid", 50, 200, 1),
        13: ProcessSample("no time", 1, 300, 1),
    }
    second = {
        11: ProcessSample("same", 185, 100, 3),
        12: ProcessSample("invalid", 40, 200, 3),
        13: ProcessSample("no time", 2, 300, 1),
    }
    compared, ranked = cpu.rank_cpu_processes(first, second, ticks_per_second=100)
    assert compared == 1
    assert ranked == [{"pid": 11, "name": "same", "cpu_percent": 75.0}]


@pytest.fixture
def result():
    return {
        "cpu": {"usage_percent": 95},
        "load_average": [0.2, 0.4, 0.6],
        "sample_seconds": 1.02,
        "processes": {
            "complete": False,
            "unreadable": 2,
            "timed_out": True,
            "compared": 8,
            "top": [{"pid": 11, "name": "worker ) pool", "cpu_percent": 140.25}],
        },
    }


@pytest.mark.parametrize("arguments", [
    ["--diagnose-cpu"],
    ["--diagnose", "cpu"],
])
def test_cpu_cli_exit_status(result, arguments, tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.toml"
    config.write_text("[cpu]\ncritical = 90\n")
    state = tmp_path / "status.json"
    entry = Path(health.__file__)
    monkeypatch.setattr(cpu, "diagnose_cpu", lambda: result)
    monkeypatch.setattr(sys, "argv", [
        str(entry), "--config", str(config), "--state-file", str(state), "--format", "json", *arguments,
    ])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(entry), run_name="__main__")
    assert exc.value.code == 2
    output = json.loads(capsys.readouterr().out)
    assert output["cpu"]["status"] == "CRITICAL"
    assert output["processes"]["top"][0]["cpu_percent"] == 140.25
    assert not state.exists()


def test_cpu_pretty_report(result):
    result["cpu"]["status"] = "CRITICAL"
    output = render_cpu_diagnostic(result, "pretty", color=True)
    assert "\x1b[31mCRITICAL\x1b[0m" in output
    assert "Scan partial" in output
    assert "140.25%" in output
    assert "100% = one logical CPU" in output
    assert "worker ) pool" in output
    assert "time limit" in output
    assert "Unreadable process entries" in output

    result["processes"]["top"] = []
    assert "no CPU activity measured" in render_cpu_diagnostic(result, "text")
