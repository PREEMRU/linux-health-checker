import json
import sys
import tomllib

import pytest

from deploy.check_smoke_report import check_report, read_runs
from linux_health_checker import METRICS, cli


def test_json_report_with_status_event():
    report = {
        "cpu": {"usage_percent": 12.5, "status": "OK"},
        "ram": {"usage_percent": None, "status": "UNKNOWN"},
        "disk": {"usage_percent": 99, "status": "CRITICAL"},
        "ssh": {"status": "ACTIVE"},
    }
    event = {"event": "status_change", "check": "disk"}
    check_report({}, {"run": [json.dumps(report), json.dumps(event)]})

    report["disk"]["usage_percent"] = True
    with pytest.raises(SystemExit, match="Invalid JSON report field: disk"):
        check_report({}, {"run": [json.dumps(report)]})

HEADER = "=== SERVER HEALTH REPORT ==="
REPORT = [
    HEADER,
    "CPU: 0.0% [OK]",
    "RAM: 81% [WARNING]",
    "Disk: 100% [CRITICAL]",
    "SSH: INACTIVE",
]


def test_expected_smoke_release():
    marker = "Linux Health Checker smoke release: release-new"
    check_report({}, {"run": [marker, *REPORT]}, expected_release="release-new")
    with pytest.raises(SystemExit, match="Smoke report does not identify"):
        check_report({}, {"run": [marker, *REPORT]}, expected_release="release-old")
    with pytest.raises(SystemExit, match="Smoke report does not identify"):
        check_report({"old": [marker]}, {"old": [marker], "new": REPORT}, expected_release="release-new")


def test_new_report_from_journal(tmp_path):
    journal = tmp_path / "journal.json"
    entries = [
        {"MESSAGE": "systemd message without invocation ID"},
        {"_SYSTEMD_INVOCATION_ID": "old", "MESSAGE": "old report"},
        {"_SYSTEMD_INVOCATION_ID": "new", "MESSAGE": HEADER},
        {"_SYSTEMD_INVOCATION_ID": "new", "MESSAGE": "\n    ".join(REPORT[1:])},
    ]
    journal.write_text("\n".join(json.dumps(entry) for entry in entries))
    check_report({"old": []}, read_runs(journal))


@pytest.mark.parametrize("output_format", ["text", "json"])
@pytest.mark.parametrize("history_enabled", [True, False], ids=["unwritable-history", "disabled-history"])
def test_smoke_history_write_failure(tmp_path, monkeypatch, capsys, output_format, history_enabled):
    history_path = tmp_path / "history.db"
    history_path.mkdir()  # A directory at the database path forces a real SQLite error.
    config = tmp_path / "config.toml"
    config.write_text(f"[services]\n[history]\nenabled = {str(history_enabled).lower()}\n")
    monkeypatch.setenv("LINUX_HEALTH_CHECKER_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("LINUX_HEALTH_CHECKER_STATE_FILE", raising=False)
    monkeypatch.setattr(sys, "argv", ["lhc", "--config", str(config), "--format", output_format])
    report = {
        "hostname": "test-host", "uptime_seconds": None, "load_average": None,
        "overall": "OK", "services": {}, "http": {},
        **{name: {"usage_percent": 1, "status": "OK"} for name in METRICS},
    }
    monkeypatch.setattr(cli, "collect_report", lambda *args, **kwargs: (report, {}, 0))
    with pytest.raises(SystemExit) as checker:
        cli.cli()
    assert checker.value.code == 0
    captured = capsys.readouterr()

    before = {"old": ["Could not update history /old/history.db: database is locked"]}
    after_journal = tmp_path / "after.json"
    marker = "Linux Health Checker smoke release: release-new"
    messages = [marker, captured.out, *captured.err.splitlines()]
    entries = [{"_SYSTEMD_INVOCATION_ID": "old", "MESSAGE": before["old"][0]}]
    entries.extend({"_SYSTEMD_INVOCATION_ID": "new", "MESSAGE": message} for message in messages)
    after_journal.write_text("\n".join(json.dumps(entry) for entry in entries))
    after = read_runs(after_journal)
    smoke_config = tomllib.loads(config.read_text())
    if history_enabled:
        with pytest.raises(SystemExit, match="Smoke check failed: Could not update history") as smoke:
            check_report(before, after, smoke_config, expected_release="release-new")
        assert str(history_path) in str(smoke.value)
    else:
        assert captured.err == ""
        check_report(before, after, smoke_config, expected_release="release-new")
        assert history_path.is_dir()


@pytest.mark.parametrize("value", ["None% [UNKNOWN]", "N/A [UNKNOWN]"])
def test_unavailable_metric(value):
    check_report({}, {"run": [HEADER, f"CPU: {value}", *REPORT[2:]]})


@pytest.mark.parametrize("after", [{}, {"a": REPORT, "b": REPORT}])
def test_invocation_count(after):
    with pytest.raises(SystemExit, match="Expected one new service invocation"):
        check_report({}, after)


@pytest.mark.parametrize(
    "lines, error",
    [
        (REPORT[1:], "Missing report header"),
        (REPORT[:-1], "Missing report field: SSH:"),
        (REPORT + ["CPU: 1% [OK]"], "Duplicate report field: CPU:"),
        (REPORT[:-1] + ["SSH:"], "Invalid report field: SSH:"),
        (REPORT[:-1] + ["SSH: nonsense"], "Invalid report field: SSH:"),
    ],
)
def test_bad_report(lines, error):
    with pytest.raises(SystemExit, match=error):
        check_report({}, {"run": lines})


@pytest.mark.parametrize(
    "value", ["", "-1% [OK]", "150% [OK]", "x", "20% [BAD]", "N/A [OK]"]
)
def test_bad_metric(value):
    with pytest.raises(SystemExit, match="Invalid report field: CPU:"):
        check_report({}, {"run": [HEADER, f"CPU: {value}", *REPORT[2:]]})
