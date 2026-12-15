import heapq
import os
import time
from dataclasses import dataclass
from pathlib import Path

from linux_health_checker.metrics import (
    calculate_cpu_usage,
    get_load_average,
    read_cpu_stats,
)


@dataclass(frozen=True)
class ProcessSample:
    name: str
    ticks: int
    start_ticks: int
    sampled_at: float


def read_process_cpu(path):
    record = path.read_text(encoding="utf-8", errors="replace")
    # The command is in parentheses and can contain spaces or closing parentheses.
    prefix, delimiter, tail = record.rpartition(")")
    _, opening, name = prefix.partition("(")
    if not delimiter or not opening:
        raise ValueError("Invalid process stat")
    fields = tail.split()
    if len(fields) < 20:
        raise ValueError("Incomplete process stat")
    user_ticks, system_ticks, start_ticks = (
        int(fields[11]), int(fields[12]), int(fields[19])
    )
    return ProcessSample(name, user_ticks + system_ticks, start_ticks, time.monotonic())


def scan_cpu_processes(proc, *, timeout=5):
    deadline = time.monotonic() + timeout
    samples = {}
    unreadable = 0
    timed_out = False
    with os.scandir(proc) as entries:
        for entry in entries:
            if time.monotonic() >= deadline:
                timed_out = True
                break
            if not entry.name.isascii() or not entry.name.isdecimal():
                continue
            try:
                samples[int(entry.name)] = read_process_cpu(Path(entry.path) / "stat")
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                unreadable += 1
    return samples, unreadable, timed_out


def rank_cpu_processes(first, second, *, ticks_per_second, top=10):
    compared = 0
    ranked = []
    for pid, sample in second.items():
        old = first.get(pid)
        if old is None or sample.start_ticks != old.start_ticks:
            continue
        elapsed = sample.sampled_at - old.sampled_at
        delta = sample.ticks - old.ticks
        if elapsed <= 0 or delta < 0:
            continue
        compared += 1
        if delta:
            usage = 100 * delta / (elapsed * ticks_per_second)
            ranked.append((usage, -pid, sample.name))
    return compared, [
        {"pid": -inverse_pid, "name": name, "cpu_percent": round(usage, 2)}
        for usage, inverse_pid, name in heapq.nlargest(top, ranked)
    ]


def diagnose_cpu(proc=Path("/proc"), *, interval=1):
    started = time.monotonic()
    first_system = read_cpu_stats(proc / "stat")
    first, first_errors, first_timed_out = scan_cpu_processes(proc)
    time.sleep(interval)
    elapsed = time.monotonic() - started
    second_system = read_cpu_stats(proc / "stat")
    second, second_errors, second_timed_out = scan_cpu_processes(proc)
    compared, busy = rank_cpu_processes(
        first, second, ticks_per_second=os.sysconf("SC_CLK_TCK"),
    )
    unreadable = first_errors + second_errors
    timed_out = first_timed_out or second_timed_out
    return {
        "cpu": {"usage_percent": calculate_cpu_usage(first_system, second_system)},
        "load_average": get_load_average(proc),
        "sample_seconds": round(elapsed, 2),
        "processes": {
            "complete": not timed_out and unreadable == 0,
            "unreadable": unreadable,
            "timed_out": timed_out,
            "compared": compared,
            "top": busy,
        },
    }
