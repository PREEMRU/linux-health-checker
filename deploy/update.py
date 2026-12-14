import argparse
import fcntl
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PACKAGE_NAME = "linux_health_checker"


def read_revision(release):
    try:
        revision = (release / "REVISION").read_text().strip()
    except FileNotFoundError:
        return None
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        sys.exit(f"Invalid release revision in {release / 'REVISION'}")
    return revision


def run_smoke_check(release_dir, release):
    try:
        result = subprocess.run(
            ["bash", "deploy/smoke_check.sh", release.name],
            cwd=release_dir,
            timeout=45,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Smoke check failed: {exc}", file=sys.stderr)
        return False
    return result.returncode == 0


def publish_file(source, target, *, replace=False):
    if not replace and (target.exists() or target.is_symlink()):
        return
    with tempfile.TemporaryDirectory(dir=target.parent) as directory:
        staged = Path(directory) / target.name
        shutil.copyfile(source, staged)
        staged.chmod(0o644)
        if replace:
            staged.replace(target)
            return
        try:
            os.link(staged, target)
        except FileExistsError:
            pass


def stage_release(source, root, *, legacy=False, revision=None):
    releases = root / "releases"
    releases.mkdir(mode=0o755, exist_ok=True)
    release = Path(tempfile.mkdtemp(dir=releases, prefix="release-"))
    try:
        if legacy:
            shutil.copyfile(source / "health.py", release / "health.py")
            config_link = release / "config.toml"
        else:
            package = source / "src" / PACKAGE_NAME
            shutil.copyfile(package / "__main__.py", release / "health.py")
            shutil.copytree(
                package, release / PACKAGE_NAME,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            config_link = release / PACKAGE_NAME / "config.toml"
            config_link.unlink()
            if revision is not None:
                (release / "REVISION").write_text(revision + "\n")
        for path in release.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        config_link.symlink_to(os.path.relpath(root / "config.toml", config_link.parent))
        release.chmod(0o755)
    except OSError:
        shutil.rmtree(release)
        raise
    return release


def switch_link(link, target):
    # Rename within one filesystem replaces the old link in one operation.
    with tempfile.TemporaryDirectory(dir=link.parent) as directory:
        staged = Path(directory) / link.name
        staged.symlink_to(os.path.relpath(target, link.parent))
        staged.replace(link)


def activate_release(source, root, *, install=False):
    entry = root / "health.py"
    current = root / "current"
    launcher = root / "run-release.py"
    if install and (entry.exists() or entry.is_symlink()):
        sys.exit(f"Application already installed at {entry}")
    if not install and not entry.is_file():
        sys.exit(f"Installed entry point not found: {entry}")
    if entry.is_symlink() and os.readlink(entry) != launcher.name:
        sys.exit(f"Unexpected installed entry point: {entry}")

    revision = read_revision(source)
    if not install and revision is not None and revision == read_revision(current):
        print(f"Release {revision[:7]} is already active.")
        return

    package = source / "src" / PACKAGE_NAME
    required = ("__init__.py", "__main__.py", "cli.py", "config.toml")
    if not all((package / name).is_file() for name in required):
        sys.exit(f"Incomplete release at {source}: missing files in {package}")

    candidate = stage_release(source, root, revision=revision)
    publish_file(package / "config.toml", root / "config.toml")
    publish_file(Path(__file__).with_name("launcher.py"), launcher, replace=True)
    if install:
        switch_link(current, candidate)
        switch_link(entry, launcher)
        return

    if entry.is_symlink():
        previous = current.resolve(strict=True)
    else:
        # Keep the installed script runnable while introducing the stable symlink.
        previous = stage_release(root, root, legacy=True)
        switch_link(current, previous)
        switch_link(entry, launcher)

    smoke_candidate = root / "smoke-candidate"
    switch_link(smoke_candidate, candidate)
    try:
        passed = run_smoke_check(source, candidate)
    finally:
        smoke_candidate.unlink(missing_ok=True)

    if passed:
        switch_link(current, candidate)
        return

    print("Candidate smoke check failed. Checking the active release.", file=sys.stderr)
    if not run_smoke_check(source, previous):
        sys.exit(f"Previous release remains active at {previous}, but its smoke check failed.")
    sys.exit("Deployment failed. Previous release remains active and verified.")


def update(source, root, *, install=False, expected_current=None):
    # A read-only descriptor also works for a lock created by the root installer.
    lock_path = root / ".deploy.lock"
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDONLY, 0o644), "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        (root / "smoke-candidate").unlink(missing_ok=True)
        if expected_current is not None and (root / "current").resolve(strict=True) != expected_current:
            sys.exit("The active release changed while downloading. Run lhc update again.")
        activate_release(source, root, install=install)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Install or activate a Linux Health Checker release")
    parser.add_argument("release_dir", type=Path)
    parser.add_argument("--install", action="store_true", help="initialize a new installation")
    parser.add_argument("--expected-current", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        update(
            args.release_dir, Path("/opt/linux-health-checker"),
            install=args.install, expected_current=args.expected_current,
        )
    except OSError as exc:
        sys.exit(f"Could not deploy release: {exc}")
