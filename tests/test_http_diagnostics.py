import json
import socket
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

import pytest

import linux_health_checker.cli as health
from deploy.check_smoke_report import check_report
from linux_health_checker.checks import http
from linux_health_checker.reporting import render_report


@pytest.fixture
def endpoint():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/empty":
                self.close_connection = True
                return
            if self.path == "/slow-headers":
                try:
                    self.wfile.write(b"HTTP/1.0 200 OK\r\nX-Slow: ")
                    for _ in range(120):
                        self.wfile.write(b"x")
                        time.sleep(0.03)
                    self.wfile.write(b"\r\n\r\n")
                except OSError:
                    pass
                return
            self.send_response(503 if self.path == "/unhealthy" else 200)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("path, code, status", [
    ("/healthy", 200, "UP"),
    ("/unhealthy", 503, "DOWN"),
    ("/empty", None, "DOWN"),
])
def test_local_http_diagnostic(endpoint, path, code, status):
    steps = []
    assert http.probe_http(endpoint + path, 1, steps.append) == code
    assert [(step["stage"], step["status"]) for step in steps] == [
        ("DNS", "OK"), ("TCP", "OK"), ("TLS", "SKIP"),
        ("HTTP", "OK" if status == "UP" else "FAIL"),
    ]


def test_dns_failure():
    steps = []
    with patch("linux_health_checker.checks.http.socket.getaddrinfo", side_effect=socket.gaierror("name lookup failed")):
        assert http.probe_http("https://example.test", 1, steps.append) is None
    assert steps == [{"stage": "DNS", "status": "FAIL", "detail": "name lookup failed"}]


def test_closed_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        result = http.diagnose_http(f"http://127.0.0.1:{port}", 1)
    assert result["status"] == "DOWN"
    assert [(step["stage"], step["status"]) for step in result["steps"]] == [
        ("DNS", "OK"), ("TCP", "FAIL"),
    ]


def test_tls_failure(endpoint):
    steps = []
    assert http.probe_http(endpoint.replace("http://", "https://"), 1, steps.append) is None
    assert [(step["stage"], step["status"]) for step in steps] == [
        ("DNS", "OK"), ("TCP", "OK"), ("TLS", "FAIL"),
    ]


def test_stalled_dns_does_not_hold_the_probe(tmp_path, monkeypatch):
    worker = tmp_path / "slow_dns.py"
    worker.write_text(
        "import runpy, socket, time\n"
        "def stalled_dns(*args, **kwargs):\n"
        "    time.sleep(8)\n"
        "socket.getaddrinfo = stalled_dns\n"
        f"runpy.run_path({http.__file__!r}, run_name='__main__')\n"
    )
    monkeypatch.setattr(http, "__file__", str(worker))

    start = time.monotonic()
    result = http.diagnose_http("https://example.test", 0.4)

    assert time.monotonic() - start < 2
    assert (result["status"], result["code"]) == ("DOWN", None)
    assert result["steps"] == [{
        "stage": "DNS", "status": "FAIL", "detail": "HTTP check timed out after 0.4s", "timed_out": True,
    }]


def test_http_report_budget_can_expire_before_checking():
    result = http.diagnose_http("https://example.test", 3, report_deadline=time.monotonic() - 1)
    assert result["status"] == "DOWN"
    assert result["steps"][-1]["stage"] == "PROBE"
    assert result["steps"][-1]["timed_out"]


def test_http_timeout_preserves_other_checks(endpoint, tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text(
        f'[services]\n[http]\ntimeout = 0.6\n[http.urls]\n'
        f'"External" = "{endpoint}/slow-headers"\n"API" = "{endpoint}/healthy"\n'
        '[http.affects_overall]\n"External" = false\n'
    )
    settings = health.load_config(config)
    raw_config = health.tomllib.loads(config.read_text())
    for metric in ("get_cpu_usage", "get_memory_usage", "get_disk_usage", "get_swap_usage", "get_inode_usage"):
        monkeypatch.setattr(health, metric, lambda *args: 10)

    start = time.monotonic()
    report, statuses, code = health.collect_report(80, 90, None, "/", [], settings["http"])

    assert time.monotonic() - start < 2
    external = report["http"]["External"]
    assert external["status"] == "DOWN"
    assert external["code"] is None
    assert external["affects_overall"] is False
    assert external["error"]["stage"] == "HTTP"
    assert external["error"]["timed_out"]
    assert report["http"]["API"] == {"status": "UP", "code": 200}
    assert statuses["http:External"] == "DOWN"
    assert (report["overall"], code) == ("OK", 0)
    assert "External N/A [DOWN] (HTTP: timeout | informational)" in render_report(report, "text")
    for output_format in ("text", "json"):
        check_report({}, {"run": render_report(report, output_format).splitlines()}, raw_config)

    settings["http"]["urls"]["External"] = endpoint + "/unhealthy"
    settings["http"]["urls"]["API"] = endpoint + "/unhealthy"
    report, _, code = health.collect_report(80, 90, None, "/", [], settings["http"])
    assert (report["overall"], code) == ("CRITICAL", 2)


@pytest.mark.parametrize("path, output_format, exit_code, http_code", [
    ("/healthy", "pretty", 0, 200),
    ("/unhealthy", "json", 2, 503),
])
def test_diagnostic_cli(endpoint, tmp_path, path, output_format, exit_code, http_code):
    config = tmp_path / "config.toml"
    config.write_text(f'[http.urls]\n"Backend" = "{endpoint}{path}"\n')
    state = tmp_path / "status.json"
    result = run_cli(config, "--diagnose", "Backend", "--format", output_format, "--state-file", str(state))
    assert result.returncode == exit_code
    assert result.stderr == ""
    assert not state.exists()
    if output_format == "json":
        report = json.loads(result.stdout)
        assert report["check"] == "Backend"
        assert report["code"] == http_code
    else:
        assert result.stdout.startswith("Backend [UP]\n")
        assert "HTTP OK   HTTP 200" in result.stdout


def test_unknown_check(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[http.urls]\n"Backend" = "http://127.0.0.1:8080/health"\n')
    result = run_cli(config, "--diagnose", "missing")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "configured checks: Backend" in result.stderr


def run_cli(config, *args):
    return subprocess.run(
        [sys.executable, "-m", "linux_health_checker", "--config", str(config), *args],
        check=False, capture_output=True, text=True, timeout=5,
    )
