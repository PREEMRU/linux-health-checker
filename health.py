import argparse
import fcntl
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

METRIC_EXIT_CODES = {"OK": 0, "WARNING": 1, "CRITICAL": 2, "UNKNOWN": 3}
SERVICE_STATUS = {True: "ACTIVE", False: "INACTIVE", None: "ERROR"}
METRICS = ("cpu", "ram", "disk", "swap", "inodes")


def read_cpu_stats():
    try:
        with open('/proc/stat', 'r') as file:
            line = file.readline()

            values = [int(i) for i in line.split()[1:]]
            return values
    except (ValueError, OSError):
        return None

def get_cpu_usage():
    first = read_cpu_stats()

    if first is None: 
        return None
    
    time.sleep(1)
    second = read_cpu_stats()

    if second is None:
        return None

    total_delta = sum(second[:8]) - sum(first[:8])
    if total_delta == 0:
        return None
    
    idle_delta = sum(second[3:5]) - sum(first[3:5])

    return round(100 * (1 - idle_delta / total_delta), 2)

def get_memory_usage():
    memtotal = None
    memav = None
    try:
        with open('/proc/meminfo', 'r') as file:

            for line in file:
                if line.startswith('MemTotal'):
                    memtotal = int(line.split()[1])

                if line.startswith('MemAvailable'):
                    memav = int(line.split()[1])

        if memav is None or memtotal is None or memtotal == 0:
            return None
        
        return round(100 * (memtotal - memav) / memtotal, 2)
    
    except (ValueError, IndexError, OSError):
        return None

def get_disk_usage(path="/"):
    try:
        disk = shutil.disk_usage(path)

        if disk.total == 0:
            return None
        
        return round(100 * disk.used / disk.total, 2)
    except OSError:
        return None

def get_uptime():
    try:
        return int(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError, OverflowError):
        return None


def get_load_average():
    try:
        return list(os.getloadavg())
    except OSError:
        return None


def get_swap_usage():
    try:
        values = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith(("SwapTotal:", "SwapFree:")):
                key, value, *_ = line.split()
                values[key] = int(value)
        total, free = values["SwapTotal:"], values["SwapFree:"]
        if not 0 <= free <= total:
            return None
        if total == 0:
            return 0.0
        return round(100 * (total - free) / total, 2)
    except (OSError, ValueError, KeyError):
        return None


def get_inode_usage(path):
    try:
        stats = os.statvfs(path)
        if not stats.f_files or not 0 <= stats.f_ffree <= stats.f_files:
            return None
        return round(100 * (stats.f_files - stats.f_ffree) / stats.f_files, 2)
    except OSError:
        return None


def check_http(url, timeout):
    target = urlsplit(url)
    connection_type = (http.client.HTTPSConnection if target.scheme == "https"
                       else http.client.HTTPConnection)
    connection = connection_type(target.hostname, target.port, timeout=timeout)
    try:
        connection.request("GET", target.path or "/")
        with connection.getresponse() as response:
            return response.status
    except (OSError, http.client.HTTPException, UnicodeError):
        return None
    finally:
        connection.close()


def check_service(service_name: str) -> bool | None:
    try:
        result = subprocess.run(
            ['systemctl', 'is-active', service_name],
            capture_output=True, text=True, check=False, timeout=5
        )

        if result.returncode == 0:
            return True
        if result.returncode == 3 and result.stdout.strip() in {"inactive", "failed"}:
            return False
        return None
    except (subprocess.TimeoutExpired, OSError):
        return None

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


def valid_unit(name):
    return re.fullmatch(r"[a-zA-Z0-9_:@.][a-zA-Z0-9_:@.\\-]*", name) is not None


def load_config(path: Path):
    with path.open("rb") as file:
        settings = tomllib.load(file)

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
        "http": {"urls": [], "timeout": 3},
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
    return defaults


def parse_args():
    parser = argparse.ArgumentParser(
        description="Linux Server Health Checker"
    )

    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).resolve().with_name("config.toml"),
        help="Path to configuration (default: config.toml next to health.py)",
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
        choices=("text", "json"),
        help="Override the report format",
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

    args = parser.parse_args()

    try:
        config = load_config(args.config)
    except (OSError, ValueError) as exc:
        parser.exit(4, f"{parser.prog}: could not load config {args.config}: {exc}\n")

    args.thresholds = {}
    for metric in METRICS:
        warning = config[metric]["warning"] if args.warning is None else args.warning
        critical = config[metric]["critical"] if args.critical is None else args.critical
        if not (0 <= warning < critical <= 100):
            parser.error(f"{metric} thresholds must satisfy 0 <= warning < critical <= 100")
        args.thresholds[metric] = (warning, critical)

    args.disk_path = config["disk"]["path"]
    args.services = config["services"]
    args.http = config["http"]
    args.format = args.format or config["report"]["format"]
    if (args.track_status or config["state"]["track_status"]) and args.state_file is None:
        state_dir = Path(os.getenv("XDG_STATE_HOME") or "")
        if not state_dir.is_absolute():
            state_dir = Path.home() / ".local" / "state"
        args.state_file = state_dir / "linux-health-checker" / "status.json"

    return args

def format_metric(usage: float | None, status: str) -> str:
    if usage is None:
        return "N/A [UNKNOWN]"
    return f"{usage}% [{status}]"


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


def print_text_report(report):
    seconds = report["uptime_seconds"]
    uptime = "N/A"
    if seconds is not None:
        days, remainder = divmod(seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        uptime = f"{days}d {hours}h {remainder // 60}m"
    load = report["load_average"]
    print("=== SERVER HEALTH REPORT ===")
    print("    Hostname:", report["hostname"])
    print("    Uptime:", uptime)
    print("    Load:", " ".join(f"{n:.2f}" for n in load) if load else "N/A")
    for name in METRICS:
        field = report[name]
        label = name.upper() if name in ("cpu", "ram") else name.title()
        print(f"    {label + ':':8}{format_metric(field['usage_percent'], field['status'])}")
    if report["services"]:
        print("=== SERVICES ===")
        for unit, status in report["services"].items():
            print(f"    {unit}: {status}")
    if report["http"]:
        print("=== HTTP ===")
        for name, result in report["http"].items():
            print(f"    {name} {result['code'] or 'N/A'} [{result['status']}]")
    print("=== OVERALL ===")
    print("    Status:", report["overall"])


def main(
    warning=80, critical=90, *, output_format="text", state_file=None,
    thresholds=None, disk_path="/", ssh_unit="ssh", services=None, http_checks=None,
):
    if services is None:
        services = [ssh_unit]
    if http_checks is None:
        http_checks = {"urls": {}, "timeout": 3}
    report = {
        "hostname": socket.gethostname(),
        "uptime_seconds": get_uptime(),
        "load_average": get_load_average(),
    }
    usages = {
        "cpu": get_cpu_usage(),
        "ram": get_memory_usage(),
        "disk": get_disk_usage(disk_path),
        "swap": get_swap_usage(),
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
    with ThreadPoolExecutor(max_workers=8) as pool:
        units = {unit: pool.submit(check_service, unit) for unit in services}
        endpoints = {
            name: pool.submit(check_http, url, http_checks["timeout"])
            for name, url in http_checks["urls"].items()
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
        for name, task in endpoints.items():
            code = task.result()
            up = code is not None and 200 <= code < 400
            status = "UP" if up else "DOWN"
            report["http"][name] = {"status": status, "code": code}
            statuses[f"http:{name}"] = status
            codes.append(0 if up else 2)

    overall_code = max(codes)
    report["overall"] = next(name for name, code in METRIC_EXIT_CODES.items() if code == overall_code)
    if output_format == "json":
        print(json.dumps(report, ensure_ascii=False))
    else:
        print_text_report(report)

    if state_file is not None:
        try:
            write_status_changes(state_file, statuses)
        except (OSError, ValueError) as exc:
            print(f"Could not update state {state_file}: {exc}", file=sys.stderr)
            sys.exit(4)
    sys.exit(overall_code)


if __name__ == '__main__':
    args = parse_args()
    main(
        output_format=args.format,
        state_file=args.state_file,
        thresholds=args.thresholds,
        disk_path=args.disk_path,
        services=args.services,
        http_checks=args.http,
    )
