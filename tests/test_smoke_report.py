import json

import pytest

from deploy.check_smoke_report import check_report, read_runs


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
