import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import ANY, patch

import pytest

import linux_health_checker.cli as health
from deploy.check_smoke_report import check_report
from linux_health_checker import metrics
from linux_health_checker.checks.http import diagnose_http


@pytest.mark.parametrize("data, expected", [
    ("SwapTotal: 100 kB\nSwapFree: 30 kB", 70),
    ("SwapTotal: 0 kB\nSwapFree: 0 kB", 0),
    ("SwapTotal: bad", None),
    ("SwapTotal: 10\nSwapFree: 11", None),
])
def test_swap(data, expected):
    with patch.object(Path, "read_text", return_value=data):
        assert metrics.get_swap_usage() == expected


def test_host_metrics():
    with patch("linux_health_checker.metrics.os.statvfs", return_value=SimpleNamespace(f_files=100, f_ffree=15)):
        assert metrics.get_inode_usage("/") == 85
    with patch("linux_health_checker.metrics.os.statvfs", return_value=SimpleNamespace(f_files=0, f_ffree=0)):
        assert metrics.get_inode_usage("/") is None
    with patch("linux_health_checker.metrics.os.statvfs", side_effect=OSError), patch("linux_health_checker.metrics.os.getloadavg", side_effect=OSError):
        assert metrics.get_inode_usage("/") is None
        assert metrics.get_load_average() is None
    with patch.object(Path, "read_text", return_value=""):
        assert metrics.get_uptime() is None


def test_local_http():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/health" else 503)
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            assert diagnose_http(url + "/health", 2)["code"] == 200
            assert diagnose_http(url, 2)["code"] == 503
        finally:
            server.shutdown()
            thread.join()
    assert diagnose_http(url, 2)["code"] is None


@pytest.mark.parametrize("data", [
    '[services]\n"ssh.service" = 1',
    '[services]\n"-x" = true',
    '[services]\n[ssh]',
    '[http]\ntimeout = 0',
    '[http]\nurls = [1]',
    '[http]\nurls = ["file:///tmp"]',
    '[http]\nurls = ["http://localhost", "http://localhost"]',
    '[http.urls]\n"API" = "http://localhost"\n[http.affects_overall]\n"other" = false',
    '[http.urls]\n"API" = "http://localhost"\n[http.affects_overall]\n"API" = "false"',
])
def test_invalid_checks(tmp_path, data):
    config = tmp_path / "config.toml"
    config.write_text(data)
    with pytest.raises(ValueError):
        health.load_config(config)


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("enabled", [True, False])
def test_configured_checks(tmp_path, monkeypatch, capsys, fmt, enabled):
    config = tmp_path / "config.toml"
    config.write_text(
        '[services]\n"ssh.service" = false\n'
        f'"worker@1.service" = {str(enabled).lower()}\n'
        '[http]\nurls = ["https://example.test/health"]\n'
    )
    settings = health.load_config(config)
    monkeypatch.setattr(health, "get_cpu_usage", lambda _proc: 10)
    with (
        patch("linux_health_checker.cli.check_service", return_value=True) as service,
        patch("linux_health_checker.cli.diagnose_http", return_value={"code": 503, "status": "DOWN"}),
        pytest.raises(SystemExit) as exc,
    ):
        health.main(services=settings["services"], http_checks=settings["http"], output_format=fmt)
    assert exc.value.code in (2, 3)
    if enabled:
        service.assert_called_once_with("worker@1.service")
    else:
        service.assert_not_called()
    report = capsys.readouterr().out
    assert "ssh" not in report.lower()
    assert ("worker@1.service" in report) == enabled
    assert "DOWN" in report
    lines = report.splitlines()
    raw = health.tomllib.loads(config.read_text())
    check_report({}, {"new": lines}, raw)
    raw["services"]["other.service"] = True
    with pytest.raises(SystemExit, match="Reported services"):
        check_report({}, {"new": lines}, raw)


def test_state_after_service_change(tmp_path, capsys):
    state = tmp_path / "state.json"
    old = {"cpu": "OK", "ram": "OK", "disk": "OK", "ssh": "ACTIVE"}
    state.write_text(json.dumps(old))
    del old["ssh"]
    old["service:worker"] = "ACTIVE"
    old["http:http://localhost"] = "UP"
    health.write_status_changes(state, old)
    assert capsys.readouterr().err == ""
    old["service:worker"] = "INACTIVE"
    health.write_status_changes(state, old)
    assert json.loads(capsys.readouterr().err)["check"] == "service:worker"


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_http_name(tmp_path, monkeypatch, capsys, fmt):
    config = tmp_path / "config.toml"
    url = "https://example.test/long/health/path"
    config.write_text(f'[services]\n[http.urls]\n"Мой API" = "{url}"\n')
    settings = health.load_config(config)
    monkeypatch.setattr(health, "get_cpu_usage", lambda _proc: 10)
    state = tmp_path / "state.json"
    results = [{"code": 200, "status": "UP"}, {"code": 503, "status": "DOWN"}]
    with patch("linux_health_checker.cli.diagnose_http", side_effect=results) as request:
        for code in (200, 503):
            with pytest.raises(SystemExit):
                health.main(services=[], http_checks=settings["http"], output_format=fmt, state_file=state)
            request.assert_called_with(url, 3, report_deadline=ANY)
            captured = capsys.readouterr()
            assert url not in captured.out
            if fmt == "json":
                assert json.loads(captured.out)["http"]["Мой API"]["code"] == code
            else:
                assert f"Мой API {code}" in captured.out
            check_report({}, {"run": captured.out.splitlines()}, health.tomllib.loads(config.read_text()))
    assert json.loads(captured.err)["check"] == "http:Мой API"
