#!/usr/bin/env bash
set -euo pipefail

fail() {
    printf 'Error: %s\n' "$1" >&2
    exit 1
}

[[ $EUID -eq 0 ]] || fail "Run this script with sudo."

python=/usr/bin/python3
if [[ ! -x "$python" ]] || ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    fail "System Python 3.11 or newer is required at $python."
fi
if [[ ! -d /run/systemd/system ]] || ! systemctl show --property=Version --value >/dev/null; then
    fail "A running systemd system manager is required."
fi

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
project_dir="$(dirname "$script_dir")"
app_dir=/opt/linux-health-checker
entry="$app_dir/health.py"
cli_source="$script_dir/lhc"
tools_dir=/usr/local/lib/linux-health-checker
cli_entry="$tools_dir/lhc"
cli_link=/usr/local/bin/lhc
service=linux-health-checker.service
timer=linux-health-checker.timer
smoke_service=linux-health-checker-smoke.service
update_service=linux-health-checker-updates.service
update_timer=linux-health-checker-updates.timer
unit_dir=/etc/systemd/system

for file in "$script_dir/update.py" "$script_dir/launcher.py" "$cli_source" "$script_dir/manage_update.py" \
    "$script_dir/$service" "$script_dir/$timer" "$script_dir/$smoke_service" \
    "$script_dir/$update_service" "$script_dir/$update_timer"; do
    [[ -f "$file" ]] || fail "Missing $file. Extract the full project archive."
done

if [[ ! -f "$entry" && ( -e "$entry" || -L "$entry" ) ]]; then
    fail "Invalid installed entry point: $entry."
fi

linked_cli="$(readlink "$cli_link" || true)"
if [[ ( -e "$cli_link" || -L "$cli_link" ) && "$linked_cli" != "$cli_entry" && "$linked_cli" != "$app_dir/lhc" ]]; then
    fail "$cli_link already belongs to another installation."
fi

if ! id health-checker &>/dev/null; then
    useradd --system --no-create-home --shell /usr/sbin/nologin health-checker
fi

if [[ ! -e "$unit_dir/$smoke_service" && ! -L "$unit_dir/$smoke_service" ]]; then
    install -o root -g root -m 644 "$script_dir/$smoke_service" "$unit_dir/$smoke_service"
fi

if [[ ! -f "$entry" ]]; then
    mkdir -p "$app_dir"
    "$python" "$script_dir/update.py" --install "$project_dir" "$@"
elif [[ -f "$project_dir/REVISION" ]]; then
    systemctl daemon-reload
    "$python" "$script_dir/update.py" "$project_dir" "$@"
else
    echo "Using the installed release."
fi

install -o root -g root -m 644 -t "$unit_dir" \
    "$script_dir/$service" "$script_dir/$timer" "$script_dir/$update_service" "$script_dir/$update_timer"

systemctl daemon-reload
check_started="$(date '+%Y-%m-%d %H:%M:%S.%6N')"
journal_args=(-b -u "$service" --since "$check_started" -n 25 --no-pager -o cat)
echo "Running $service..."
if ! systemctl start "$service"; then
    journalctl "${journal_args[@]}" >&2 || true
    fail "The check could not run. Fix the issue shown above and rerun the installer."
fi

install -d -o root -g root -m 755 "$tools_dir"
install -o root -g root -m 755 "$cli_source" "$cli_entry"
install -o root -g root -m 644 "$script_dir/manage_update.py" "$tools_dir/manage_update.py"
mkdir -p /usr/local/bin
ln -sfnT "$cli_entry" "$cli_link"
systemctl enable --now "$timer" "$update_timer"
echo "Installation complete. Report:"
journalctl "${journal_args[@]}"
systemctl list-timers --all "$timer" --no-pager
