import json

from checker import METRICS


def format_metric(usage: float | None, status: str) -> str:
    if usage is None:
        return "N/A [UNKNOWN]"
    return f"{usage}% [{status}]"


def render_report(report, output_format):
    if output_format == "json":
        return json.dumps(report, ensure_ascii=False)

    seconds = report["uptime_seconds"]
    uptime = "N/A"
    if seconds is not None:
        days, remainder = divmod(seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        uptime = f"{days}d {hours}h {remainder // 60}m"
    load = report["load_average"]
    load_text = " ".join(f"{n:.2f}" for n in load) if load else "N/A"
    lines = [
        "=== SERVER HEALTH REPORT ===",
        f"    Hostname: {report['hostname']}",
        f"    Uptime: {uptime}",
        f"    Load: {load_text}",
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
