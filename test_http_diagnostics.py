import json
import socket
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import pytest

from checker.checks.http import diagnose_http


@pytest.fixture
def endpoint():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/empty":
                self.close_connection = True
                return
            self.send_response(503 if self.path == "/unhealthy" else 200)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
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
    result = diagnose_http(endpoint + path, 1)
    assert (result["code"], result["status"]) == (code, status)
    assert [(step["stage"], step["status"]) for step in result["steps"]] == [
        ("DNS", "OK"), ("TCP", "OK"), ("TLS", "SKIP"),
        ("HTTP", "OK" if status == "UP" else "FAIL"),
    ]


def test_dns_failure():
    with patch("checker.checks.http.socket.getaddrinfo", side_effect=socket.gaierror("name lookup failed")):
        result = diagnose_http("https://example.test", 1)
    assert result == {
        "status": "DOWN", "code": None,
        "steps": [{"stage": "DNS", "status": "FAIL", "detail": "name lookup failed"}],
    }


def test_closed_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        result = diagnose_http(f"http://127.0.0.1:{port}", 1)
    assert result["status"] == "DOWN"
    assert [(step["stage"], step["status"]) for step in result["steps"]] == [
        ("DNS", "OK"), ("TCP", "FAIL"),
    ]


def test_tls_failure(endpoint):
    result = diagnose_http(endpoint.replace("http://", "https://"), 1)
    assert result["status"] == "DOWN"
    assert [(step["stage"], step["status"]) for step in result["steps"]] == [
        ("DNS", "OK"), ("TCP", "OK"), ("TLS", "FAIL"),
    ]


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
    entry = Path(__file__).with_name("health.py")
    return subprocess.run(
        [sys.executable, str(entry), "--config", str(config), *args],
        check=False, capture_output=True, text=True, timeout=5,
    )
