"""Start the active release or the candidate selected for a smoke check."""

import fcntl
import os
import sys
from pathlib import Path


def is_smoke_service():
    try:
        groups = Path("/proc/self/cgroup").read_text().splitlines()
    except OSError:
        return False
    return any(group.endswith("/linux-health-checker-smoke.service") for group in groups)


def smoke_release(root):
    candidate = root / "smoke-candidate"
    if candidate.is_symlink():
        try:
            with (root / ".deploy.lock").open("rb") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    return candidate.resolve(strict=True)
        except FileNotFoundError:
            pass
    # An interrupted updater can leave a candidate link with no lock holder.
    return (root / "current").resolve(strict=True)


def main():
    root = Path(__file__).resolve().parent
    if is_smoke_service():
        release = smoke_release(root)
        print(f"Linux Health Checker smoke release: {release.name}", flush=True)
    else:
        release = (root / "current").resolve(strict=True)
    entry = release / "health.py"
    os.execv(sys.executable, [sys.executable, "-B", str(entry), *sys.argv[1:]])


if __name__ == "__main__":
    main()
