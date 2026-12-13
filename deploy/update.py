import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def replace_file(source_file, target_file, *, only_if_missing=False):
    target_dir = target_file.parent

    fd, temp_path = tempfile.mkstemp(dir=target_dir, prefix=f".{target_file.name}.")
    os.close(fd)

    try:
        shutil.copyfile(source_file, temp_path)
        Path(temp_path).chmod(0o644)
        if only_if_missing:
            try:
                os.link(temp_path, target_file)
            except FileExistsError:
                pass
        else:
            Path(temp_path).replace(target_file)
    finally:
        Path(temp_path).unlink(missing_ok=True)


def cleanup_backup(backup_dir):
    try:
        shutil.rmtree(backup_dir)
    except OSError as exc:
        print(f"Could not remove backup at {backup_dir}: {exc}", file=sys.stderr)


def run_smoke_check(release_dir):
    try:
        result = subprocess.run(
            ["bash", "deploy/smoke_check.sh"],
            cwd=release_dir,
            timeout=45,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Smoke check failed: {exc}", file=sys.stderr)
        return False
    return result.returncode == 0


def update(release_dir, target_file):
    source_file = release_dir / "health.py"

    if not source_file.is_file():
        sys.exit(f"File not found: {source_file}")

    config_file = target_file.with_name("config.toml")
    if not config_file.exists() and not config_file.is_symlink():
        replace_file(release_dir / config_file.name, config_file, only_if_missing=True)

    backup_dir = Path(tempfile.mkdtemp(prefix="health-checker-backup-"))
    backup_file = backup_dir / "health.py"
    try:
        shutil.copy2(target_file, backup_file)
        replace_file(source_file, target_file)
    except OSError:
        cleanup_backup(backup_dir)
        raise

    if run_smoke_check(release_dir):
        cleanup_backup(backup_dir)
        return

    print("Smoke check failed. Restoring previous version.", file=sys.stderr)
    try:
        replace_file(backup_file, target_file)
    except OSError as exc:
        sys.exit(f"Rollback failed: {exc}. Backup kept at {backup_file}")

    if not run_smoke_check(release_dir):
        sys.exit(
            "Deployment failed. Previous version restored, but its smoke check failed. "
            f"Backup: {backup_file}"
        )

    cleanup_backup(backup_dir)
    sys.exit("Deployment failed. Previous version restored and verified.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: update.py <release_dir>")
    update(Path(sys.argv[1]), Path("/opt/linux-health-checker/health.py"))
