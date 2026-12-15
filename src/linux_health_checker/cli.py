import argparse
import fcntl
import json
import os
import re
import socket
import sqlite3
import sys
import tempfile
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from linux_health_checker import METRICS, __version__
from linux_health_checker.checks.cpu import diagnose_cpu
from linux_health_checker.checks.disk import diagnose_disk
from linux_health_checker.checks.http import diagnose_http
from linux_health_checker.checks.memory import diagnose_ram
from linux_health_checker.checks.services import check_service
from linux_health_checker.history import History, parse_history
from linux_health_checker.metrics import (
    get_cpu_usage,
    get_disk_usage,
    get_inode_usage,
    get_load_average,
    get_memory_usage,
    get_swap_usage,
    get_uptime,
)
from linux_health_checker.reporting import (
    render_cpu_diagnostic,
    render_disk_diagnostic,
    render_http_diagnostic,
    render_ram_diagnostic,
    render_report,
)
from linux_health_checker.runtime import proc_directory, state_directory
from linux_health_checker.watch import run_watch, watch_stop

METRIC_EXIT_CODES = {"OK": 0, "WARNING": 1, "CRITICAL": 2, "UNKNOWN": 3}
SERVICE_STATUS = {True: "ACTIVE", False: "INACTIVE", None: "ERROR"}
HTTP_REPORT_BUDGET = 20  # Leave room for resource checks within systemd's 30-second limit.


def get_status(usage: float | None,
               warning: float=80,
               critical: float=90) -> str:
    if usage is None:
        return "UNKNOWN"

    if usage >= critical:
        return "CRITICAL"
    elif usage >= warning:
        return "WARNING"
    else:
        return "OK"

def get_exit_code(status: str) -> int:
    return METRIC_EXIT_CODES[status]


def overall_exit_code(codes):
    codes = set(codes)
    critical = METRIC_EXIT_CODES["CRITICAL"]
    return critical if critical in codes else max(codes)


def valid_unit(name):
    return re.fullmatch(r"[a-zA-Z0-9_:@.][a-zA-Z0-9_:@.\\-]*", name) is not None


def load_config(path: Path):
    with path.open("rb") as file:
        settings = tomllib.load(file)

    history = parse_history(settings.pop("history", {}))
    services = settings.pop("services", None)
    if services is not None:
        if "ssh" in settings or not isinstance(services, dict):
            raise ValueError("use a [services] table without [ssh]")
        for unit, enabled in services.items():
            if not isinstance(enabled, bool) or not valid_unit(unit):
                raise ValueError(f"invalid service entry {unit!r}")

    defaults = {
        "cpu": {"warning": 80, "critical": 90},
        "ram": {"warning": 80, "critical": 90},
        "disk": {"warning": 80, "critical": 90, "path": "/"},
        "ssh": {"unit": "ssh.service"},
        "swap": {"warning": 80, "critical": 90},
        "inodes": {"warning": 80, "critical": 90},
        "http": {"urls": [], "timeout": 3, "affects_overall": {}},
        "report": {"format": "text"},
        "state": {"track_status": False},
    }
    for section, values in settings.items():
        if section not in defaults or not isinstance(values, dict):
            raise ValueError(f"invalid section {section!r}")
        for key, value in values.items():
            if key not in defaults[section]:
                raise ValueError(f"unknown setting {section}.{key}")
            default = defaults[section][key]
            accepted = (int, float) if type(default) is int else (type(default),)
            if section == "http" and key == "urls":
                accepted = (list, dict)
            if type(value) not in accepted:
                raise ValueError(f"invalid type for {section}.{key}")
            defaults[section][key] = value

    for metric in METRICS:
        limits = defaults[metric]
        if not (0 <= limits["warning"] < limits["critical"] <= 100):
            raise ValueError(f"{metric} thresholds must satisfy 0 <= warning < critical <= 100")
    if not Path(defaults["disk"]["path"]).is_absolute():
        raise ValueError("disk.path must be absolute")
    if not valid_unit(defaults["ssh"]["unit"]):
        raise ValueError("ssh.unit must be a systemd unit name")
    if defaults["report"]["format"] not in {"text", "json"}:
        raise ValueError("report.format must be text or json")

    if services is None:
        services = {defaults["ssh"]["unit"]: True}
    defaults["services"] = [unit for unit, enabled in services.items() if enabled]
    if not 0 < defaults["http"]["timeout"] <= 10:
        raise ValueError("http.timeout must be between 0 (exclusive) and 10 seconds")
    urls = defaults["http"]["urls"]
    if isinstance(urls, dict):
        for name in urls:
            if not name or not name.isprintable() or name.strip() != name or name.startswith("=== "):
                raise ValueError("invalid HTTP check name")
        addresses = urls.values()
    else:
        addresses = urls
    for url in addresses:
        if not isinstance(url, str) or not url.isascii() or any(c.isspace() for c in url):
            raise ValueError("invalid HTTP URL")
        target = urlsplit(url)
        if (target.scheme not in ("http", "https") or not target.hostname
                or target.username is not None or target.query or target.fragment
                or target.port == 0 or any(ord(c) < 32 or ord(c) == 127 for c in url)):
            raise ValueError("expected HTTP(S) URL without credentials, query or fragment")
    if isinstance(urls, list):
        if len(set(urls)) != len(urls):
            raise ValueError("duplicate HTTP URL")
        defaults["http"]["urls"] = {url: url for url in urls}
    for name, affects_overall in defaults["http"]["affects_overall"].items():
        if name not in defaults["http"]["urls"]:
            raise ValueError(f"http.affects_overall references unknown check {name!r}")
        if affects_overall is not True and affects_overall is not False:
            raise ValueError(f"http.affects_overall for {name!r} must be true or false")
    defaults["history"] = history
    return defaults


def parse_args():
    parser = argparse.ArgumentParser(
        description="Linux Server Health Checker"
    )

    parser.add_argument("command", nargs="?", choices=("watch",), help="Run continuous monitoring")
    parser.add_argument(
        "--interval", type=int, metavar="SECONDS",
        help="Watch delay after each report (1–86400 seconds, default: 300)",
    )
    parser.add_argument("--version", action="version", version=f"Linux Health Checker {__version__}")

    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).resolve().with_name("config.toml"),
        help="Path to configuration (default: config.toml bundled with the package)",
    )

    parser.add_argument(
        "--warning",
        type=float,
        help="Override the warning threshold for all percentage metrics",
    )

    parser.add_argument(
        "--critical",
        type=float,
        help="Override the critical threshold for all percentage metrics",
    )

    parser.add_argument(
        "--format",
        choices=("text", "json", "pretty"),
        help="Override the report format",
    )

    diagnostics = parser.add_mutually_exclusive_group()
    diagnostics.add_argument(
        "--diagnose",
        metavar="NAME",
        help="Diagnose a configured HTTP endpoint by name, disk, ram or cpu",
    )
    diagnostics.add_argument(
        "--diagnose-disk",
        action="store_true",
        help="Diagnose the configured disk path",
    )
    diagnostics.add_argument(
        "--diagnose-ram",
        action="store_true",
        help="Diagnose RAM, swap and process memory",
    )
    diagnostics.add_argument(
        "--diagnose-cpu",
        action="store_true",
        help="Diagnose CPU load and rank processes",
    )

    parser.add_argument(
        "--track-status",
        action="store_true",
        help="Track status changes using the default state file",
    )

    parser.add_argument(
        "--state-file",
        type=Path,
        default=os.getenv("LINUX_HEALTH_CHECKER_STATE_FILE") or None,
        help="Save statuses and write status changes to stderr",
    )

    args = parser.parse_intermixed_args()

    if args.command == "watch":
        if args.diagnose is not None or args.diagnose_disk or args.diagnose_ram or args.diagnose_cpu:
            parser.error("watch cannot be combined with diagnostics")
        if args.interval is None:
            args.interval = 300
        elif not 1 <= args.interval <= 86400:
            parser.error("--interval must be between 1 and 86400 seconds")
    elif args.interval is not None:
        parser.error("--interval requires watch")

    try:
        config = load_config(args.config)
    except (OSError, TypeError, ValueError) as exc:
        parser.exit(4, f"{parser.prog}: could not load config {args.config}: {exc}\n")

    args.thresholds = {}
    for metric in METRICS:
        warning = config[metric]["warning"] if args.warning is None else args.warning
        critical = config[metric]["critical"] if args.critical is None else args.critical
        if not (0 <= warning < critical <= 100):
            parser.error(f"{metric} thresholds must satisfy 0 <= warning < critical <= 100")
        args.thresholds[metric] = (warning, critical)

    try:
        args.proc = proc_directory()
    except ValueError as exc:
        parser.error(str(exc))
    args.disk_path = config["disk"]["path"]
    args.services = config["services"]
    args.http = config["http"]
    args.format = args.format or config["report"]["format"]
    if args.diagnose not in args.http["urls"]:
        args.diagnose_disk = args.diagnose_disk or args.diagnose == "disk"
        args.diagnose_ram = args.diagnose_ram or args.diagnose == "ram"
        args.diagnose_cpu = args.diagnose_cpu or args.diagnose == "cpu"
    if args.diagnose_disk or args.diagnose_ram or args.diagnose_cpu:
        return args

    if args.diagnose is not None:
        if args.diagnose not in args.http["urls"]:
            available = ", ".join(args.http["urls"]) or "(none)"
            parser.error(f"unknown HTTP check {args.diagnose!r}; configured checks: {available}")
        return args

    track_default = (args.track_status or config["state"]["track_status"]) and args.state_file is None
    args.history = None
    if track_default or config["history"] is not None:
        try:
            directory = state_directory()
        except ValueError as exc:
            parser.error(str(exc))
        if track_default:
            args.state_file = directory / "status.json"
        if config["history"] is not None:
            args.history = History(directory / "history.db", config["history"])

    return args

def write_status_changes(state_file: Path, statuses: dict[str, str]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file = state_file.with_name(state_file.name + ".lock")
    with lock_file.open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            previous = json.loads(state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            previous = None
        else:
            if not isinstance(previous, dict) or not {"cpu", "ram", "disk"} <= previous.keys():
                raise ValueError("invalid state fields")
            for name, status in previous.items():
                if name == "ssh" or name.startswith("service:"):
                    allowed = SERVICE_STATUS.values()
                elif name.startswith("http:"):
                    allowed = ("UP", "DOWN")
                elif name in METRICS:
                    allowed = METRIC_EXIT_CODES
                else:
                    raise ValueError("invalid state fields")
                if not isinstance(status, str) or status not in allowed:
                    raise ValueError(f"invalid saved status for {name}")

        if previous == statuses:
            return

        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=state_file.parent,
                prefix=f".{state_file.name}.", delete=False,
            ) as file:
                temp_path = Path(file.name)
                json.dump(statuses, file)
                file.write("\n")
            temp_path.replace(state_file)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

        if previous is None:
            return

        for name, current in statuses.items():
            if name in previous and previous[name] != current:
                print(json.dumps({
                    "event": "status_change",
                    "check": name,
                    "previous": previous[name],
                    "current": current,
                }, ensure_ascii=False), file=sys.stderr)


def collect_report(warning, critical, thresholds, disk_path, services, http_checks, *, proc=Path("/proc")):
    if http_checks is None:
        http_checks = {"urls": {}, "timeout": 3}
    report = {
        "hostname": socket.gethostname(),
        "uptime_seconds": get_uptime(proc),
        "load_average": get_load_average(proc),
    }
    usages = {
        "cpu": get_cpu_usage(proc),
        "ram": get_memory_usage(proc),
        "disk": get_disk_usage(disk_path),
        "swap": get_swap_usage(proc),
        "inodes": get_inode_usage(disk_path),
    }
    statuses = {}
    codes = []
    for name, usage in usages.items():
        limits = (thresholds or {}).get(name, (warning, critical))
        status = get_status(usage, *limits)
        report[name] = {"usage_percent": usage, "status": status}
        statuses[name] = status
        codes.append(get_exit_code(status))

    report["services"] = {}
    report["http"] = {}
    http_deadline = time.monotonic() + HTTP_REPORT_BUDGET
    http_policy = http_checks.get("affects_overall", {})
    urls = http_checks["urls"]
    scheduled_checks = sorted(urls, key=lambda name: not http_policy.get(name, True))
    with ThreadPoolExecutor(max_workers=8) as pool:
        units = {unit: pool.submit(check_service, unit) for unit in services}
        endpoints = {
            name: pool.submit(diagnose_http, urls[name], http_checks["timeout"], report_deadline=http_deadline)
            for name in scheduled_checks
        }
        for unit, task in units.items():
            result = task.result()
            status = SERVICE_STATUS[result]
            report["services"][unit] = status
            if unit in ("ssh", "ssh.service"):
                report["ssh"] = {"status": status}
                statuses["ssh"] = status
            else:
                statuses[f"service:{unit}"] = status
            codes.append({True: 0, False: 2, None: 3}[result])
        for name in urls:
            result = endpoints[name].result()
            check = {"status": result["status"], "code": result["code"]}
            if result["code"] is None:
                check["error"] = result["steps"][-1]
            if http_policy.get(name, True):
                codes.append(0 if result["status"] == "UP" else 2)
            else:
                check["affects_overall"] = False
            report["http"][name] = check
            statuses[f"http:{name}"] = result["status"]

    overall_code = overall_exit_code(codes)
    report["overall"] = next(name for name, code in METRIC_EXIT_CODES.items() if code == overall_code)
    report["incomplete_checks"] = [name for name, status in statuses.items() if status in {"UNKNOWN", "ERROR"}]
    return report, statuses, overall_code


def report_color_enabled(output_format):
    return (
        output_format == "pretty"
        and sys.stdout.isatty()
        and "NO_COLOR" not in os.environ
        and os.getenv("TERM") != "dumb"
    )


def run_once(
    warning=80, critical=90, *, output_format="text", state_file=None,
    thresholds=None, disk_path="/", ssh_unit="ssh", services=None, http_checks=None, proc=Path("/proc"),
    history: History | None = None,
) -> int:
    if services is None:
        services = [ssh_unit]
    report, statuses, overall_code = collect_report(
        warning, critical, thresholds, disk_path, services, http_checks, proc=proc,
    )
    if history is not None:
        finished_at_us = time.time_ns() // 1_000
    print(render_report(report, output_format, color=report_color_enabled(output_format)), flush=True)

    state_failed = False
    if state_file is not None:
        try:
            write_status_changes(state_file, statuses)
        except (OSError, ValueError) as exc:
            print(f"Could not update state {state_file}: {exc}", file=sys.stderr)
            state_failed = True
    if history is not None:
        try:
            warning_message = history.record(report, finished_at_us)
            if warning_message:
                print(f"History {history.path}: {warning_message}", file=sys.stderr)
        except (OSError, sqlite3.Error) as exc:
            print(f"Could not update history {history.path}: {exc}", file=sys.stderr)
    return 4 if state_failed else overall_code


def main(
    warning=80, critical=90, *, output_format="text", state_file=None,
    thresholds=None, disk_path="/", ssh_unit="ssh", services=None, http_checks=None, proc=Path("/proc"),
    history: History | None = None,
):
    code = run_once(
        warning,
        critical,
        output_format=output_format,
        state_file=state_file,
        thresholds=thresholds,
        disk_path=disk_path,
        ssh_unit=ssh_unit,
        services=services,
        http_checks=http_checks,
        proc=proc,
        history=history,
    )
    sys.exit(code)


def diagnose_resource(args):
    try:
        if args.diagnose_cpu:
            resource = "CPU"
            fields = (("cpu", "cpu"),)
            renderer = render_cpu_diagnostic
            diagnostic = diagnose_cpu(args.proc)
        elif args.diagnose_ram:
            resource = "RAM"
            fields = (("ram", "ram"), ("swap", "swap"))
            renderer = render_ram_diagnostic
            diagnostic = diagnose_ram(args.proc)
        else:
            resource = "disk"
            fields = (("space", "disk"), ("inodes", "inodes"))
            renderer = render_disk_diagnostic
            diagnostic = diagnose_disk(args.disk_path)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Could not diagnose {resource}: {exc}", file=sys.stderr)
        return 3

    for field, metric in fields:
        result = diagnostic[field]
        result["status"] = get_status(result["usage_percent"], *args.thresholds[metric])
    code = overall_exit_code(get_exit_code(diagnostic[field]["status"]) for field, _ in fields)
    print(renderer(diagnostic, args.format, color=report_color_enabled(args.format)))
    return code


def cli():
    args = parse_args()
    if args.diagnose_disk or args.diagnose_ram or args.diagnose_cpu:
        return diagnose_resource(args)

    if args.diagnose is not None:
        diagnostic = diagnose_http(args.http["urls"][args.diagnose], args.http["timeout"])
        print(render_http_diagnostic(args.diagnose, diagnostic, args.format))
        return 0 if diagnostic["status"] == "UP" else 2

    report_options = {
        "output_format": args.format,
        "state_file": args.state_file,
        "thresholds": args.thresholds,
        "disk_path": args.disk_path,
        "proc": args.proc,
        "services": args.services,
        "http_checks": args.http,
        "history": args.history,
    }
    if args.command == "watch":
        with watch_stop() as (stopped, wait):
            return run_watch(partial(run_once, **report_options), args.interval, stopped, wait)
    main(**report_options)
