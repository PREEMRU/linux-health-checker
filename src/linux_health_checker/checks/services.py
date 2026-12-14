import subprocess


def check_service(service_name: str) -> bool | None:
    try:
        result = subprocess.run(
            ["systemctl", "is-active", service_name],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )

        if result.returncode == 0:
            return True
        if result.returncode == 3 and result.stdout.strip() in {"inactive", "failed"}:
            return False
        return None
    except (subprocess.TimeoutExpired, OSError):
        return None
