import json

from checker import METRICS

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


def render_pretty(report, *, color):
    overall = format_status(report["overall"], color)
    uptime = format_uptime(report["uptime_seconds"])
    load = format_load(report["load_average"])
    lines = [
        f"Linux Health Checker · {report['hostname']} · {overall}",
        f"Uptime {uptime}  |  Load (1/5/15 min) {load}",
    ]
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
            add_check(name, detail, result["status"])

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
            lines.append(f"    {name} {result['code'] or 'N/A'} [{result['status']}]")
    lines.extend(["=== OVERALL ===", f"    Status: {report['overall']}"])
    return "\n".join(lines)


def render_http_diagnostic(name, diagnostic, output_format):
    if output_format == "json":
        return json.dumps({"check": name, **diagnostic}, ensure_ascii=False)
    lines = [f"{name} [{diagnostic['status']}]"]
    for step in diagnostic["steps"]:
        lines.append(f"  {step['stage']:4} {step['status']:4} {step['detail']}")
    return "\n".join(lines)
