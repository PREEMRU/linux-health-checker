"""Filesystem locations selected by the process running the checker."""

import os
from pathlib import Path


def directory_override(variable: str) -> Path | None:
    value = os.getenv(variable)
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"{variable} must be an absolute path")
    return path


def proc_directory() -> Path:
    return directory_override("LINUX_HEALTH_CHECKER_PROC_ROOT") or Path("/proc")


def state_directory() -> Path:
    override = directory_override("LINUX_HEALTH_CHECKER_STATE_DIR")
    if override is not None:
        return override
    base = Path(os.getenv("XDG_STATE_HOME") or "")
    if not base.is_absolute():
        base = Path.home() / ".local" / "state"
    return base / "linux-health-checker"
