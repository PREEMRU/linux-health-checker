import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPOSITORY = "PREEMRU/linux-health-checker"
APP_DIR = Path("/opt/linux-health-checker")
STATE_DIR = Path("/var/lib/linux-health-checker-updates")
REVISION_PATTERN = r"[0-9a-f]{40}"


def parse_revision(value):
    if not isinstance(value, str) or not re.fullmatch(REVISION_PATTERN, value):
        raise ValueError("Invalid Git revision")
    return value


def archive_revision(archive):
    with tarfile.open(archive, "r:gz") as source:
        return parse_revision(source.pax_headers.get("comment"))


def github_request(url, *, timeout=10, output=None):
    command = [
        "/usr/bin/curl", "-q", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
        "--max-time", str(timeout),
    ]
    if output is not None:
        command.extend(["-o", str(output)])
    return subprocess.check_output([*command, url])


def latest_revision():
    url = f"https://api.github.com/repos/{REPOSITORY}/git/ref/heads/main"
    response = json.loads(github_request(url))
    return parse_revision(response["object"]["sha"])


def installed_revision(release):
    try:
        value = (release / "REVISION").read_text().strip()
    except FileNotFoundError:
        return None
    return parse_revision(value)


def notify_update(root, state_dir):
    installed = installed_revision((root / "current").resolve(strict=True))
    if installed is None:
        print("Installed revision is unknown. Run lhc update to enable update notices.")
        return
    latest = latest_revision()
    if latest == installed:
        return

    marker = state_dir / "last-notified"
    try:
        if marker.read_text().strip() == latest:
            return
    except FileNotFoundError:
        pass

    print(f"Linux Health Checker update available ({installed[:7]} -> {latest[:7]}). Run lhc update.", flush=True)
    with tempfile.TemporaryDirectory(dir=state_dir) as directory:
        staged = Path(directory) / marker.name
        staged.write_text(latest + "\n")
        staged.replace(marker)


def apply_update(root):
    current = (root / "current").resolve(strict=True)
    latest = latest_revision()
    if installed_revision(current) == latest:
        print(f"Linux Health Checker is up to date ({latest[:7]}).")
        return

    with tempfile.TemporaryDirectory(prefix="lhc-update-") as directory:
        archive = Path(directory) / "release.tar.gz"
        github_request(f"https://github.com/{REPOSITORY}/archive/{latest}.tar.gz", timeout=60, output=archive)
        if archive_revision(archive) != latest:
            raise ValueError("GitHub archive does not match the requested revision")

        prefix = f"linux-health-checker-{latest}"
        subprocess.run(
            [
                "/usr/bin/tar", "-xzf", str(archive), "-C", directory,
                "--no-same-owner", "--no-same-permissions", f"{prefix}/src", f"{prefix}/deploy",
            ],
            check=True,
        )
        source = Path(directory) / prefix
        if not (source / "deploy/manage_update.py").is_file():
            raise ValueError("The downloaded revision does not support lhc update")
        (source / "REVISION").write_text(latest + "\n")
        subprocess.run(
            ["/usr/bin/bash", str(source / "deploy/install.sh"), "--expected-current", str(current)],
            check=True,
        )
    if installed_revision((root / "current").resolve(strict=True)) != latest:
        raise ValueError("Installer did not activate the downloaded revision")
    print(f"Linux Health Checker updated to {latest[:7]}.")


def main():
    parser = argparse.ArgumentParser(description="Check or apply Linux Health Checker updates")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    commands.add_parser("update")
    archive = commands.add_parser("archive-revision")
    archive.add_argument("archive", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "archive-revision":
            print(archive_revision(args.archive))
        elif args.command == "check":
            notify_update(APP_DIR, STATE_DIR)
        elif os.geteuid() == 0:
            apply_update(APP_DIR)
        else:
            sys.exit("Run lhc update with an account that can use sudo.")
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Linux Health Checker {args.command} failed: {exc}")


if __name__ == "__main__":
    main()
