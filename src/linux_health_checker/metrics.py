import os
import shutil
import time
from pathlib import Path


def read_cpu_stats(path="/proc/stat"):
    try:
        with open(path, "r") as file:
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

    return calculate_cpu_usage(first, second)


def calculate_cpu_usage(first, second):
    if first is None or second is None or min(len(first), len(second)) < 4:
        return None
    total_delta = sum(second[:8]) - sum(first[:8])
    idle_delta = sum(second[3:5]) - sum(first[3:5])
    if total_delta <= 0 or not 0 <= idle_delta <= total_delta:
        return None
    return round(100 * (1 - idle_delta / total_delta), 2)


def get_memory_usage():
    memtotal = None
    memav = None
    try:
        with open("/proc/meminfo", "r") as file:
            for line in file:
                if line.startswith("MemTotal"):
                    memtotal = int(line.split()[1])

                if line.startswith("MemAvailable"):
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
