#!/usr/bin/env bash
set -euo pipefail

work_dir="$(mktemp -d)"
trap 'rm -rf -- "$work_dir"' EXIT

archive="$work_dir/linux-health-checker.tar.gz"
url=https://github.com/PREEMRU/linux-health-checker/archive/refs/heads/main.tar.gz
curl -fsSL --retry 2 -o "$archive" "$url"
tar -xzf "$archive" -C "$work_dir"

project="$work_dir/linux-health-checker-main"
/usr/bin/python3 -I "$project/deploy/manage_update.py" archive-revision "$archive" > "$project/REVISION"

installer="$project/deploy/install.sh"
if (( EUID == 0 )); then
    bash "$installer"
else
    sudo bash "$installer"
fi
