import heapq
import os
import time
from pathlib import Path


def memory_bytes(fields, key):
    value, unit = fields[key].split()
    size = int(value)
    if unit != "kB" or size < 0:
        raise ValueError(f"Invalid value for {key}")
    return size * 1024


def memory_usage(fields, total_key, available_key):
    total = memory_bytes(fields, total_key)
    available = memory_bytes(fields, available_key)
    if available > total:
        raise ValueError(f"{available_key} exceeds {total_key}")
    used = total - available
    return {
        "total_bytes": total,
        "used_bytes": used,
        "available_bytes": available,
        "usage_percent": round(100 * used / total, 2) if total else 0.0,
    }


def read_process_rss(path):
    fields = {}
    with path.open(encoding="utf-8", errors="replace") as status:
        for line in status:
            name, _, value = line.partition(":")
            if name in ("Name", "VmRSS"):
                fields[name] = value.strip()
            if len(fields) == 2:
                break
    if "VmRSS" not in fields:
        return None
    return fields.get("Name") or "?", memory_bytes(fields, "VmRSS")


def scan_processes(proc, *, timeout=5, top=10):
    deadline = time.monotonic() + timeout
    processes = []
    examined = unreadable = disappeared = missing_rss = 0
    timed_out = False

    with os.scandir(proc) as entries:
        for entry in entries:
            if time.monotonic() >= deadline:
                timed_out = True
                break
            if not entry.name.isascii() or not entry.name.isdecimal():
                continue
            examined += 1
            try:
                stats = read_process_rss(Path(entry.path) / "status")
            except FileNotFoundError:
                disappeared += 1
                continue
            except (OSError, ValueError):
                unreadable += 1
                continue
            if stats is None:
                missing_rss += 1
                continue
            name, rss = stats
            ranked = (rss, -int(entry.name), name)
            if len(processes) < top:
                heapq.heappush(processes, ranked)
            else:
                heapq.heappushpop(processes, ranked)

    return {
        "complete": not timed_out and unreadable == 0,
        "timed_out": timed_out,
        "examined": examined,
        "unreadable": unreadable,
        "disappeared": disappeared,
        "missing_rss": missing_rss,
        "top": [
            {"pid": -inverse_pid, "name": name, "rss_bytes": rss}
            for rss, inverse_pid, name in sorted(processes, reverse=True)
        ],
    }


def diagnose_ram(proc=Path("/proc")):
    fields = dict(
        line.split(":", 1)
        for line in (proc / "meminfo").read_text().splitlines()
        if ":" in line
    )
    try:
        ram = memory_usage(fields, "MemTotal", "MemAvailable")
        swap = memory_usage(fields, "SwapTotal", "SwapFree")
    except KeyError as exc:
        raise ValueError(f"Missing field in meminfo: {exc.args[0]}") from exc
    if not ram["total_bytes"]:
        raise ValueError("MemTotal must be greater than zero")
    return {"ram": ram, "swap": swap, "processes": scan_processes(proc)}
