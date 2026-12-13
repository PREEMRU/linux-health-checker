import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

METRIC_EXIT_CODES = {"OK": 0, "WARNING": 1, "CRITICAL": 2, "UNKNOWN": 3}
SSH_STATUS_BY_CODE = {0: "ACTIVE", 3: "ERROR", 2: "INACTIVE"}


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

def get_disk_usage():
    try:
        disk = shutil.disk_usage('/')

        if disk.total == 0:
            return None
        
        return round(100 * disk.used / disk.total, 2)
    except OSError:
        return None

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

def parse_args():
    parser = argparse.ArgumentParser(
        description="Linux Server Health Checker"
    )

    parser.add_argument(
        "--warning",
        type=float,
        default=80,
        help="Warning threshold (default: 80)"
    )

    parser.add_argument(
        "--critical",
        type=float,
        default=90,
        help="Critical threshold (default: 90)"
    )

    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Report format (default: text)",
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

    if not (0 <= args.warning < args.critical <= 100):
        parser.error(
            "Thresholds must satisfy: 0 <= warning < critical <= 100"
        )

    if args.track_status and args.state_file is None:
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
            if not isinstance(previous, dict) or previous.keys() != statuses.keys():
                raise ValueError("invalid state fields")
            for name, status in previous.items():
                allowed = SSH_STATUS_BY_CODE.values() if name == "ssh" else METRIC_EXIT_CODES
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
            if previous[name] != current:
                print(json.dumps({
                    "event": "status_change",
                    "check": name,
                    "previous": previous[name],
                    "current": current,
                }), file=sys.stderr)


def main(warning=80, critical=90, *, output_format="text", state_file=None):
    cpu = get_cpu_usage()
    ram = get_memory_usage()
    disk = get_disk_usage()
    ssh = check_service('ssh')

    cpu_status = get_status(cpu, warning, critical)
    ram_status = get_status(ram, warning, critical)
    disk_status = get_status(disk, warning, critical)

    cpu_code = get_exit_code(cpu_status)
    ram_code = get_exit_code(ram_status)
    disk_code = get_exit_code(disk_status)

    if ssh is True:
        ssh_code = 0
    elif ssh is None:
        ssh_code = 3
    else:
        ssh_code = 2

    ssh_status = SSH_STATUS_BY_CODE[ssh_code]

    overall_code = max(cpu_code, ram_code, disk_code, ssh_code)

    if output_format == "json":
        print(json.dumps({
            "cpu": {"usage_percent": cpu, "status": cpu_status},
            "ram": {"usage_percent": ram, "status": ram_status},
            "disk": {"usage_percent": disk, "status": disk_status},
            "ssh": {"status": ssh_status},
        }))
    else:
        print(f'''=== SERVER HEALTH REPORT ===
    CPU:    {format_metric(cpu, cpu_status)}
    RAM:    {format_metric(ram, ram_status)}
    Disk:   {format_metric(disk, disk_status)}
    SSH:    {ssh_status}''')

    if state_file is not None:
        try:
            write_status_changes(state_file, {
                "cpu": cpu_status,
                "ram": ram_status,
                "disk": disk_status,
                "ssh": ssh_status,
            })
        except (OSError, ValueError) as exc:
            print(f"Could not update state {state_file}: {exc}", file=sys.stderr)
            sys.exit(4)

    sys.exit(overall_code)


if __name__ == '__main__':
    args = parse_args()
    main(args.warning, args.critical, output_format=args.format, state_file=args.state_file)
