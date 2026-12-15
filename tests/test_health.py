import json
import subprocess
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import mock_open, patch

import pytest

from linux_health_checker.checks.services import check_service
from linux_health_checker.cli import (
    METRICS,
    get_exit_code,
    get_status,
    main,
    parse_args,
)
from linux_health_checker.metrics import (
    get_cpu_usage,
    get_disk_usage,
    get_memory_usage,
    read_cpu_stats,
)


@pytest.mark.parametrize("usage, expected", [
    (None, "UNKNOWN"),
    (0, "OK"),
    (50, "OK"),
    (79.99, "OK"),
    (80, "WARNING"),
    (89.9, "WARNING"),
    (90, "CRITICAL"),
    (100, "CRITICAL")
])
def test_get_status(usage, expected):
    assert get_status(usage) == expected

@pytest.mark.parametrize("status, expected", [
    ("OK", 0),
    ("WARNING", 1),
    ("CRITICAL", 2),
    ("UNKNOWN", 3)
])
def test_get_exit_code(status, expected):
    assert get_exit_code(status) == expected

@pytest.mark.parametrize("returncode, output, expected", [
    (0, "active\n", True),
    (3, "inactive\n", False),
    (3, "failed\n", False),
    (3, "activating\n", None),
    (4, "inactive\n", None),
    (1, "", None),
])
def test_check_service(returncode, output, expected):
    result = subprocess.CompletedProcess([], returncode, stdout=output)
    with patch("linux_health_checker.checks.services.subprocess.run", return_value=result) as mock_run:
        assert check_service("ssh") is expected

    mock_run.assert_called_once_with(
        ["systemctl", "is-active", "ssh"],
        capture_output=True, text=True, check=False, timeout=5
    )


@pytest.mark.parametrize("error", [OSError(), subprocess.TimeoutExpired("systemctl", 5)])
def test_check_service_error(error):
    with patch("linux_health_checker.checks.services.subprocess.run", side_effect=error):
        assert check_service("ssh") is None


@pytest.mark.parametrize("return_disk, expected", [
    (SimpleNamespace(f_blocks=1000, f_bfree=600, f_bavail=600, f_frsize=4096), 40.0),
    (SimpleNamespace(f_blocks=100, f_bfree=13, f_bavail=8, f_frsize=4096), 91.58),
    (SimpleNamespace(f_blocks=100, f_bfree=5, f_bavail=0, f_frsize=4096), 100.0),
    (SimpleNamespace(f_blocks=0, f_bfree=0, f_bavail=0, f_frsize=4096), None),
])
def test_get_disk_usage(return_disk, expected):
    with patch("linux_health_checker.metrics.os.statvfs", return_value=return_disk):
        result = get_disk_usage()

    assert result == expected

@pytest.mark.parametrize("first, second, expected", [
    (
        [100, 0, 0, 700, 0, 0, 0, 0],
        [150, 0, 0, 750, 0, 0, 0, 0],
        50.0
    ),
    (
        [100, 0, 0, 700, 0, 0, 0, 0],
        [100, 0, 0, 700, 0, 0, 0, 0],
        None
    )
])
def test_get_cpu_usage(first, second, expected):
    with (
        patch("linux_health_checker.metrics.read_cpu_stats", side_effect=[first, second]) as mock_stats,
        patch("linux_health_checker.metrics.time.sleep"),
        ):
        result = get_cpu_usage()

    assert mock_stats.call_count == 2
    assert result == expected

@pytest.mark.parametrize("fake_ram, expected", [
(
    (
        "MemTotal: 10000 kB\n"
        "MemFree: 1000 kB\n"
        "MemAvailable: 4000 kB\n"
    ),
    60,
),
(
    (
        "MemTotal: 10000 kB\n"
        "MemFree: 1000 kB\n"
    ),
    None,
),
])
def test_get_memory_usage(fake_ram, expected):
    with patch("builtins.open", mock_open(read_data=fake_ram)) as mocked_open:
        result = get_memory_usage()

    mocked_open.assert_called_once_with(Path("/proc/meminfo"), "r")
    assert result == expected

@pytest.mark.parametrize("fake_cpu, expected", [
    ("cpu  100 20 30 500 10 0 5 0 0 0\n", [100, 20, 30, 500, 10, 0, 5, 0, 0, 0]),
    ("cpu  0 0 0 0 0 0 0 0 0 0\n", [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
    ("cpu  999999 0 123456 500000 200 0 50 0 0 0\n", [999999, 0, 123456, 500000, 200, 0, 50, 0, 0, 0]),
    ("cpu  10 20 30 40\n", [10, 20, 30, 40]),
    ("cpu     100     200     300     400\n", [100, 200, 300, 400])
])
def test_read_cpu_stats(fake_cpu, expected):
    with patch("builtins.open", mock_open(read_data=fake_cpu)) as mocked_open:
        result = read_cpu_stats()

    mocked_open.assert_called_once_with("/proc/stat", "r")
    assert result == expected

@pytest.fixture(autouse=True)
def stable_resources(monkeypatch):
    monkeypatch.setattr("linux_health_checker.cli.get_swap_usage", lambda _proc: 10)
    monkeypatch.setattr("linux_health_checker.cli.get_inode_usage", lambda _: 5)


@pytest.mark.parametrize("output_format", ["text", "json"])
@pytest.mark.parametrize("cpu, ram, disk, ssh, expected", [
    (10, 20, 30, True, 0),
    (85, 20, 30, True, 1),
    (10, 20, 95, True, 2),
    (10, 20, 30, False, 2),
    (None, 20, 30, True, 3),
    (0, None, 30, True, 3),
    (10, 20, None, True, 3),
    (10, 20, 30, None, 3),
    (10, 95, 30, True, 2),
    (98, None, 30, True, 2),
    (98, 20, 30, None, 2),
    (85, None, 30, True, 3),
])
def test_main(cpu, ram, disk, ssh, expected, output_format, capsys):
    with (
        patch("linux_health_checker.cli.get_cpu_usage", return_value=cpu),
        patch("linux_health_checker.cli.get_memory_usage", return_value=ram),
        patch("linux_health_checker.cli.get_disk_usage", return_value=disk),
        patch("linux_health_checker.cli.check_service", return_value=ssh),
        pytest.raises(SystemExit) as exc,
    ):
        if output_format == "text":
            main()
        else:
            main(output_format=output_format)

    assert exc.value.code == expected

    captured = capsys.readouterr()
    assert captured.err == ""
    ssh_status = {True: "ACTIVE", False: "INACTIVE", None: "ERROR"}[ssh]
    incomplete = [name for name, usage in (("cpu", cpu), ("ram", ram), ("disk", disk)) if usage is None]
    if ssh is None:
        incomplete.append("ssh")
    if output_format == "json":
        report = json.loads(captured.out)
        assert report["services"] == {"ssh": ssh_status}
        assert report["ssh"] == {"status": ssh_status}
        assert report["overall"] == ("OK", "WARNING", "CRITICAL", "UNKNOWN")[expected]
        assert report["incomplete_checks"] == incomplete
        for name, usage in zip(METRICS, (cpu, ram, disk, 10, 5), strict=True):
            assert report[name] == {"usage_percent": usage, "status": get_status(usage)}
    else:
        lines = ["=== SERVER HEALTH REPORT ==="]
        for field, usage in [("CPU", cpu), ("RAM", ram), ("Disk", disk)]:
            value = "N/A" if usage is None else f"{usage}%"
            lines.append(f"    {field + ':':8}{value} [{get_status(usage)}]")
        lines.extend(["    Swap:   10% [OK]", "    Inodes: 5% [OK]",
                      "=== SERVICES ===", f"    ssh: {ssh_status}", "=== OVERALL ==="])
        assert all(line in captured.out.splitlines() for line in lines)
        if incomplete:
            assert f"    Incomplete checks: {', '.join(incomplete)}" in captured.out.splitlines()


@pytest.mark.parametrize(
    "usage, warning, critical, expected",
    [
        (65, 70, 85, "OK"),
        (75, 70, 85, "WARNING"),
        (90, 70, 85, "CRITICAL"),
        (85, 80, 90, "WARNING")
    ],
)
def test_custom_thresholds(usage, warning, critical, expected):
    assert get_status(usage, warning, critical) == expected

@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    # CLI defaults should be independent of the operator's edited config.toml.
    monkeypatch.setattr("linux_health_checker.cli.__file__", str(tmp_path / "health.py"))
    (tmp_path / "config.toml").write_text("")


def test_parse_args_defaults():
    with patch("sys.argv", ["health.py"]):
        args = parse_args()

    assert args.thresholds == dict.fromkeys(METRICS, (80, 90))
    assert args.format == "text"


def test_version_without_config(tmp_path, capsys):
    argv = ["health.py", "--config", str(tmp_path / "missing.toml"), "--version"]
    with patch("sys.argv", argv), pytest.raises(SystemExit) as exc:
        parse_args()

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    expected = tomllib.loads(pyproject.read_text())["project"]["version"]
    assert exc.value.code == 0
    captured = capsys.readouterr()
    assert captured.out == f"Linux Health Checker {expected}\n"
    assert captured.err == ""


def test_parse_args_custom():
    with patch("sys.argv", ["health.py", "--warning", "60", "--critical", "80", "--format", "json"]):
        args = parse_args()

    assert args.thresholds == dict.fromkeys(METRICS, (60, 80))
    assert args.format == "json"


def test_parse_args_invalid_format(capsys):
    with (
        patch("sys.argv", ["health.py", "--format", "yaml"]),
        pytest.raises(SystemExit) as exc,
    ):
        parse_args()

    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


@pytest.mark.parametrize("cli_args, expected", [
    ([], "timer.json"),
    (["--track-status"], "timer.json"),
    (["--state-file", "manual.json"], "manual.json"),
])
def test_state_file_from_env_or_cli(cli_args, expected, monkeypatch):
    monkeypatch.setenv("LINUX_HEALTH_CHECKER_STATE_FILE", "timer.json")
    monkeypatch.setattr("sys.argv", ["health.py", *cli_args])
    assert parse_args().state_file == Path(expected)


def test_track_status_uses_default_path(tmp_path, monkeypatch):
    monkeypatch.delenv("LINUX_HEALTH_CHECKER_STATE_FILE", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    monkeypatch.setattr("sys.argv", ["health.py"])
    assert parse_args().state_file is None

    monkeypatch.setattr("sys.argv", ["health.py", "--track-status"])
    assert parse_args().state_file == tmp_path / ".local/state/linux-health-checker/status.json"

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert parse_args().state_file == tmp_path / "xdg/linux-health-checker/status.json"


def test_state_changes(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state" / "status.json"
    monkeypatch.setattr("linux_health_checker.cli.get_cpu_usage", lambda _proc: 5)
    monkeypatch.setattr("linux_health_checker.cli.get_memory_usage", lambda _proc: 10)
    monkeypatch.setattr("linux_health_checker.cli.check_service", lambda _: True)

    for disk, exit_code, previous in [
        (20, 0, None),
        (95, 2, "OK"),
        (99, 2, None),
        (20, 0, "CRITICAL"),
    ]:
        monkeypatch.setattr("linux_health_checker.cli.get_disk_usage", lambda _, usage=disk: usage)
        with pytest.raises(SystemExit) as exc:
            main(output_format="json", state_file=state)

        assert exc.value.code == exit_code
        captured = capsys.readouterr()
        report = json.loads(captured.out)
        expected_statuses = {name: report[name]["status"] for name in (*METRICS, "ssh")}
        assert json.loads(state.read_text()) == expected_statuses
        if previous is None:
            assert captured.err == ""
        else:
            assert json.loads(captured.err) == {
                "event": "status_change",
                "check": "disk",
                "previous": previous,
                "current": expected_statuses["disk"],
            }


@pytest.mark.parametrize("failure", ["invalid_json", "missing_fields", "invalid_status", "replace"])
def test_state_failure_preserves_file(failure, tmp_path, monkeypatch, capsys):
    state = tmp_path / "status.json"
    contents = {
        "invalid_json": "{",
        "missing_fields": "{}",
        "invalid_status": '{"cpu": "BAD", "ram": "OK", "disk": "OK", "ssh": "ACTIVE"}',
        "replace": '{"cpu": "OK", "ram": "OK", "disk": "OK", "ssh": "ACTIVE"}',
    }[failure]
    state.write_text(contents)
    monkeypatch.setattr("linux_health_checker.cli.get_cpu_usage", lambda _proc: 5)
    monkeypatch.setattr("linux_health_checker.cli.get_memory_usage", lambda _proc: 10)
    monkeypatch.setattr("linux_health_checker.cli.get_disk_usage", lambda _: 95)
    monkeypatch.setattr("linux_health_checker.cli.check_service", lambda _: True)

    if failure == "replace":
        def fail_replace(self, target):
            raise OSError("replacement failed")

        monkeypatch.setattr(Path, "replace", fail_replace)

    with pytest.raises(SystemExit) as exc:
        main(output_format="json", state_file=state)

    assert exc.value.code == 4
    captured = capsys.readouterr()
    assert json.loads(captured.out)["disk"]["status"] == "CRITICAL"
    assert "Could not update state" in captured.err
    assert state.read_text() == contents
    assert not list(tmp_path.glob(".status.json.*"))

def test_parse_args_invalid():
    with patch("sys.argv", [
        "health.py",
        "--warning", "95",
        "--critical", "30"
    ]), pytest.raises(SystemExit) as exc:
        parse_args()

    assert exc.value.code == 2


def test_config_applies_independent_thresholds(tmp_path, monkeypatch, capsys):
    config = tmp_path / "custom.toml"
    config.write_text(
        '[cpu]\nwarning = 40\ncritical = 60\n'
        '[disk]\npath = "/var"\nwarning = 55\n'
        '[ssh]\nunit = "sshd.service"\n'
        '[report]\nformat = "json"\n'
        '[state]\ntrack_status = true\n'
    )
    monkeypatch.delenv("LINUX_HEALTH_CHECKER_STATE_FILE", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr("sys.argv", ["health.py", "--config", str(config)])
    monkeypatch.setattr("linux_health_checker.cli.get_cpu_usage", lambda _proc: 50)
    monkeypatch.setattr("linux_health_checker.cli.get_memory_usage", lambda _proc: 50)
    args = parse_args()
    with (
        patch("linux_health_checker.cli.get_disk_usage", return_value=60) as disk_usage,
        patch("linux_health_checker.cli.check_service", return_value=True) as check_ssh,
        pytest.raises(SystemExit) as exc,
    ):
        main(
            output_format=args.format, state_file=args.state_file,
            thresholds=args.thresholds, disk_path=args.disk_path, services=args.services,
        )
    assert exc.value.code == 1
    disk_usage.assert_called_once_with("/var")
    check_ssh.assert_called_once_with("sshd.service")
    assert args.state_file.is_file()
    report = json.loads(capsys.readouterr().out)
    assert [report[name]["status"] for name in ("cpu", "ram", "disk")] == [
        "WARNING", "OK", "WARNING",
    ]


@pytest.mark.parametrize("contents", [
    None, "[", "cpu = 5", "[cpu]\nwarning = true", "[cpu]\nwarn = 50",
    "[cpu]\nwarning = 95", '[disk]\npath = "var"', '[ssh]\nunit = ""',
    '[report]\nformat = "yaml"',
])
def test_invalid_config(contents, tmp_path, monkeypatch, capsys):
    config = tmp_path / "invalid.toml"
    if contents is not None:
        config.write_text(contents)
    monkeypatch.setattr("sys.argv", ["health.py", "--config", str(config)])
    with pytest.raises(SystemExit) as exc:
        parse_args()
    assert exc.value.code == 4
    assert "could not load config" in capsys.readouterr().err

@pytest.mark.parametrize("error", [
    OSError,
    ValueError
])
def test_read_cpu_stats_errors(error):
    with patch("builtins.open", side_effect=error):
        result = read_cpu_stats()

    assert result is None

@pytest.mark.parametrize("first, second", [
    (None, None),
    ([100, 0, 0, 900, 0, 0, 0, 0], None)
])
def test_get_cpu_usage_errors(first, second):
    with (
        patch("linux_health_checker.metrics.read_cpu_stats", side_effect=[first, second]) as mock_read,
        patch("linux_health_checker.metrics.time.sleep") as mock_sleep,
        ):
        result = get_cpu_usage()

    assert result is None

    if first is None:
        mock_sleep.assert_not_called()
        mock_read.assert_called_once()
    else:
        mock_sleep.assert_called_once()
        assert mock_read.call_count == 2

@pytest.mark.parametrize("error", [
    OSError,
    ValueError,
    IndexError
])
def test_get_memory_usage_errors(error):
    with patch("builtins.open", side_effect=error):
        result = get_memory_usage()

    assert result is None

@pytest.mark.parametrize("content", [
    "MemTotal: abc kB\nMemAvailable: 4000 kB\n",
    "MemTotal:\nMemAvailable: 4000 kB\n"
])
def test_get_memory_usage_invalid_data(content):
    with patch("builtins.open", mock_open(read_data=content)):
        result = get_memory_usage()

    assert result is None

def test_get_disk_usage_oserror():
    with patch("linux_health_checker.metrics.os.statvfs", side_effect=OSError):
        result = get_disk_usage()

    assert result is None
