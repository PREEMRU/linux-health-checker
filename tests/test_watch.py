import fcntl
import json
import os
import selectors
import signal
import subprocess
import sys
import time
from unittest.mock import Mock

import pytest

from linux_health_checker import cli
from linux_health_checker.watch import run_watch


@pytest.mark.parametrize(("argv", "expected"), [
    (["watch"], 300),
    (["watch", "--interval", "1"], 1),
    (["--format", "json", "watch", "--interval", "86400"], 86400),
])
def test_watch_interval(monkeypatch, argv, expected):
    monkeypatch.setattr(sys, "argv", ["lhc", *argv])
    assert cli.parse_args().interval == expected


@pytest.mark.parametrize("argv", [
    ["--interval", "1"], ["watch", "--interval", "0"], ["watch", "--interval", "86401"],
    ["watch", "--interval", "1.5"], ["watch", "--diagnose", "disk"],
    ["watch", "--diagnose-disk"], ["watch", "--diagnose-ram"], ["watch", "--diagnose-cpu"],
])
def test_watch_usage_errors_precede_loading_configuration(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["lhc", "--config", "/missing", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.parse_args()
    assert exc.value.code == 2


def test_watch_uses_same_options_as_one_shot(monkeypatch, tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[services]\nssh = false\n[http.urls]\nlocal = "http://localhost"\n')
    monkeypatch.setenv("LINUX_HEALTH_CHECKER_PROC_ROOT", str(tmp_path / "proc"))
    once = Mock(return_value=4)
    one_shot = Mock()
    monkeypatch.setattr(cli, "run_once", once)
    monkeypatch.setattr(cli, "main", one_shot)
    options = [
        "--config", str(config), "--state-file", str(tmp_path / "status.json"),
        "--format", "json", "--warning", "30",
    ]
    monkeypatch.setattr(sys, "argv", ["lhc", *options])
    cli.cli()
    monkeypatch.setattr(sys, "argv", ["lhc", "watch", *options])
    assert cli.cli() == 4
    assert once.call_args == one_shot.call_args
    assert once.call_args.kwargs["http_checks"]["urls"] == {"local": "http://localhost"}
    assert once.call_args.kwargs["proc"] == tmp_path / "proc"
    assert once.call_args.kwargs["state_file"] == tmp_path / "status.json"


def test_watch_runs_before_wait_and_continues_after_all_report_codes():
    codes = iter([0, 1, 2, 3, 0, 4])
    actions = []

    def run():
        code = next(codes)
        actions.append(("run", code))
        return code

    assert run_watch(run, 60, lambda: False, lambda seconds: actions.append(("wait", seconds))) == 4
    assert actions == [
        ("run", 0), ("wait", 60), ("run", 1), ("wait", 60), ("run", 2),
        ("wait", 60), ("run", 3), ("wait", 60), ("run", 0), ("wait", 60), ("run", 4),
    ]


@pytest.mark.parametrize(("code", "exit_code"), [(2, 0), (4, 4)])
def test_stop_during_check(code, exit_code):
    stopped = Mock(side_effect=[False, True, True])
    wait = Mock()
    assert run_watch(lambda: code, 60, stopped, wait) == exit_code
    wait.assert_not_called()


def test_already_stopped():
    run, wait = Mock(), Mock()
    assert run_watch(run, 60, lambda: True, wait) == 0
    run.assert_not_called()
    wait.assert_not_called()


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
@pytest.mark.parametrize("inside_run", [False, True])
def test_process_signals(signum, inside_run, tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("[services]\n")
    state = tmp_path / "status.json"
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    with state.with_suffix(".json.lock").open("ab") as lock:
        if inside_run:
            fcntl.flock(lock, fcntl.LOCK_EX)
        command = [
            sys.executable, "-m", "linux_health_checker", "watch", "--interval", "60",
            "--format", "json", "--config", str(config), "--state-file", str(state),
        ]
        with subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "LINUX_HEALTH_CHECKER_PROC_ROOT": str(proc_root)},
        ) as process:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    assert selector.select(5), "the first report was not flushed"
                assert json.loads(process.stdout.readline())["overall"] == "UNKNOWN"
                if inside_run:
                    assert not state.exists()
                else:
                    deadline = time.monotonic() + 5
                    while not state.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    assert state.exists()
                process.send_signal(signum)
                if inside_run:
                    with pytest.raises(subprocess.TimeoutExpired):
                        process.wait(timeout=0.1)
                    fcntl.flock(lock, fcntl.LOCK_UN)
                remaining, errors = process.communicate(timeout=5)
                assert (process.returncode, remaining, errors) == (0, "", "")
                assert json.loads(state.read_text())["cpu"] == "UNKNOWN"
            finally:
                if process.poll() is None:
                    process.kill()
