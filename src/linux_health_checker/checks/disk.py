import heapq
import os
import stat
import time
from collections import deque
from pathlib import Path


def scan_disk(path, device, inode, *, timeout=5, entry_limit=100_000, top=5):
    """Rank the allocated space found below path on the same filesystem."""
    deadline = time.monotonic() + timeout
    pending = deque([(path, None)])
    seen_dirs = {inode}
    seen_files = set()
    sizes = {}
    files = []
    errors = []
    error_count = entries = skipped_filesystems = 0
    limit_reached = None

    def record_error(error, location):
        nonlocal error_count
        error_count += 1
        if len(errors) < 5:
            errors.append({"path": location, "reason": error.strerror or str(error)})

    while pending and limit_reached is None:
        if time.monotonic() >= deadline:
            limit_reached = "time"
            break
        directory, group = pending.popleft()
        try:
            with os.scandir(directory) as children:
                for child in children:
                    if time.monotonic() >= deadline:
                        limit_reached = "time"
                        break
                    if entries >= entry_limit:
                        limit_reached = "entries"
                        break
                    entries += 1
                    try:
                        info = child.stat(follow_symlinks=False)
                    except OSError as exc:
                        record_error(exc, child.path)
                        continue
                    if stat.S_ISLNK(info.st_mode):
                        continue
                    if info.st_dev != device:
                        skipped_filesystems += 1
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if info.st_ino not in seen_dirs:
                            seen_dirs.add(info.st_ino)
                            pending.append((child.path, group or child.path))
                        continue
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    if info.st_nlink > 1:
                        if info.st_ino in seen_files:
                            continue
                        seen_files.add(info.st_ino)
                    allocated = info.st_blocks * 512
                    if group is not None:
                        sizes[group] = sizes.get(group, 0) + allocated
                    file = (allocated, child.path)
                    if len(files) < top:
                        heapq.heappush(files, file)
                    else:
                        heapq.heappushpop(files, file)
        except OSError as exc:
            record_error(exc, directory)

    largest_dirs = heapq.nlargest(top, ((size, name) for name, size in sizes.items()))
    return {
        "complete": not error_count and limit_reached is None,
        "entries": entries,
        "limit_reached": limit_reached,
        "error_count": error_count,
        "errors": errors,
        "skipped_filesystems": skipped_filesystems,
        "largest_directories": [{"path": name, "bytes": size} for size, name in largest_dirs],
        "largest_files": [{"path": name, "bytes": size} for size, name in sorted(files, reverse=True)],
    }


def diagnose_disk(path):
    path = Path(path).resolve()
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(f"Expected a directory: {path}")
    stats = os.statvfs(path)
    total = stats.f_blocks * stats.f_frsize
    used = (stats.f_blocks - stats.f_bfree) * stats.f_frsize
    return {
        "path": str(path),
        "space": {
            "used_bytes": used,
            "available_bytes": stats.f_bavail * stats.f_frsize,
            "total_bytes": total,
            "usage_percent": round(100 * used / total, 2) if total else None,
        },
        "inodes": {
            "used": stats.f_files - stats.f_ffree,
            "available": stats.f_favail,
            "total": stats.f_files,
            "usage_percent": round(100 * (stats.f_files - stats.f_ffree) / stats.f_files, 2)
            if stats.f_files else None,
        },
        "scan": scan_disk(str(path), info.st_dev, info.st_ino),
    }
