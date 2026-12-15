import re
import sys

import pytest

import linux_health_checker.cli as health
from linux_health_checker import METRICS
from linux_health_checker.reporting import render_report


@pytest.fixture
def report():
    return {
        "hostname": "ubuntu-lab",
        "overall": "CRITICAL",
        "uptime_seconds": 93600,
        "load_average": [0.2, 0.3, 0.4],
        **{name: {"usage_percent": 12, "status": "OK"} for name in METRICS},
        "disk": {"usage_percent": 94, "status": "CRITICAL"},
        "swap": {"usage_percent": None, "status": "UNKNOWN"},
        "services": {"ssh.service": "ACTIVE", "nginx.service": "INACTIVE"},
        "http": {
            "Backend": {"status": "DOWN", "code": 503},
            "Тестовый API": {"status": "DOWN", "code": None},
            "Google": {"status": "UP", "code": 204},
        },
    }


def test_pretty_sections_and_attention(report):
    report["incomplete_checks"] = ["swap"]
    output = render_report(report, "pretty")
    assert output.startswith("Linux Health Checker · ubuntu-lab · CRITICAL\n")
    assert "Incomplete checks: swap" in output
    assert "Uptime 1d 2h 0m  |  Load (1/5/15 min) 0.20 0.30 0.40" in output
    assert "Disk  94%  [CRITICAL]" in output
    assert "ssh.service  [ACTIVE]" in output
    assert "Google  HTTP 204  [UP]" in output
    assert output.split("Needs attention\n")[1].splitlines() == [
        "  • Disk · CRITICAL · 94%",
        "  • Swap · UNKNOWN · N/A",
        "  • nginx.service · INACTIVE",
        "  • Backend · DOWN · HTTP 503",
        "  • Тестовый API · DOWN · No HTTP response",
    ]


def test_pretty_omits_empty_sections(report):
    report["services"] = {}
    report["http"] = {}
    report["overall"] = "OK"
    for name in METRICS:
        report[name] = {"usage_percent": 0, "status": "OK"}
    output = render_report(report, "pretty")
    for section in ("Systemd services", "HTTP endpoints", "Needs attention"):
        assert section not in output
    assert "CPU  0%  [OK]" in output


@pytest.mark.parametrize("tty, no_color, term, colored", [
    (True, False, "xterm", True),
    (False, False, "xterm", False),
    (True, True, "xterm", False),
    (True, False, "dumb", False),
])
def test_pretty_cli_colors_and_exit(report, tty, no_color, term, colored, monkeypatch, capsys):
    monkeypatch.setattr(health, "collect_report", lambda *args, **kwargs: (report, {}, 2))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: tty)
    monkeypatch.setenv("TERM", term)
    if no_color:
        monkeypatch.setenv("NO_COLOR", "1")
    else:
        monkeypatch.delenv("NO_COLOR", raising=False)

    with pytest.raises(SystemExit) as exc:
        health.main(output_format="pretty")

    assert exc.value.code == 2
    output = capsys.readouterr().out
    assert ("\x1b[31mCRITICAL\x1b[0m" in output) == colored
    assert re.sub(r"\x1b\[\d+m", "", output) == render_report(report, "pretty") + "\n"
