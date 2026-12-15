import json
import re
import sys
import tomllib
from pathlib import Path


def read_runs(path):
    runs = {}

    with open(path) as lines:
        for line in lines:
            entry = json.loads(line)

            invocation_id = entry.get("_SYSTEMD_INVOCATION_ID")
            message = entry.get("MESSAGE")

            if not invocation_id or not isinstance(message, str):
                continue

            if invocation_id not in runs:
                runs[invocation_id] = []
            runs[invocation_id].extend(message.splitlines())

    return runs


def valid_metric(value):
    # Older releases print None% when a metric is unavailable.
    if value in {"None% [UNKNOWN]", "N/A [UNKNOWN]"}:
        return True
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)% \[(OK|WARNING|CRITICAL)\]", value)
    return match is not None and float(match[1]) <= 100


def validate_checks(services, endpoints, config):
    if not isinstance(services, dict) or not isinstance(endpoints, dict):
        sys.exit("Invalid service or HTTP report")
    if any(status not in ("ACTIVE", "INACTIVE", "ERROR") for status in services.values()):
        sys.exit("Invalid service status")
    if any(status not in ("UP", "DOWN") for status in endpoints.values()):
        sys.exit("Invalid HTTP status")
    if config is not None:
        legacy_unit = config.get("ssh", {}).get("unit", "ssh.service")
        units = config.get("services", {legacy_unit: True})
        if set(services) != {unit for unit, enabled in units.items() if enabled}:
            sys.exit("Reported services do not match configuration")
        if set(endpoints) != set(config.get("http", {}).get("urls", [])):
            sys.exit("Reported HTTP checks do not match configuration")


def check_json_report(lines, config=None):
    reports = []
    for line in lines:
        if not line.lstrip().startswith("{"):
            continue
        try:
            report = json.loads(line)
        except ValueError:
            continue
        if isinstance(report, dict) and "event" not in report:
            reports.append(report)

    if len(reports) != 1:
        sys.exit("Missing report header" if not reports else "Multiple JSON reports")

    report = reports[0]
    fields = ("cpu", "ram", "disk", "ssh")
    if "services" in report or "overall" in report:
        fields = ("cpu", "ram", "disk", "swap", "inodes")
        if report.get("overall") not in ("OK", "WARNING", "CRITICAL", "UNKNOWN"):
            sys.exit("Invalid overall status")
        http = report.get("http")
        if not isinstance(http, dict) or not all(isinstance(item, dict) for item in http.values()):
            sys.exit("Invalid HTTP report")
        validate_checks(report.get("services"), {url: item.get("status") for url, item in http.items()}, config)
    for name in fields:
        field = report.get(name)
        if not isinstance(field, dict):
            sys.exit(f"Missing or invalid JSON report field: {name}")
        status = field.get("status")
        if name == "ssh":
            valid = status in ("ACTIVE", "INACTIVE", "ERROR")
        else:
            usage = field.get("usage_percent")
            valid = "usage_percent" in field and (
                (usage is None and status == "UNKNOWN")
                or (
                    type(usage) in (int, float)
                    and 0 <= usage <= 100
                    and status in ("OK", "WARNING", "CRITICAL")
                )
            )
        if not valid:
            sys.exit(f"Invalid JSON report field: {name}")


def check_text_sections(lines, config):
    section = None
    services = {}
    endpoints = {}
    fields = []
    for raw in lines:
        line = raw.strip()
        if line.startswith("=== "):
            section = line
        elif section in ("=== SERVER HEALTH REPORT ===", "=== OVERALL ==="):
            fields.append(line)
        elif section == "=== SERVICES ===":
            unit, sep, status = line.rpartition(": ")
            if not sep or unit in services:
                sys.exit("Invalid service entry")
            services[unit] = status
        elif section == "=== HTTP ===":
            match = re.fullmatch(r"(.+) (?:[0-9]{3}|N/A) \[(UP|DOWN)\](?: \([^()]+\))?", line)
            if not match or match[1] in endpoints:
                sys.exit("Invalid HTTP entry")
            endpoints[match[1]] = match[2]
    validate_checks(services, endpoints, config)
    return fields


def check_report(before, after, config=None, *, expected_release=None):
    new_ids = after.keys() - before.keys()
    if len(new_ids) != 1:
        sys.exit(f"Expected one new service invocation, found {len(new_ids)}")

    lines = after[next(iter(new_ids))]
    if expected_release is not None:
        markers = [line for line in lines if line.startswith("Linux Health Checker smoke release: ")]
        if markers != [f"Linux Health Checker smoke release: {expected_release}"]:
            sys.exit(f"Smoke report does not identify the expected release: {expected_release}")

    for line in lines:
        if line.startswith("Could not update history "):
            sys.exit(f"Smoke check failed: {line}")

    if "=== SERVER HEALTH REPORT ===" not in lines:
        check_json_report(lines, config)
        return

    fields = ("SSH:", "CPU:", "RAM:", "Disk:")
    if "=== OVERALL ===" in lines:
        lines = check_text_sections(lines, config)
        fields = ("CPU:", "RAM:", "Disk:", "Swap:", "Inodes:", "Status:")
    for field in fields:
        values = [
            line.strip().removeprefix(field).strip()
            for line in lines
            if line.lstrip().startswith(field)
        ]
        if not values:
            sys.exit(f"Missing report field: {field}")
        if len(values) > 1:
            sys.exit(f"Duplicate report field: {field}")
        value = values[0]
        if field == "Status:":
            valid = value in ("OK", "WARNING", "CRITICAL", "UNKNOWN")
        elif field == "SSH:":
            valid = value in {"ACTIVE", "INACTIVE", "ERROR"}
        else:
            valid = valid_metric(value)
        if not valid:
            sys.exit(f"Invalid report field: {field}")


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        sys.exit("Usage: check_smoke_report.py <before.json> <after.json> [expected-release]")
    path = Path("/opt/linux-health-checker/config.toml")
    config = tomllib.loads(path.read_text()) if path.exists() else None
    expected_release = sys.argv[3] if len(sys.argv) == 4 else None
    check_report(read_runs(sys.argv[1]), read_runs(sys.argv[2]), config, expected_release=expected_release)
