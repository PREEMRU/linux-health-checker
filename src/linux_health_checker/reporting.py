import json

from linux_health_checker import METRICS

STATUS_COLORS = {
    "OK": 32, "ACTIVE": 32, "UP": 32,
    "WARNING": 33, "UNKNOWN": 33,
    "CRITICAL": 31, "INACTIVE": 31, "ERROR": 31, "DOWN": 31,
}
HEALTHY_STATUSES = {"OK", "ACTIVE", "UP"}


def format_metric(usage: float | None, status: str) -> str:
    if usage is None:
        return "N/A [UNKNOWN]"
    return f"{usage}% [{status}]"


def format_uptime(seconds):
    if seconds is None:
        return "N/A"
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    return f"{days}d {hours}h {remainder // 60}m"


def format_load(load):
    return " ".join(f"{n:.2f}" for n in load) if load else "N/A"


def format_status(status, color):
    return f"\x1b[{STATUS_COLORS[status]}m{status}\x1b[0m" if color else status


def http_note(result):
    notes = []
    if error := result.get("error"):
        reason = "timeout" if error.get("timed_out") else "failed"
        notes.append(f"{error['stage']}: {reason}")
    if not result.get("affects_overall", True):
        notes.append("informational")
    return f" ({' | '.join(notes)})" if notes else ""


def render_pretty(report, *, color):
    overall = format_status(report["overall"], color)
    uptime = format_uptime(report["uptime_seconds"])
    load = format_load(report["load_average"])
    lines = [f"Linux Health Checker · {report['hostname']} · {overall}"]
    if incomplete := report.get("incomplete_checks"):
        lines.append(f"Incomplete checks: {', '.join(incomplete)}")
    lines.append(f"Uptime {uptime}  |  Load (1/5/15 min) {load}")
    attention = []

    def add_check(label, detail, status):
        display_status = format_status(status, color)
        display_detail = f"  {detail}" if detail else ""
        lines.append(f"  {label}{display_detail}  [{display_status}]")
        if status not in HEALTHY_STATUSES:
            detail = f" · {detail}" if detail else ""
            attention.append(f"  • {label} · {display_status}{detail}")

    lines.extend(["", "Resources"])
    for name in METRICS:
        check = report[name]
        usage = check["usage_percent"]
        label = name.upper() if name in ("cpu", "ram") else name.title()
        add_check(label, "N/A" if usage is None else f"{usage}%", check["status"])
    if report["services"]:
        lines.extend(["", "Systemd services"])
        for unit, status in report["services"].items():
            add_check(unit, "", status)
    if report["http"]:
        lines.extend(["", "HTTP endpoints"])
        for name, result in report["http"].items():
            code = result["code"]
            detail = f"HTTP {code}" if code is not None else "No HTTP response"
            add_check(name, detail + http_note(result), result["status"])

    if attention:
        lines.extend(["", "Needs attention", *attention])
    return "\n".join(lines)


def render_report(report, output_format, *, color=False):
    if output_format == "json":
        return json.dumps(report, ensure_ascii=False)
    if output_format == "pretty":
        return render_pretty(report, color=color)

    lines = [
        "=== SERVER HEALTH REPORT ===",
        f"    Hostname: {report['hostname']}",
        f"    Uptime: {format_uptime(report['uptime_seconds'])}",
        f"    Load: {format_load(report['load_average'])}",
    ]
    for name in METRICS:
        field = report[name]
        label = name.upper() if name in ("cpu", "ram") else name.title()
        value = format_metric(field["usage_percent"], field["status"])
        lines.append(f"    {label + ':':8}{value}")
    if report["services"]:
        lines.append("=== SERVICES ===")
        for unit, status in report["services"].items():
            lines.append(f"    {unit}: {status}")
    if report["http"]:
        lines.append("=== HTTP ===")
        for name, result in report["http"].items():
            lines.append(f"    {name} {result['code'] or 'N/A'} [{result['status']}]{http_note(result)}")
    lines.extend(["=== OVERALL ===", f"    Status: {report['overall']}"])
    if incomplete := report.get("incomplete_checks"):
        lines.append(f"    Incomplete checks: {', '.join(incomplete)}")
    return "\n".join(lines)


def render_http_diagnostic(name, diagnostic, output_format):
    if output_format == "json":
        return json.dumps({"check": name, **diagnostic}, ensure_ascii=False)
    lines = [f"{name} [{diagnostic['status']}]"]
    for step in diagnostic["steps"]:
        lines.append(f"  {step['stage']:4} {step['status']:4} {step['detail']}")
    return "\n".join(lines)


def format_bytes(size):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(size) < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"
        size /= 1024


def display_label(text):
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def usage_table(rows, color):
    lines = [
        f"  {'Resource':<9} {'Used':>11} {'Available':>11} {'Total':>11} {'Use':>8}  Status",
        "  " + "─" * 66,
    ]
    for label, item, used, available, total in rows:
        usage = item["usage_percent"]
        percentage = "N/A" if usage is None else f"{usage:.2f}%"
        status = format_status(item["status"], color)
        lines.append(f"  {label:<9} {used:>11} {available:>11} {total:>11} {percentage:>8}  {status}")
    return lines


def render_disk_diagnostic(report, output_format, *, color=False):
    if output_format == "json":
        return json.dumps(report)

    space = report["space"]
    inodes = report["inodes"]
    scan = report["scan"]
    scope = "complete" if scan["complete"] else "partial"
    lines = [
        "Disk diagnostics",
        f"  Path    {display_label(report['path'])}",
        f"  Scan {scope} · {scan['entries']:,} entries examined",
        "",
        "Filesystem",
    ]
    rows = (
        ("Space", space, format_bytes(space["used_bytes"]),
         format_bytes(space["available_bytes"]), format_bytes(space["total_bytes"])),
        ("Inodes", inodes, f"{inodes['used']:,}", f"{inodes['available']:,}", f"{inodes['total']:,}"),
    )
    lines.extend(usage_table(rows, color))

    for title, key in (
        ("Largest directories", "largest_directories"),
        ("Largest files", "largest_files"),
    ):
        lines.extend(["", title])
        items = scan[key]
        if not items:
            lines.append("  (none found)")
            continue
        lines.append(f"  {'#':>2}  {'Allocated':>11}  Path")
        for rank, item in enumerate(items, start=1):
            lines.append(f"  {rank:>2}  {format_bytes(item['bytes']):>11}  {display_label(item['path'])}")

    notes = []
    if scan["limit_reached"]:
        notes.append(f"  • Scan stopped at the {scan['limit_reached']} limit.")
    if scan["skipped_filesystems"]:
        notes.append(f"  • Skipped entries on other filesystems: {scan['skipped_filesystems']:,}")
    if scan["error_count"]:
        notes.append(f"  • Unreadable entries or directories: {scan['error_count']:,}")
        for error in scan["errors"]:
            notes.append(f"    {display_label(error['path'])} · {display_label(error['reason'])}")
    if notes:
        lines.extend(["", "Scan notes", *notes])
    return "\n".join(lines)


def render_ram_diagnostic(report, output_format, *, color=False):
    if output_format == "json":
        return json.dumps(report)

    scan = report["processes"]
    scope = "complete" if scan["complete"] else "partial"
    lines = [
        "RAM diagnostics",
        f"  Scan {scope} · {scan['examined']:,} visible PIDs examined",
        "",
        "Memory",
    ]
    rows = (
        (name.upper(), item, format_bytes(item["used_bytes"]),
         format_bytes(item["available_bytes"]), format_bytes(item["total_bytes"]))
        for name, item in (("ram", report["ram"]), ("swap", report["swap"]))
    )
    lines.extend(usage_table(rows, color))
    lines.extend(["", "Top processes by resident memory"])
    if scan["top"]:
        lines.append(f"  {'#':>2}  {'PID':>7}  {'RSS':>11}  Process")
        for rank, process in enumerate(scan["top"], start=1):
            name = display_label(process["name"])
            rss = format_bytes(process["rss_bytes"])
            lines.append(f"  {rank:>2}  {process['pid']:>7}  {rss:>11}  {name}")
    else:
        lines.append("  (no readable RSS values)")

    notes = []
    if scan["timed_out"]:
        notes.append("  • Process scan reached its time limit.")
    if scan["unreadable"]:
        notes.append(f"  • Unreadable process entries: {scan['unreadable']:,}")
    if scan["disappeared"]:
        notes.append(f"  • PIDs that disappeared during the scan: {scan['disappeared']:,}")
    if scan["missing_rss"]:
        notes.append(f"  • PIDs without an RSS value: {scan['missing_rss']:,}")
    if notes:
        lines.extend(["", "Scan notes", *notes])
    return "\n".join(lines)


def render_cpu_diagnostic(report, output_format, *, color=False):
    if output_format == "json":
        return json.dumps(report)

    cpu = report["cpu"]
    scan = report["processes"]
    usage = cpu["usage_percent"]
    percentage = "N/A" if usage is None else f"{usage:.2f}%"
    status = format_status(cpu["status"], color)
    scope = "complete" if scan["complete"] else "partial"
    lines = [
        "CPU diagnostics",
        f"  Total CPU     {percentage}  [{status}]",
        f"  Load (1/5/15 min) {format_load(report['load_average'])}",
        f"  Sample {report['sample_seconds']:.2f} s · Scan {scope} · {scan['compared']:,} PIDs compared",
        "",
        "Top processes by CPU",
        "  100% = one logical CPU",
    ]
    if scan["top"]:
        lines.append(f"  {'#':>2}  {'PID':>7}  {'CPU':>9}  Process")
        for rank, process in enumerate(scan["top"], start=1):
            name = display_label(process["name"])
            usage = f"{process['cpu_percent']:.2f}%"
            lines.append(f"  {rank:>2}  {process['pid']:>7}  {usage:>9}  {name}")
    else:
        lines.append("  (no CPU activity measured for comparable processes)")
    if scan["timed_out"] or scan["unreadable"]:
        lines.extend(["", "Scan notes"])
        if scan["timed_out"]:
            lines.append("  • A process scan reached its time limit.")
        if scan["unreadable"]:
            lines.append(f"  • Unreadable process entries across both samples: {scan['unreadable']:,}")
    return "\n".join(lines)
