import json
import re
import sys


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


def check_report(before, after):
    new_ids = after.keys() - before.keys()
    if len(new_ids) != 1:
        sys.exit(f"Expected one new service invocation, found {len(new_ids)}")

    lines = after[next(iter(new_ids))]
    if "=== SERVER HEALTH REPORT ===" not in lines:
        sys.exit("Missing report header")

    for field in ("SSH:", "CPU:", "RAM:", "Disk:"):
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
        if field == "SSH:":
            valid = value in {"ACTIVE", "INACTIVE", "ERROR"}
        else:
            valid = valid_metric(value)
        if not valid:
            sys.exit(f"Invalid report field: {field}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Usage: check_smoke_report.py <before.json> <after.json>")
    check_report(read_runs(sys.argv[1]), read_runs(sys.argv[2]))
