"""Stable systemd entry point installed outside the release directories."""

import os
import sys
from pathlib import Path

if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    # Resolve once so the running process imports from the same directory it started in.
    entry = (root / "current" / "health.py").resolve(strict=True)
    os.execv(sys.executable, [sys.executable, "-B", str(entry), *sys.argv[1:]])
